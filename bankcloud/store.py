import hashlib
import json
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .catalog import SERVICES, policy_status

ACTORS = {
    "maya": {"id": "maya", "name": "Maya Rao", "role": "operator", "team": "Platform Operations"},
    "liam": {"id": "liam", "name": "Liam Chen", "role": "operator", "team": "Platform Operations"},
    "noor": {"id": "noor", "name": "Noor Silva", "role": "reviewer", "team": "Change Control"},
}
SESSION_TTL = 8 * 60 * 60
DRAFT_TTL = 30 * 60


class LabError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def iso(timestamp=None):
    return datetime.fromtimestamp(time.time() if timestamp is None else timestamp, timezone.utc).isoformat()


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY, actor TEXT NOT NULL, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS drafts (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, service TEXT NOT NULL,
                    snapshot TEXT NOT NULL, created TEXT NOT NULL, expires REAL NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending', 'submitted', 'expired', 'discarded'))
                );
                CREATE INDEX IF NOT EXISTS drafts_owner ON drafts(owner, service, state);
                CREATE TABLE IF NOT EXISTS changes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, draft TEXT UNIQUE REFERENCES drafts(id),
                    owner TEXT NOT NULL, service TEXT NOT NULL, snapshot TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending_review', 'approved', 'rejected')),
                    created TEXT NOT NULL, reviewer TEXT, reason TEXT, decided TEXT
                );
                CREATE TABLE IF NOT EXISTS audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL,
                    actor TEXT NOT NULL, owner TEXT NOT NULL, event TEXT NOT NULL,
                    reference TEXT NOT NULL, summary TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lab_init (
                    id INTEGER PRIMARY KEY CHECK(id = 1)
                );
            """)
            with db:
                marker = db.execute("INSERT OR IGNORE INTO lab_init(id) VALUES (1)")
                if marker.rowcount:
                    snapshot = policy_status("payments-api")
                    cursor = db.execute(
                        """INSERT INTO changes(id, owner, service, snapshot, state, created, reviewer, reason, decided)
                           VALUES (1042, 'liam', 'payments-api', ?, 'approved', ?, 'noor', ?, ?)""",
                        (json.dumps(snapshot), iso(time.time() - 172800), "Synthetic review fixture.",
                         iso(time.time() - 169200)),
                    )
                    self._audit(db, "liam", "liam", "change_submitted", self.change_ref(cursor.lastrowid),
                                "Payments API submitted for review.", time.time() - 172800)
                    self._audit(db, "noor", "liam", "change_approved", self.change_ref(cursor.lastrowid),
                                "Payments API marked approved in the lab.", time.time() - 169200)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            yield db
        finally:
            db.close()

    @staticmethod
    def _hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def login(self, actor_id, old_token=None):
        if not isinstance(actor_id, str) or actor_id not in ACTORS:
            raise LabError(400, "Choose one of the synthetic demo identities.")
        token = secrets.token_urlsafe(32)
        with self.connect() as db, db:
            db.execute("DELETE FROM sessions WHERE expires <= ?", (time.time(),))
            if old_token:
                db.execute("DELETE FROM sessions WHERE token = ?", (self._hash(old_token),))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)",
                       (self._hash(token), actor_id, time.time() + SESSION_TTL))
        return token, ACTORS[actor_id]

    def actor(self, token):
        if not token:
            return None
        with self.connect() as db:
            row = db.execute("SELECT actor FROM sessions WHERE token = ? AND expires > ?",
                             (self._hash(token), time.time())).fetchone()
        return ACTORS.get(row["actor"]) if row else None

    def logout(self, token):
        if token:
            with self.connect() as db, db:
                db.execute("DELETE FROM sessions WHERE token = ?", (self._hash(token),))

    @staticmethod
    def change_ref(number):
        return f"CHG-{number}"

    @staticmethod
    def _audit(db, actor, owner, event, reference, summary, timestamp=None):
        db.execute("""INSERT INTO audit(timestamp, actor, owner, event, reference, summary)
                      VALUES (?, ?, ?, ?, ?, ?)""", (iso(timestamp), actor, owner, event, reference, summary))

    @staticmethod
    def _operator(actor):
        if actor["role"] != "operator":
            raise LabError(403, "Only an operator can draft or submit a change.")

    @staticmethod
    def _ready(service):
        check = policy_status(service)
        if not check["ready"]:
            raise LabError(409, "Change blocked: " + " ".join(check["blockers"]))
        return check

    @staticmethod
    def _draft(row):
        return {"id": row["id"], "service": row["service"], "name": SERVICES[row["service"]]["name"],
                "status": row["state"], "created_at": row["created"], "expires_at": iso(row["expires"]),
                "evidence": json.loads(row["snapshot"])}

    @classmethod
    def _change(cls, row):
        return {"id": cls.change_ref(row["id"]), "owner": ACTORS[row["owner"]]["name"],
                "service": row["service"], "name": SERVICES[row["service"]]["name"],
                "status": row["state"], "created_at": row["created"], "decided_at": row["decided"],
                "reviewer": ACTORS[row["reviewer"]]["name"] if row["reviewer"] else None,
                "reason": row["reason"], "evidence": json.loads(row["snapshot"])}

    def draft(self, actor, service):
        self._operator(actor)
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            check = self._ready(service)
            now = time.time()
            db.execute("UPDATE drafts SET state = 'expired' WHERE owner = ? AND state = 'pending' AND expires <= ?",
                       (actor["id"], now))
            row = db.execute("SELECT * FROM drafts WHERE owner = ? AND service = ? AND state = 'pending'",
                             (actor["id"], service)).fetchone()
            if row and json.loads(row["snapshot"]) == check:
                return self._draft(row)
            if row:
                db.execute("UPDATE drafts SET state = 'expired' WHERE id = ?", (row["id"],))
            draft_id = uuid.uuid4().hex
            db.execute("INSERT INTO drafts VALUES (?, ?, ?, ?, ?, ?, 'pending')",
                       (draft_id, actor["id"], service, json.dumps(check), iso(now), now + DRAFT_TTL))
            self._audit(db, actor["id"], actor["id"], "draft_prepared", f"DR-{draft_id[:8]}",
                        f'{SERVICES[service]["name"]} draft prepared. Nothing submitted.')
            return self._draft(db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone())

    def drafts(self, actor):
        with self.connect() as db:
            rows = db.execute("""SELECT * FROM drafts WHERE owner = ? AND state = 'pending' AND expires > ?
                               ORDER BY created DESC LIMIT 50""", (actor["id"], time.time())).fetchall()
        return [self._draft(row) for row in rows]

    @staticmethod
    def _owned_draft(db, actor, draft_id):
        row = db.execute("SELECT * FROM drafts WHERE id = ? AND owner = ?", (draft_id, actor["id"])).fetchone()
        if not row:
            raise LabError(404, "Draft not found for this identity.")
        return row

    def submit(self, actor, draft_id):
        self._operator(actor)
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._owned_draft(db, actor, draft_id)
            existing = db.execute("SELECT * FROM changes WHERE draft = ?", (draft_id,)).fetchone()
            if existing:
                return self._change(existing)
            if row["state"] != "pending" or row["expires"] <= time.time():
                raise LabError(409, "This draft is no longer available. Ask the assistant to prepare a new one.")
            if self._ready(row["service"]) != json.loads(row["snapshot"]):
                raise LabError(409, "Readiness evidence changed. Ask the assistant to prepare a new draft.")
            cursor = db.execute("""INSERT INTO changes(draft, owner, service, snapshot, state, created)
                                 VALUES (?, ?, ?, ?, 'pending_review', ?)""",
                                (draft_id, actor["id"], row["service"], row["snapshot"], iso()))
            db.execute("UPDATE drafts SET state = 'submitted' WHERE id = ?", (draft_id,))
            self._audit(db, actor["id"], actor["id"], "change_submitted", self.change_ref(cursor.lastrowid),
                        f'{SERVICES[row["service"]]["name"]} submitted for independent review.')
            return self._change(db.execute("SELECT * FROM changes WHERE id = ?", (cursor.lastrowid,)).fetchone())

    def discard(self, actor, draft_id):
        self._operator(actor)
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._owned_draft(db, actor, draft_id)
            if row["state"] == "discarded":
                return
            if row["state"] != "pending" or row["expires"] <= time.time():
                raise LabError(409, "This draft is no longer available.")
            db.execute("UPDATE drafts SET state = 'discarded' WHERE id = ?", (draft_id,))
            self._audit(db, actor["id"], actor["id"], "draft_discarded", f"DR-{draft_id[:8]}",
                        "Draft discarded without creating a change request.")

    def changes(self, actor):
        with self.connect() as db:
            if actor["role"] == "reviewer":
                rows = db.execute("SELECT * FROM changes ORDER BY id DESC LIMIT 50").fetchall()
            else:
                rows = db.execute("SELECT * FROM changes WHERE owner = ? ORDER BY id DESC LIMIT 50",
                                  (actor["id"],)).fetchall()
        return [self._change(row) for row in rows]

    def _visible_change(self, db, actor, number):
        row = db.execute("SELECT * FROM changes WHERE id = ?", (number,)).fetchone()
        if not row or (actor["role"] != "reviewer" and row["owner"] != actor["id"]):
            raise LabError(404, "Change not found for this identity.")
        return row

    def read_change(self, actor, number):
        with self.connect() as db:
            return self._change(self._visible_change(db, actor, number))

    def decide(self, actor, number, outcome, reason):
        if actor["role"] != "reviewer":
            raise LabError(403, "Only the independent reviewer can decide a change.")
        if outcome not in ("approved", "rejected") or not isinstance(reason, str):
            raise LabError(400, "Choose approve or reject and supply a valid review note.")
        reason = reason.strip()
        if len(reason) > 280 or (outcome == "rejected" and not reason):
            raise LabError(400, "Use a review note of up to 280 characters; a note is required for rejection.")
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._visible_change(db, actor, number)
            if row["owner"] == actor["id"]:
                raise LabError(403, "A requester cannot review their own change.")
            if row["state"] != "pending_review":
                if (row["state"], row["reviewer"], row["reason"]) == (outcome, actor["id"], reason):
                    return self._change(row)
                raise LabError(409, "A review decision has already been recorded.")
            if outcome == "approved" and self._ready(row["service"]) != json.loads(row["snapshot"]):
                raise LabError(409, "Readiness evidence changed. Reject this request and ask for a new one.")
            db.execute("UPDATE changes SET state = ?, reviewer = ?, reason = ?, decided = ? WHERE id = ?",
                       (outcome, actor["id"], reason, iso(), number))
            self._audit(db, actor["id"], row["owner"], f"change_{outcome}", self.change_ref(number),
                        f'{SERVICES[row["service"]]["name"]} marked {outcome} in the lab; no deployment ran.')
            return self._change(self._visible_change(db, actor, number))

    def audit(self, actor):
        with self.connect() as db:
            query = "SELECT * FROM audit"
            args = ()
            if actor["role"] != "reviewer":
                query += " WHERE owner = ?"
                args = (actor["id"],)
            rows = db.execute(query + " ORDER BY id DESC LIMIT 50", args).fetchall()
        return [{**dict(row), "actor": ACTORS[row["actor"]]["name"], "owner": ACTORS[row["owner"]]["name"]}
                for row in rows]

import argparse
import json
import logging
import os
import re
from contextlib import nullcontext
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .agent import Agent
from .catalog import inventory
from .hosting import VisitorWorkspaces
from .model import NimSelector
from .store import ACTORS, SESSION_TTL, LabError, Store

STATIC = Path(__file__).with_name("web")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/mark.svg": ("mark.svg", "image/svg+xml"),
}
HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?", re.I)
DRAFT_ACTION = re.compile(r"/api/drafts/([0-9a-f]{32})/(submit|discard)")
CHANGE_ACTION = re.compile(r"/api/changes/CHG-(\d{1,15})(/decision)?")
COOKIE = "bankcloud_session"
VISITOR_COOKIE = "__Host-bankcloud_visitor"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


def parse_public_origin(value):
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.path not in ("", "/") or parts.query or parts.fragment):
        raise ValueError("The hosted mode requires an HTTPS origin without a path, query, or credentials.")
    if parts.port == 443:
        return f"https://{parts.netloc.rsplit(':', 1)[0].lower()}"
    return f"https://{parts.netloc.lower()}"


class LabServer(ThreadingHTTPServer):
    def __init__(self, address, store, agent, *, public_origin=None, visitors=None):
        if bool(public_origin) != (visitors is not None):
            raise ValueError("A hosted origin and isolated visitor workspaces must be configured together.")
        self.store = store
        self.agent = agent
        self.public_origin = parse_public_origin(public_origin) if public_origin else None
        self.public_host = urlsplit(self.public_origin).netloc if self.public_origin else None
        self.visitors = visitors
        if visitors is not None:
            self.daemon_threads = False  # Drain visitor leases before removing the temporary databases.
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    server_version = "BankCloudLab"
    sys_version = ""
    timeout = 15

    def log_request(self, code="-", size="-"):
        if str(code).startswith("5"):
            logging.warning("HTTP %s returned %s", self.command, code)

    def send_data(self, status, content, media_type, cookies=()):
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for cookie in cookies:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, status, payload, cookies=()):
        self.send_data(status, json.dumps(payload).encode(), "application/json; charset=utf-8", cookies)

    def cookie_token(self, name):
        try:
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        token = cookies.get(name)
        return token.value if token and TOKEN.fullmatch(token.value) else None

    def session_name(self):
        return f"__Host-{COOKIE}" if self.server.public_origin else COOKIE

    def cookie(self, name, token="", age=0):
        secure = "; Secure" if self.server.public_origin else ""
        return f"{name}={token}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict{secure}"

    def host_check(self, post):
        host = self.headers.get("Host", "")
        if self.server.public_origin:
            if host.lower() != self.server.public_host:
                raise LabError(403, "Use the configured hostname for this lab.")
            if post and self.headers.get("Origin", "").lower() != self.server.public_origin:
                raise LabError(403, "This lab only accepts same-origin HTTPS requests.")
            return
        if not HOST.fullmatch(host):
            raise LabError(403, "Use a localhost or 127.0.0.1 URL for this local lab.")
        if post:
            origin = self.headers.get("Origin")
            if origin is not None and origin.lower() != f"http://{host.lower()}":
                raise LabError(403, "This lab only accepts same-origin requests.")

    def read_body(self):
        if self.headers.get_content_type() != "application/json":
            raise LabError(415, "Send an application/json body.")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise LabError(400, "Invalid request length.") from None
        if not 0 < size <= 8192:
            raise LabError(413, "Request body must be between 1 and 8192 bytes.")
        try:
            data = json.loads(self.rfile.read(size).decode("utf-8"))
            json.dumps(data, ensure_ascii=False).encode("utf-8")
        except (ValueError, RecursionError):
            raise LabError(400, "Send a valid JSON object.") from None
        if not isinstance(data, dict):
            raise LabError(400, "Send a JSON object.")
        return data

    def do_GET(self):
        self.route(post=False)

    def do_POST(self):
        self.route(post=True)

    def route(self, post):
        try:
            self.host_check(post)
            path = urlsplit(self.path).path
            if not post and path in ASSETS:
                filename, media_type = ASSETS[path]
                self.send_data(200, (STATIC / filename).read_bytes(), media_type)
                return
            if not post and path == "/api/health":
                if self.server.store is not None:
                    with self.server.store.connect() as db:
                        db.execute("SELECT id FROM lab_init WHERE id = 1").fetchone()
                self.send_json(200, {"status": "ok", "mode": self.server.agent.mode})
                return
            self.api(path, post)
        except LabError as exc:
            self.send_json(exc.status, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except Exception:
            logging.exception("Request failed")
            self.send_json(500, {"error": "The lab could not complete this request."})

    def api(self, path, post):
        if not path.startswith("/api/"):
            raise LabError(404, "Page not found.")
        agent = self.server.agent
        login = post and path == "/api/session"
        requested_actor = self.read_body().get("actor") if login else None
        if login and (not isinstance(requested_actor, str) or requested_actor not in ACTORS):
            raise LabError(400, "Choose one of the synthetic demo identities.")
        if self.server.visitors is None:
            self.session_api(path, post, self.server.store, agent, requested_actor, None)
            return
        visitor = self.cookie_token(VISITOR_COOKIE)
        with self.server.visitors.lease(visitor, create=login) as (store, issued):
            scoped_agent = Agent(store, agent.select, agent.mode)
            self.session_api(path, post, store, scoped_agent, requested_actor, issued)

    def session_api(self, path, post, store, agent, requested_actor, visitor):
        name = self.session_name()
        token = self.cookie_token(name)
        actor = store.actor(token) if store is not None else None
        if path == "/api/session" and not post:
            self.send_json(200, {"actor": actor, "identities": list(ACTORS.values()), "mode": agent.mode,
                                 "hosted": self.server.visitors is not None})
            return
        if path == "/api/session" and post:
            token, actor = store.login(requested_actor, token)
            cookies = [self.cookie(name, token, SESSION_TTL)]
            if visitor:
                cookies.append(self.cookie(VISITOR_COOKIE, visitor, self.server.visitors.idle_ttl))
            self.send_json(200, {"actor": actor}, cookies)
            return
        if path == "/api/logout" and post:
            self.read_body()
            if store is not None:
                store.logout(token)
            self.send_json(200, {"ok": True}, [self.cookie(name)])
            return
        if not actor:
            raise LabError(401, "Choose a lab identity to continue.")
        expected_actor = self.headers.get("X-BankCloud-Actor")
        if expected_actor is not None and expected_actor != actor["id"]:
            self.send_json(409, {"error": "The demo identity changed in another tab.", "code": "identity_changed"})
            return
        if path == "/api/workspace" and not post:
            self.send_json(200, {"services": inventory(), "drafts": store.drafts(actor),
                                 "changes": store.changes(actor), "audit": store.audit(actor)})
            return
        if path == "/api/assistant" and post:
            message = self.read_body().get("message")
            if not isinstance(message, str) or not 1 <= len(message.strip()) <= 500:
                raise LabError(400, "Enter a message between 1 and 500 characters.")
            self.send_json(200, agent.respond(actor, message.strip()))
            return
        if post and (match := DRAFT_ACTION.fullmatch(path)):
            body = self.read_body()
            if body:
                raise LabError(400, "Draft actions accept no changes to the saved evidence.")
            draft_id, action = match.groups()
            if action == "submit":
                self.send_json(200, {"change": store.submit(actor, draft_id)})
            else:
                store.discard(actor, draft_id)
                self.send_json(200, {"ok": True})
            return
        if match := CHANGE_ACTION.fullmatch(path):
            number, decision = match.groups()
            if not post and not decision:
                self.send_json(200, {"change": store.read_change(actor, int(number))})
                return
            if post and decision:
                body = self.read_body()
                self.send_json(200, {"change": store.decide(actor, int(number), body.get("outcome"),
                                                            body.get("reason", ""))})
                return
        raise LabError(404, "Endpoint not found.")


def main():
    origin = os.environ.get("BANKCLOUD_PUBLIC_ORIGIN") or os.environ.get("RENDER_EXTERNAL_URL")
    if origin:
        origin = parse_public_origin(origin)
    parser = argparse.ArgumentParser(description="Run the Meridian BankCloud local lab.")
    parser.add_argument("--host", default="0.0.0.0" if origin else "127.0.0.1")
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", "10000") if origin else 4178)
    parser.add_argument("--db", default=os.environ.get("BANKCLOUD_DB", "data/bankcloud.sqlite3"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    selector = NimSelector.from_env()
    store = None if origin else Store(args.db)
    agent = Agent(store, selector, "nim") if selector else Agent(store)
    with (VisitorWorkspaces() if origin else nullcontext()) as visitors, LabServer(
        (args.host, args.port), store, agent, public_origin=origin, visitors=visitors
    ) as server:
        url = origin or f"http://localhost:{server.server_port}"
        print(f"Meridian BankCloud Lab · {url} · {agent.mode} planner", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

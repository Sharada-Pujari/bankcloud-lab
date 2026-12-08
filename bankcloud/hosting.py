"""Short-lived, browser-scoped storage for the hosted synthetic demo."""

import secrets
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .store import SESSION_TTL, LabError, Store


@dataclass
class Workspace:
    store: Store
    last_used: float
    active: int = 0


class VisitorWorkspaces:
    def __init__(self, *, capacity=128, idle_ttl=SESSION_TTL, clock=time.monotonic):
        self.capacity = capacity
        self.idle_ttl = idle_ttl
        self.clock = clock
        self.directory = TemporaryDirectory(prefix="bankcloud-visitors-")
        self.workspaces = {}
        self.lock = threading.Lock()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.directory.cleanup()

    def _expire(self, now):
        for token, workspace in list(self.workspaces.items()):
            if not workspace.active and now - workspace.last_used >= self.idle_ttl:
                path = workspace.store.path
                for suffix in ("", "-wal", "-shm"):
                    Path(str(path) + suffix).unlink(missing_ok=True)
                del self.workspaces[token]

    @contextmanager
    def lease(self, token, *, create=False):
        with self.lock:
            now = self.clock()
            self._expire(now)
            workspace = self.workspaces.get(token)
            issued = None
            if workspace is None and create:
                if len(self.workspaces) >= self.capacity:
                    raise LabError(503, "The hosted demo is at capacity. Try again later.")
                issued = secrets.token_urlsafe(32)
                workspace = Workspace(Store(Path(self.directory.name) / f"{uuid.uuid4().hex}.sqlite3"), now)
                self.workspaces[issued] = workspace
            if workspace:
                workspace.active += 1
        try:
            yield workspace.store if workspace else None, issued
        finally:
            if workspace:
                with self.lock:
                    workspace.active -= 1
                    workspace.last_used = self.clock()

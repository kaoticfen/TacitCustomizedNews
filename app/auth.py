"""One shared password, a signed session cookie and same-origin checks."""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from urllib.parse import urlsplit

from fastapi import Request

MIN_PASSWORD_LENGTH = 8


class Auth:
    """Failed logins are counted for everyone together: behind Docker's network all
    clients can share one address, so counting per address would not mean much."""

    MAX_FAILURES = 10
    WINDOW_SECONDS = 300

    def __init__(self, password: str, secret: str):
        if len(password) < MIN_PASSWORD_LENGTH:
            raise SystemExit(
                f"Set APP_PASSWORD to at least {MIN_PASSWORD_LENGTH} characters (see .env.example).")
        self._password = password.encode()
        # Kept in the session, so changing the password signs everyone out.
        self.token = hmac.new(secret.encode(), self._password, hashlib.sha256).hexdigest()
        self._failures: list[float] = []
        self._lock = threading.Lock()

    def blocked(self) -> bool:
        with self._lock:
            cutoff = time.monotonic() - self.WINDOW_SECONDS
            self._failures = [t for t in self._failures if t > cutoff]
            return len(self._failures) >= self.MAX_FAILURES

    def check(self, password: str) -> bool:
        ok = hmac.compare_digest(password.encode(), self._password)
        with self._lock:
            if ok:
                self._failures.clear()
            else:
                self._failures.append(time.monotonic())
        return ok

    def signed_in(self, request: Request) -> bool:
        return hmac.compare_digest(str(request.session.get("auth", "")), self.token)


def same_origin(request: Request) -> bool:
    """Browsers send Origin with every POST, PUT and DELETE."""
    origin = request.headers.get("origin")
    if not origin:
        return False
    return urlsplit(origin).netloc.lower() == request.headers.get("host", "").lower()

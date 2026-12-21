"""Secrets, password hashing and login throttling."""

from __future__ import annotations

import ipaddress
import os
import secrets
import threading
import time
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from upw.paths import secret_path

_hasher = PasswordHasher()
MIN_PASSWORD_LENGTH = 8


def load_or_create_secret() -> str:
    """Session signing key, generated on first start and kept in /config."""
    path = secret_path()
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    value = secrets.token_urlsafe(48)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return value


def hash_password(password: str) -> str:
    return _hasher.hash(password)


_DUMMY_HASH = _hasher.hash("dummy password used to equalise login timing")


def verify_dummy_password(password: str) -> None:
    """Spend the same time as a real check when the account does not exist."""
    verify_password(_DUMMY_HASH, password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def is_local_address(host: str | None) -> bool:
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


class LoginThrottle:
    """At most ``max_failures`` failed logins per client within ``window`` seconds."""

    def __init__(self, max_failures: int = 5, window: float = 300.0) -> None:
        self.max_failures = max_failures
        self.window = window
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str) -> deque[float]:
        q = self._failures[key]
        cutoff = time.monotonic() - self.window
        while q and q[0] < cutoff:
            q.popleft()
        return q

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key)) >= self.max_failures

    MAX_KEYS = 10_000

    def failure(self, key: str) -> None:
        with self._lock:
            if len(self._failures) > self.MAX_KEYS:
                # Many distinct keys (e.g. random emails): forget the ones with no recent failure,
                # so that memory stays bounded.
                for k in list(self._failures):
                    if not self._prune(k):
                        del self._failures[k]
            self._prune(key).append(time.monotonic())

    def success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


login_throttle = LoginThrottle()

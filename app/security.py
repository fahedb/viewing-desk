"""Passwords, session tokens, CSRF tokens, request limits and redaction."""

import hashlib
import hmac
import re
import secrets
import time
from collections import defaultdict, deque
from threading import Lock

EMAIL = re.compile(r"[^\s@<>,;:\"]+@[^\s@<>,;:\"]+\.[^\s@<>,;:\".]{2,}")
PHONE = re.compile(r"(?<![\w€.,])\+?\d(?:[\s().-]?\d){8,14}(?!\w)")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, expected = stored.split("$")
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    return hmac.compare_digest(actual, expected)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token(secret: str, session_token: str) -> str:
    return hmac.new(secret.encode(), b"csrf:" + session_token.encode(), hashlib.sha256).hexdigest()


def redact(text: str, name: str | None = None) -> str:
    """Remove contact details before text leaves for the model provider."""
    text = PHONE.sub("[phone]", EMAIL.sub("[email]", text))
    return re.sub(rf"\b{re.escape(name)}\b", "[name]", text, flags=re.IGNORECASE) if name else text


class Limiter:
    """At most `limit` requests per `seconds` for each key. Kept in memory, so it covers one process."""

    def __init__(self):
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = Lock()

    def allow(self, key: str, limit: int, seconds: float) -> bool:
        now = time.monotonic()
        with self.lock:
            hits = self.hits[key]
            while hits and hits[0] <= now - seconds:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True

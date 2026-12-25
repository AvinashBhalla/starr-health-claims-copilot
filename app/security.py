from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any


SESSION_COOKIE = "starr_session"
CSRF_COOKIE = "starr_csrf"
SESSION_SECONDS = 8 * 60 * 60
PASSWORD_ITERATIONS = 600_000
VALID_ROLES = {"reviewer", "approver", "auditor", "admin"}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt, expected = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256" or int(iterations) < 100_000:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), _unb64(salt), int(iterations))
        return hmac.compare_digest(actual, _unb64(expected))
    except (ValueError, TypeError):
        return False


@dataclass(frozen=True)
class User:
    username: str
    role: str
    password_hash: str


def parse_users(raw: str | None) -> dict[str, User]:
    if not raw:
        return {}
    try:
        records = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("AUTH_USERS_JSON must be a JSON array") from exc
    if not isinstance(records, list):
        raise ValueError("AUTH_USERS_JSON must be a JSON array")
    users: dict[str, User] = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("Each auth user must be an object")
        username = str(record.get("username", "")).strip()
        role = str(record.get("role", "")).strip().lower()
        encoded = str(record.get("password_hash", ""))
        if not username or len(username) > 100 or role not in VALID_ROLES or not verify_password("", encoded) and not encoded.startswith("pbkdf2_sha256$"):
            raise ValueError("Each auth user needs a username, valid role, and PBKDF2 password hash")
        users[username.casefold()] = User(username, role, encoded)
    return users


def issue_session(username: str, role: str, csrf: str, signing_key: str, now: int | None = None) -> str:
    payload = json.dumps({"sub": username, "role": role, "csrf": csrf, "exp": (now or int(time.time())) + SESSION_SECONDS}, separators=(",", ":")).encode()
    body = _b64(payload)
    signature = hmac.new(signing_key.encode(), body.encode(), hashlib.sha256).digest()
    return body + "." + _b64(signature)


def read_session(token: str | None, signing_key: str | None, now: int | None = None) -> dict[str, Any] | None:
    if not token or not signing_key:
        return None
    try:
        body, signature = token.split(".", 1)
        expected = hmac.new(signing_key.encode(), body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(signature)):
            return None
        payload = json.loads(_unb64(body))
        if int(payload.get("exp", 0)) <= (now or int(time.time())):
            return None
        if payload.get("role") not in VALID_ROLES or not payload.get("sub") or not payload.get("csrf"):
            return None
        return payload
    except (ValueError, TypeError, json.JSONDecodeError):
        return None

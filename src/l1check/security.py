"""Passwords, sessions, API keys and login throttling."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .config import Settings
from .db import ApiKey, LoginAttempt, LoginSession, User, now

_N, _R, _P = 2**15, 8, 1
MIN_PASSWORD = 10


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=256 * n * r, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, _N, _R, _P)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        got = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(got, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


# Checked when the address is unknown, so a wrong address takes as long as a wrong password.
_DUMMY = hash_password(secrets.token_hex(16))


def password_problem(password: str, email: str = "") -> str | None:
    if len(password) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(password) > 200:
        return "Use at most 200 characters."
    if email and password.lower() in (email.lower(), email.split("@")[0].lower()):
        return "Do not use your email address as the password."
    if len(set(password)) < 5:
        return "Use a less repetitive password."
    return None


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Throttled(Exception):
    pass


def authenticate(db: Session, settings: Settings, email: str, password: str, ip: str) -> User | None:
    """Return the user, or None. Counts failures per address and per IP."""
    email = email.strip().lower()
    since = now() - timedelta(minutes=settings.login_window_minutes)
    for key, limit in ((f"email:{email}"[:300], settings.login_attempts), (f"ip:{ip}", settings.login_attempts * 5)):
        n = db.scalar(
            select(func.count())
            .select_from(LoginAttempt)
            .where(LoginAttempt.key == key, LoginAttempt.created_at > since)
        )
        if (n or 0) >= limit:
            raise Throttled
    user = db.scalar(select(User).where(User.email == email))
    good = check_password(password, user.password_hash if user else _DUMMY)
    if user and good and user.active:
        db.execute(delete(LoginAttempt).where(LoginAttempt.key == f"email:{email}"))
        user.last_login_at = now()
        return user
    db.add_all([LoginAttempt(key=f"email:{email}"[:300]), LoginAttempt(key=f"ip:{ip}")])
    return None


def start_session(db: Session, settings: Settings, user: User) -> str:
    token = secrets.token_urlsafe(32)
    db.add(
        LoginSession(
            id=digest(token),
            user_id=user.id,
            csrf=secrets.token_urlsafe(24),
            expires_at=now() + timedelta(days=settings.session_days),
        )
    )
    return token


def find_session(db: Session, token: str | None) -> LoginSession | None:
    if not token:
        return None
    s = db.get(LoginSession, digest(token))
    if s is None or s.expires_at <= now() or not s.user.active:
        return None
    return s


def end_sessions(db: Session, user_id: str, keep: str | None = None) -> None:
    q = delete(LoginSession).where(LoginSession.user_id == user_id)
    db.execute(q.where(LoginSession.id != keep) if keep else q)


def new_api_key(db: Session, user: User, name: str) -> tuple[ApiKey, str]:
    token = f"l1c_{secrets.token_urlsafe(32)}"
    row = ApiKey(
        workspace_id=user.workspace_id, user_id=user.id, name=name[:100], prefix=token[:10], key_hash=digest(token)
    )
    db.add(row)
    db.flush()
    return row, token


def find_api_user(db: Session, token: str) -> User | None:
    row = db.scalar(select(ApiKey).where(ApiKey.key_hash == digest(token), ApiKey.revoked_at.is_(None)))
    if row is None or not row.user.active:
        return None
    # Once a minute is precise enough and saves a write on every call.
    if row.last_used_at is None or now() - row.last_used_at > timedelta(minutes=1):
        row.last_used_at = now()
    return row.user


def purge_expired(db: Session, settings: Settings) -> None:
    db.execute(delete(LoginSession).where(LoginSession.expires_at <= now()))
    db.execute(
        delete(LoginAttempt).where(LoginAttempt.created_at < now() - timedelta(minutes=settings.login_window_minutes))
    )

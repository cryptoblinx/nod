"""Server-side sessions. The cookie carries a random token; only its SHA-256 is stored."""

import hashlib
import secrets
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from nod import clock
from nod.db.models.auth import User, UserSession

TOKEN_BYTES = 32


@dataclass(frozen=True)
class IssuedSession:
    token: str
    csrf_token: str
    session: UserSession


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue(db: Session, user: User) -> IssuedSession:
    token = secrets.token_urlsafe(TOKEN_BYTES)
    csrf_token = secrets.token_urlsafe(TOKEN_BYTES)
    now = clock.now()
    session = UserSession(
        user_id=user.id,
        token_hash=hash_token(token),
        csrf_token=csrf_token,
        created_at=now,
        last_seen_at=now,
    )
    db.add(session)
    db.flush()
    return IssuedSession(token=token, csrf_token=csrf_token, session=session)


def resolve(db: Session, token: str | None, idle: timedelta) -> UserSession | None:
    if not token:
        return None
    session = db.scalar(select(UserSession).where(UserSession.token_hash == hash_token(token)))
    if session is None or session.revoked_at is not None:
        return None
    now = clock.now()
    if now - session.last_seen_at > idle:
        session.revoked_at = now
        return None
    session.last_seen_at = now
    return session


def revoke(db: Session, session: UserSession) -> None:
    session.revoked_at = clock.now()
    db.flush()


def csrf_matches(session: UserSession, sent: str | None) -> bool:
    if not sent:
        return False
    # Compare bytes: compare_digest raises TypeError on non-ASCII str, and headers can carry those.
    return secrets.compare_digest(sent.encode("utf-8"), session.csrf_token.encode("utf-8"))

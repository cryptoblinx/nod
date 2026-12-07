"""The single admin account."""

import re

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from nod import clock
from nod.db.models.auth import User, UserSession
from nod.domain import audit
from nod.domain.auth.passwords import hash_password

USERNAME_PATTERN = re.compile(r"^[a-z0-9._-]{1,64}$")
# Any fixed bigint works ("ADMIN" in ASCII); it only has to be the same for every creator.
ADMIN_LOCK_KEY = 0x41444D494E


class AdminExistsError(Exception):
    pass


def _validate_username(username: str) -> None:
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("Username: 1-64 characters, lowercase letters, digits, '.', '_' or '-'.")


def admin_exists(db: Session) -> bool:
    return (db.scalar(select(func.count()).select_from(User)) or 0) > 0


def create_admin(db: Session, username: str, password: str) -> User:
    _validate_username(username)
    # Held until this transaction ends, so a concurrent creator waits and then sees this admin.
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ADMIN_LOCK_KEY})
    if admin_exists(db):
        raise AdminExistsError("An admin account already exists. Use --reset to change it.")
    now = clock.now()
    user = User(
        username=username,
        password_hash=hash_password(password),
        created_at=now,
        password_changed_at=now,
    )
    db.add(user)
    db.flush()
    audit.record(db, actor="cli", action="admin.created", entity="user", entity_id=user.id)
    return user


def reset_admin_password(db: Session, username: str, password: str) -> User:
    _validate_username(username)
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        return create_admin(db, username, password)
    user.password_hash = hash_password(password)
    user.password_changed_at = clock.now()
    db.execute(delete(UserSession).where(UserSession.user_id == user.id))
    audit.record(db, actor="cli", action="admin.password_reset", entity="user", entity_id=user.id)
    return user

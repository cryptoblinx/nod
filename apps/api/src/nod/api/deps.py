from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, HTTPException, Path, Request
from pydantic import AfterValidator, StringConstraints
from sqlalchemy.orm import Session

from nod.db.models.auth import User, UserSession
from nod.domain.auth import sessions
from nod.domain.legal.addresses import (
    MAX_ADDRESS_LENGTH,
    InvalidAddress,
    normalize_address,
)

SESSION_COOKIE = "nod_session"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MAX_BIGINT = 9_223_372_036_854_775_807
MAX_INT = 2_147_483_647


def _reject_nul(value: str) -> str:
    # PostgreSQL text cannot hold a NUL byte: refuse it at the edge with a 422, not a 500 below.
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    return value


NoNulStr = Annotated[str, AfterValidator(_reject_nul)]


def _address(value: str) -> str:
    try:
        return normalize_address(value)
    except InvalidAddress as exc:
        raise ValueError("must be a plain email address") from exc


# One `local@domain`, trimmed and lower-cased, in the only shape the send path accepts.
EmailAddress = Annotated[
    NoNulStr, StringConstraints(max_length=MAX_ADDRESS_LENGTH), AfterValidator(_address)
]
MessageId = Annotated[int, Path(ge=1, le=MAX_BIGINT)]
ContactId = Annotated[int, Path(ge=1, le=MAX_BIGINT)]
ReplyId = Annotated[int, Path(ge=1, le=MAX_BIGINT)]
# Campaigns and mailboxes have 32-bit keys.
RowId = Annotated[int, Path(ge=1, le=MAX_INT)]


def get_db(request: Request) -> Iterator[Session]:
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


DbSession = Annotated[Session, Depends(get_db)]


@dataclass(frozen=True)
class AuthContext:
    user: User
    session: UserSession

    @property
    def actor(self) -> str:
        return f"user:{self.user.username}"


def require_auth(request: Request, db: DbSession) -> AuthContext:
    settings = request.app.state.settings
    session = sessions.resolve(
        db, request.cookies.get(SESSION_COOKIE), timedelta(hours=settings.session_idle_hours)
    )
    db.commit()
    if session is None:
        raise HTTPException(status_code=401, detail="Not signed in.")
    if request.method not in SAFE_METHODS and not sessions.csrf_matches(
        session, request.headers.get(CSRF_HEADER)
    ):
        raise HTTPException(
            status_code=403, detail="Security check failed. Reload the page and try again."
        )
    user = db.get(User, session.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Not signed in.")
    return AuthContext(user=user, session=session)


Auth = Annotated[AuthContext, Depends(require_auth)]

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from nod.api.deps import SESSION_COOKIE, Auth, DbSession
from nod.db.models.auth import User
from nod.domain import audit
from nod.domain.auth import sessions
from nod.domain.auth.passwords import verify_password_or_dummy

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class MeOut(BaseModel):
    username: str
    csrf_token: str


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: DbSession) -> MeOut:
    if not request.app.state.login_limiter.allow():
        raise HTTPException(
            status_code=429, detail="Too many sign-in attempts. Wait a minute and try again."
        )
    user = db.scalar(select(User).where(User.username == body.username))
    if not verify_password_or_dummy(user.password_hash if user else None, body.password):
        audit.record(db, actor="anonymous", action="auth.login_failed")
        db.commit()
        raise HTTPException(status_code=401, detail="Wrong username or password.")
    issued = sessions.issue(db, user)
    audit.record(
        db,
        actor=f"user:{user.username}",
        action="auth.login",
        entity="session",
        entity_id=issued.session.id,
    )
    db.commit()
    response.set_cookie(
        SESSION_COOKIE,
        issued.token,
        httponly=True,
        secure=request.app.state.settings.cookie_secure,
        samesite="strict",
        path="/",
    )
    return MeOut(username=user.username, csrf_token=issued.csrf_token)


@router.get("/me")
def me(auth: Auth) -> MeOut:
    return MeOut(username=auth.user.username, csrf_token=auth.session.csrf_token)


@router.post("/logout", status_code=204)
def logout(request: Request, auth: Auth, db: DbSession) -> Response:
    sessions.revoke(db, auth.session)
    audit.record(
        db, actor=auth.actor, action="auth.logout", entity="session", entity_id=auth.session.id
    )
    db.commit()
    response = Response(status_code=204)
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        secure=request.app.state.settings.cookie_secure,
        httponly=True,
        samesite="strict",
    )
    return response

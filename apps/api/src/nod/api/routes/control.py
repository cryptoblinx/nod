from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from nod.api.deps import Auth, DbSession
from nod.domain import control

router = APIRouter(prefix="/api", tags=["control"])

G3_BLOCKED = (
    "G3 stays closed until NOD_POSTAL_ADDRESS holds the real street and ZIP,"
    " without <placeholders>."
)
G3_FOOTER_BLOCKED = (
    "G3 stays closed while the footer in force has an address without street and ZIP. Save a"
    " new footer version in Settings first."
)


class ControlOut(BaseModel):
    global_pause: bool
    global_pause_reason: str | None


class PauseIn(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class GateItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    position: int
    label: str
    owner: str
    done: bool
    done_at: datetime | None
    note: str | None


class GateOut(BaseModel):
    items: list[GateItemOut]
    complete: bool


class GateUpdateIn(BaseModel):
    done: bool
    note: str | None = Field(default=None, max_length=2000)


def _control_out(db: Session) -> ControlOut:
    row = control.get_app_settings(db)
    return ControlOut(global_pause=row.global_pause, global_pause_reason=row.global_pause_reason)


@router.get("/control")
def get_control(db: DbSession, _auth: Auth) -> ControlOut:
    return _control_out(db)


@router.post("/control/pause")
def pause(db: DbSession, auth: Auth, body: PauseIn | None = None) -> ControlOut:
    control.set_global_pause(
        db, paused=True, reason=body.reason if body else None, actor=auth.actor
    )
    db.commit()
    return _control_out(db)


@router.post("/control/resume")
def resume(db: DbSession, auth: Auth) -> ControlOut:
    control.set_global_pause(db, paused=False, reason=None, actor=auth.actor)
    db.commit()
    return _control_out(db)


@router.get("/gate")
def get_gate(db: DbSession, _auth: Auth) -> GateOut:
    items = control.list_gate_items(db)
    return GateOut(
        items=[GateItemOut.model_validate(item) for item in items],
        complete=control.all_done(items),
    )


@router.put("/gate/{code}")
def update_gate(
    code: str, body: GateUpdateIn, db: DbSession, auth: Auth, request: Request
) -> GateItemOut:
    try:
        control.check_gate_blocker(code, done=body.done, settings=request.app.state.settings, db=db)
        item = control.set_gate_item(db, code, done=body.done, note=body.note, actor=auth.actor)
    except control.UnknownGateItem as exc:
        raise HTTPException(status_code=404, detail="Unknown gate item.") from exc
    except control.GateBlocked as exc:
        detail = G3_FOOTER_BLOCKED if exc.code == control.FOOTER_ADDRESS_BLOCKER else G3_BLOCKED
        raise HTTPException(status_code=409, detail=detail) from exc
    except control.GateNoteRequired as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return GateItemOut.model_validate(item)

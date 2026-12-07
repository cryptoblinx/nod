from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy.orm import Session

from nod import clock
from nod.api.deps import Auth, DbSession, NoNulStr
from nod.db.models.autonomy import Autonomy
from nod.domain import autonomy

router = APIRouter(prefix="/api", tags=["autonomy"])


PAUSED_MAILBOX = "mailbox_paused"
PAUSED_MAILBOX_TEXT = "A mailbox is paused; resume it before promoting."
NO_PROPOSAL_TEXT = "No proposal is pending."


class AutonomyChangeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    level: str
    since: datetime
    change_reason: str
    changed_by: str


class AutonomyOut(BaseModel):
    action: str
    level: str
    clean_approvals: int
    needed: int
    proposal: bool
    proposed_at: datetime | None
    proposal_snoozed_at: datetime | None
    frozen: bool
    history: list[AutonomyChangeOut]


class DemoteIn(BaseModel):
    # Validated and then ignored: the audit keeps codes and ids, never free text.
    reason: Annotated[NoNulStr, StringConstraints(max_length=200)] | None = None


class FreezeIn(BaseModel):
    frozen: bool


def _known(action: str) -> str:
    if action not in autonomy.ACTIONS:
        raise HTTPException(status_code=404, detail="Unknown action.")
    return action


def _refusal(exc: autonomy.PromotionRefused) -> str:
    if str(exc) == PAUSED_MAILBOX:
        return PAUSED_MAILBOX_TEXT
    return f"Promotion refused: {exc}."


def _out(db: Session, action: str) -> AutonomyOut:
    row: Autonomy = autonomy.current(db, action)
    # Proposed means the owner may promote right now: enough clean approvals, not yet
    # autonomous, not frozen.
    proposed = (
        row.level == autonomy.LEVEL_WITH_APPROVAL
        and row.clean_approvals >= autonomy.CLEAN_APPROVALS_FOR_AUTONOMOUS
        and not row.frozen
    )
    return AutonomyOut(
        action=action,
        level=row.level,
        clean_approvals=row.clean_approvals,
        needed=autonomy.CLEAN_APPROVALS_FOR_AUTONOMOUS,
        proposal=proposed,
        proposed_at=row.proposed_at,
        proposal_snoozed_at=row.proposal_snoozed_at,
        frozen=row.frozen,
        history=[AutonomyChangeOut.model_validate(h) for h in autonomy.history(db, action)],
    )


@router.get("/autonomy")
def list_autonomy(db: DbSession, _auth: Auth) -> list[AutonomyOut]:
    return [_out(db, action) for action in autonomy.ACTIONS]


@router.post("/autonomy/{action}/promote")
def promote(action: str, db: DbSession, auth: Auth) -> AutonomyOut:
    _known(action)
    try:
        autonomy.promote(db, action, actor=auth.actor, now=clock.now())
    except autonomy.PromotionRefused as exc:
        raise HTTPException(status_code=409, detail=_refusal(exc)) from exc
    db.commit()
    return _out(db, action)


@router.post("/autonomy/{action}/postpone")
def postpone(action: str, db: DbSession, auth: Auth) -> AutonomyOut:
    """Put a pending `autonomous` proposal off for POSTPONE_DAYS. Promote still works afterwards."""
    _known(action)
    try:
        autonomy.postpone_proposal(db, action, actor=auth.actor, now=clock.now())
    except autonomy.ProposalNotPending as exc:
        raise HTTPException(status_code=409, detail=NO_PROPOSAL_TEXT) from exc
    db.commit()
    return _out(db, action)


@router.post("/autonomy/{action}/demote")
def demote(action: str, db: DbSession, auth: Auth, _body: DemoteIn | None = None) -> AutonomyOut:
    _known(action)
    autonomy.demote(db, action, autonomy.DemotionCause.MANUAL, actor=auth.actor, now=clock.now())
    db.commit()
    return _out(db, action)


@router.post("/autonomy/{action}/freeze")
def freeze(action: str, body: FreezeIn, db: DbSession, auth: Auth) -> AutonomyOut:
    _known(action)
    autonomy.set_frozen(db, action, body.frozen, actor=auth.actor, now=clock.now())
    db.commit()
    return _out(db, action)

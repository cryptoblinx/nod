from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from nod import clock
from nod.api.deps import Auth, DbSession, MessageId, NoNulStr
from nod.db.models import Outcome
from nod.domain import results

router = APIRouter(prefix="/api", tags=["results"])


class ResultsRowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    segment: str | None
    variant: str | None
    step_number: int
    sent: int
    delivered: int
    replies: int
    meetings: int
    delivery_rate: float
    reply_rate: float
    meeting_rate: float


class ResultsOut(BaseModel):
    rows: list[ResultsRowOut]
    cost_usd_total: float
    cost_per_lead: float
    cost_complete: bool


class OutcomeIn(BaseModel):
    kind: Literal["reply", "meeting", "diagnostic_sold", "not_interested", "unsubscribe"]
    occurred_on: date
    notes: Annotated[NoNulStr, StringConstraints(max_length=2000)] | None = None
    amount: Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)] | None = None


class OutcomeOut(BaseModel):
    id: int
    message_id: int
    kind: str
    occurred_on: date
    notes: str | None
    amount: float | None
    actor: str


def _outcome_out(outcome: Outcome) -> OutcomeOut:
    return OutcomeOut(
        id=outcome.id,
        message_id=outcome.message_id,
        kind=outcome.kind,
        occurred_on=outcome.occurred_on,
        notes=outcome.notes,
        amount=None if outcome.amount is None else float(outcome.amount),
        actor=outcome.actor,
    )


@router.get("/results")
def get_results(db: DbSession, _auth: Auth) -> ResultsOut:
    table = results.results(db)
    return ResultsOut(
        rows=[ResultsRowOut.model_validate(row) for row in table.rows],
        cost_usd_total=float(table.cost_usd_total),
        cost_per_lead=float(table.cost_per_lead),
        cost_complete=table.cost_complete,
    )


@router.post("/messages/{message_id}/outcomes", status_code=201)
def add_outcome(message_id: MessageId, body: OutcomeIn, db: DbSession, auth: Auth) -> OutcomeOut:
    try:
        outcome = results.add_outcome(
            db,
            message_id,
            kind=body.kind,
            occurred_on=body.occurred_on,
            notes=body.notes,
            amount=body.amount,
            actor=auth.actor,
            now=clock.now(),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Unknown message.") from exc
    except results.NotSent as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return _outcome_out(outcome)

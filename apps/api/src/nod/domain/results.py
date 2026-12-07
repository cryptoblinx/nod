"""What the emails achieved: rates by segment, variant and step, the cost, and the owner's outcomes.

A message counts as sent when it is `sent` or `bounced`. Every rate is over `sent`, rounded
to 4 places; `delivered` is `sent - bounced` (the mail's acceptance rate). Cost is the sum of
every agent call, per lead written to. Callers commit. Audit carries ids and codes, never `notes`.
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import distinct, exists, func, select
from sqlalchemy.orm import Session

from nod.db.models import AgentCall, Campaign, Contact, Message, Outcome
from nod.domain import audit
from nod.domain.contacts import stop_sequence
from nod.domain.leads import advance_lead, discard_lead
from nod.domain.legal.suppression import suppress_opt_out

log = logging.getLogger("nod.results")

SENT_STATES = ("sent", "bounced")
RATE_PLACES = 4
COST_PLACES = Decimal("0.000001")
# Outcomes after which no cold follow-up may go out; the reason stored is the outcome itself.
STOPPING_OUTCOMES = ("meeting", "diagnostic_sold", "not_interested")
OPT_OUT = "unsubscribe"  # the outcome kind
OPT_OUT_REASON = "unsubscribed"  # the suppression and stop reason of the same opt-out
OPT_OUT_SOURCE = "outcome"


class NotSent(ValueError):
    """The message has not gone out, so nothing can have come of it."""


@dataclass(frozen=True)
class ResultsRow:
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


@dataclass(frozen=True)
class ResultsTable:
    rows: list[ResultsRow]
    cost_usd_total: Decimal  # the known part: a call with an unknown cost adds nothing
    cost_per_lead: Decimal
    cost_complete: bool  # False when some call has no known cost, so the total is a floor


def _rate(part: int, whole: int) -> float:
    return round(part / whole, RATE_PLACES) if whole else 0.0


def _has_outcome(kind: str):
    return exists().where(Outcome.message_id == Message.id, Outcome.kind == kind)


def results(db: Session) -> ResultsTable:
    grouped = db.execute(
        select(
            Campaign.segment,
            Contact.variant,
            Message.step_number,
            func.count().label("sent"),
            func.count().filter(Message.status == "sent").label("delivered"),
            func.count().filter(_has_outcome("reply")).label("replies"),
            func.count().filter(_has_outcome("meeting")).label("meetings"),
        )
        .select_from(Message)
        .join(Contact, Contact.id == Message.contact_id)
        .join(Campaign, Campaign.id == Message.campaign_id)
        .where(Message.status.in_(SENT_STATES))
        .group_by(Campaign.segment, Contact.variant, Message.step_number)
        .order_by(
            Campaign.segment.asc().nulls_last(),
            Contact.variant.asc().nulls_last(),
            Message.step_number,
        )
    ).all()
    rows = [
        ResultsRow(
            segment=row.segment,
            variant=row.variant,
            step_number=row.step_number,
            sent=row.sent,
            delivered=row.delivered,
            replies=row.replies,
            meetings=row.meetings,
            delivery_rate=_rate(row.delivered, row.sent),
            reply_rate=_rate(row.replies, row.sent),
            meeting_rate=_rate(row.meetings, row.sent),
        )
        for row in grouped
    ]
    total = db.scalar(select(func.coalesce(func.sum(AgentCall.cost_usd), 0))) or Decimal(0)
    unknown_cost_calls = db.scalar(
        select(func.count()).select_from(AgentCall).where(AgentCall.cost_usd.is_(None))
    )
    leads = (
        db.scalar(
            select(func.count(distinct(Contact.lead_id)))
            .select_from(Message)
            .join(Contact, Contact.id == Message.contact_id)
            .where(Message.status.in_(SENT_STATES))
        )
        or 0
    )
    per_lead = (Decimal(total) / leads).quantize(COST_PLACES) if leads else Decimal(0)
    return ResultsTable(
        rows=rows,
        cost_usd_total=Decimal(total),
        cost_per_lead=per_lead,
        cost_complete=not unknown_cost_calls,
    )


def _opt_out(db: Session, contact: Contact, actor: str, now: datetime) -> None:
    """An opt-out the owner received by any means counts as one sent through the link (CAN-SPAM)."""
    if contact.email is not None:
        suppress_opt_out(
            db, contact.email, reason=OPT_OUT_REASON, source=OPT_OUT_SOURCE, actor=actor
        )
    stop_sequence(db, contact, OPT_OUT_REASON, now)
    discard_lead(db, contact.lead_id, "unsubscribed")


def add_outcome(
    db: Session,
    message_id: int,
    *,
    kind: str,
    occurred_on: date,
    notes: str | None,
    amount: Decimal | None,
    actor: str,
    now: datetime,
) -> Outcome:
    """Record what came of an email the owner sent; a meeting moves the lead forward.

    A meeting, a sold diagnostic or "not interested" stops the contact's sequence; an `unsubscribe`
    is an opt-out: the address (and its company domain) is suppressed, the sequence stops and the
    lead is discarded, exactly as through the unsubscribe link.

    LookupError for an unknown message; NotSent when it has not gone out. `notes` is free text:
    it is stored and never logged or audited.
    """
    message = db.get(Message, message_id)
    if message is None:
        raise LookupError("Unknown message.")
    if message.status not in SENT_STATES:
        raise NotSent("This email has not been sent, so it cannot have an outcome.")
    outcome = Outcome(
        message_id=message.id,
        kind=kind,
        occurred_on=occurred_on,
        notes=(notes or "").strip() or None,
        amount=amount,
        actor=actor,
    )
    db.add(outcome)
    db.flush()
    contact = db.get(Contact, message.contact_id)
    advanced = False
    if kind == "meeting":
        advanced = advance_lead(db, contact.lead_id, "meeting")
    if kind in STOPPING_OUTCOMES:
        stop_sequence(db, contact, kind, now)
    elif kind == OPT_OUT:
        _opt_out(db, contact, actor, now)
    audit.record(
        db,
        actor=actor,
        action="outcome.recorded",
        entity="outcome",
        entity_id=outcome.id,
        details={
            "outcome_id": outcome.id,
            "message_id": message.id,
            "kind": kind,
            "lead_advanced": advanced,
        },
    )
    log.info("outcome recorded outcome_id=%d message_id=%d kind=%s", outcome.id, message.id, kind)
    return outcome

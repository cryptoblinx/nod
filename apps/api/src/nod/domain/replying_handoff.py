"""What a handoff leaves behind: the agent's answers still waiting for the contact are dropped."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from nod.constants import REPLY, SYSTEM_ACTOR
from nod.db.models import Contact, Message
from nod.domain import audit, review

HANDOFF_DISCARD = "handoff"
PENDING_STATES = ("draft", "in_review", "approved", "scheduled")


def discard_pending_answers(db: Session, contact: Contact) -> None:
    """The owner answers from here on: nothing the agent had queued for this contact may still go
    out."""
    pending = db.scalars(
        select(Message)
        .where(
            Message.contact_id == contact.id,
            Message.kind == REPLY,
            Message.status.in_(PENDING_STATES),
        )
        .with_for_update()
    ).all()
    for message in pending:
        review.clear_approval(message)
        message.status = "discarded"
        message.reason = HANDOFF_DISCARD
        audit.record(
            db,
            actor=SYSTEM_ACTOR,
            action="message.discarded",
            entity="message",
            entity_id=message.id,
            details={
                "message_id": message.id,
                "contact_id": contact.id,
                "reason": HANDOFF_DISCARD,
            },
        )
    db.flush()

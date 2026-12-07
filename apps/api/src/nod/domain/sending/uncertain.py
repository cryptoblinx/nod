"""What the owner does with an `uncertain` message the system could not settle.

The mail may or may not have left. If the owner finds it in the mailbox's Sent folder he confirms it
(`confirm_sent`): it becomes `sent` and the lead advances exactly as after a real send. If it
never left he rejects it (`not_sent`): it goes back to review with the approval cleared, and the
day's counter slot is given back. Both run in the caller's transaction and lock the message row;
the caller commits. Audit and logs carry ids only, never an address or a text.
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from nod.constants import REPLY
from nod.db.models import Contact, Lead, Mailbox, Message
from nod.domain import audit
from nod.domain.control import gate_complete
from nod.domain.review import clear_approval
from nod.domain.scheduling import mailbox_local_date, refund_counter
from nod.domain.sending.send import settle_sent

log = logging.getLogger("nod.send")

UNCERTAIN = "uncertain"


class MessageNotFound(LookupError):
    pass


class NotUncertain(Exception):
    """The message is not `uncertain`, so there is nothing to settle."""


@dataclass(frozen=True)
class UncertainRow:
    id: int
    contact_name: str | None
    company: str | None
    subject: str
    scheduled_for: datetime | None
    updated_at: datetime
    kind: str


def list_uncertain(db: Session, mailbox_id: int) -> list[UncertainRow]:
    """The mailbox's `uncertain` messages, oldest first. No body and no address."""
    rows = db.execute(
        select(Message, Contact.name, Lead.company)
        .join(Contact, Contact.id == Message.contact_id)
        .join(Lead, Lead.id == Contact.lead_id, isouter=True)
        .where(Message.mailbox_id == mailbox_id, Message.status == UNCERTAIN)
        .order_by(Message.updated_at, Message.id)
    )
    return [
        UncertainRow(
            id=message.id,
            contact_name=contact_name,
            company=company,
            subject=message.subject,
            scheduled_for=message.scheduled_for,
            updated_at=message.updated_at,
            kind=message.kind,
        )
        for message, contact_name, company in rows
    ]


def _lock_uncertain(db: Session, message_id: int) -> Message:
    message = db.scalars(
        select(Message)
        .where(Message.id == message_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if message is None:
        raise MessageNotFound(f"message {message_id} does not exist")
    if message.status != UNCERTAIN:
        raise NotUncertain(message.status)
    return message


def _record(db: Session, action: str, message: Message, actor: str) -> None:
    audit.record(
        db,
        actor=actor,
        action=action,
        entity="message",
        entity_id=message.id,
        details={"message_id": message.id},
    )


def confirm_sent(db: Session, message_id: int, *, actor: str, now: datetime) -> Message:
    """The owner saw the mail in the Sent folder: it is `sent`, with the effects of a real send
    (the mailbox's error run ends; a live cold mail with the gate complete starts the ramp)."""
    message = _lock_uncertain(db, message_id)
    mailbox = db.scalars(
        select(Mailbox).where(Mailbox.id == message.mailbox_id).with_for_update()
    ).one()
    settle_sent(
        db,
        message,
        mailbox,
        db.get(Contact, message.contact_id),
        now,
        send_mode=mailbox.send_mode,
        gate_done=gate_complete(db),
    )
    _record(db, "message.confirmed_sent", message, actor)
    db.flush()
    log.info("uncertain message confirmed sent message_id=%d", message.id)
    return message


def not_sent(db: Session, message_id: int, *, actor: str, now: datetime) -> Message:
    """The mail never left: back to review, unapproved, and the cold counter slot is returned.

    The counter was taken at the claim, on the mailbox's local day of that instant. The claim time
    is not stored; `updated_at` is when the row became `uncertain`, minutes after the claim at
    most, so that day is the one refunded (a claim just before local midnight can refund the next
    day). An answer to a reply never took a slot of the cold counter, so it gives none back.
    """
    message = _lock_uncertain(db, message_id)
    if message.kind != REPLY:
        mailbox = db.get(Mailbox, message.mailbox_id)
        refund_counter(
            db, message.mailbox_id, mailbox_local_date(mailbox.timezone, message.updated_at)
        )
    clear_approval(message)
    message.status = "in_review"
    _record(db, "message.not_sent", message, actor)
    db.flush()
    log.info("uncertain message marked not sent message_id=%d", message.id)
    return message

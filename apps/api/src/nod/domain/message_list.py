"""Every message, whatever its state, for the panel's Messages screen.

Review only lists what waits for the owner; this is where an approved, scheduled, sent, bounced or
discarded message can still be seen. Whether a sent message really left or went to the dry-run
folder comes from its own `message.sent` audit event, not from the mailbox's mode today.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

from nod.db.models import AuditEvent, Campaign, Contact, Lead, Mailbox, Message

SENT_ACTION = "message.sent"


@dataclass(frozen=True)
class MessageFilter:
    status: str | None = None
    campaign_id: int | None = None
    mailbox_id: int | None = None


@dataclass(frozen=True)
class MessageRow:
    id: int
    campaign_id: int
    campaign: str
    mailbox_id: int
    mailbox: str
    contact_id: int
    company: str | None
    contact_name: str | None
    email: str | None
    step_number: int
    kind: str
    status: str
    reason: str | None
    approved_by: str | None
    approved_at: datetime | None
    scheduled_for: datetime | None
    sent_at: datetime | None
    dry_run: bool | None
    subject: str
    updated_at: datetime


@dataclass(frozen=True)
class MessagesPage:
    items: list[MessageRow]
    total: int


def _sent_mode():
    """The dry-run flag of each message's latest `message.sent` event."""
    return (
        select(
            AuditEvent.entity_id.label("message_key"),
            AuditEvent.details["dry_run"].as_boolean().label("dry_run"),
        )
        .where(AuditEvent.action == SENT_ACTION, AuditEvent.entity == "message")
        .distinct(AuditEvent.entity_id)
        .order_by(AuditEvent.entity_id, AuditEvent.id.desc())
        .subquery()
    )


def list_messages(db: Session, filters: MessageFilter, *, limit: int, offset: int) -> MessagesPage:
    """Newest first; the filters combine."""
    sent = _sent_mode()
    query = (
        select(
            Message,
            Campaign.name,
            Mailbox.address,
            Lead.company,
            Contact.name,
            Contact.email,
            sent.c.dry_run,
        )
        .join(Campaign, Campaign.id == Message.campaign_id)
        .join(Mailbox, Mailbox.id == Message.mailbox_id)
        .join(Contact, Contact.id == Message.contact_id)
        .join(Lead, Lead.id == Contact.lead_id, isouter=True)
        .join(sent, sent.c.message_key == cast(Message.id, String), isouter=True)
    )
    if filters.status is not None:
        query = query.where(Message.status == filters.status)
    if filters.campaign_id is not None:
        query = query.where(Message.campaign_id == filters.campaign_id)
    if filters.mailbox_id is not None:
        query = query.where(Message.mailbox_id == filters.mailbox_id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(query.order_by(Message.id.desc()).limit(limit).offset(offset)).all()
    items = [
        MessageRow(
            id=message.id,
            campaign_id=message.campaign_id,
            campaign=campaign,
            mailbox_id=message.mailbox_id,
            mailbox=mailbox,
            contact_id=message.contact_id,
            company=company,
            contact_name=contact_name,
            email=email,
            step_number=message.step_number,
            kind=message.kind,
            status=message.status,
            reason=message.reason,
            approved_by=message.approved_by,
            approved_at=message.approved_at,
            scheduled_for=message.scheduled_for,
            sent_at=message.sent_at,
            dry_run=dry_run,
            subject=message.subject,
            updated_at=message.updated_at,
        )
        for message, campaign, mailbox, company, contact_name, email, dry_run in rows
    ]
    return MessagesPage(items=items, total=total)

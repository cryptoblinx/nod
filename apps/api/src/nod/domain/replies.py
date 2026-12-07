"""The replies list the owner reads: who wrote, what class, what is still unattended. Read-only.

Never the sender's address; the text is cut to `TEXT_LIMIT` characters.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nod.db.models import Contact, Lead, Reply

LIST_LIMIT = 100
TEXT_LIMIT = 500


@dataclass(frozen=True)
class ReplyRow:
    id: int
    contact_id: int | None
    company: str | None
    contact_name: str | None
    classification: str | None
    received_at: datetime
    handled_at: datetime | None
    handled_by: str | None
    body: str


def _select():
    return (
        select(
            Reply.id,
            Reply.contact_id,
            Lead.company.label("company"),
            Contact.name.label("contact_name"),
            Reply.classification,
            Reply.received_at,
            Reply.handled_at,
            Reply.handled_by,
            func.left(Reply.body, TEXT_LIMIT).label("body"),
        )
        .select_from(Reply)
        .join(Contact, Contact.id == Reply.contact_id, isouter=True)
        .join(Lead, Lead.id == Contact.lead_id, isouter=True)
    )


def list_replies(db: Session, *, unattended: bool) -> list[ReplyRow]:
    """The latest replies, newest first; with `unattended`, only those nobody has dealt with."""
    query = _select()
    if unattended:
        query = query.where(Reply.handled_at.is_(None))
    rows = db.execute(query.order_by(Reply.received_at.desc(), Reply.id.desc()).limit(LIST_LIMIT))
    return [ReplyRow(**row._mapping) for row in rows]


def get_reply(db: Session, reply_id: int) -> ReplyRow | None:
    row = db.execute(_select().where(Reply.id == reply_id)).one_or_none()
    return None if row is None else ReplyRow(**row._mapping)

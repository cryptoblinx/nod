"""The public one-click unsubscribe (RFC 8058): the token in the footer link is the credential.

Idempotent: a second call finds everything already done and writes nothing new. The caller
commits. Audit and logs carry the contact id only, never the token, the address or the name.
"""

import logging
import re
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nod.db.models import AuditEvent, Contact, Message, Outcome
from nod.domain import audit
from nod.domain.contacts import stop_sequence
from nod.domain.leads import discard_lead
from nod.domain.legal.suppression import suppress_opt_out

# secrets.token_urlsafe(32): 32 random bytes in unpadded base64url are 43 characters.
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")
ACTOR = "unsubscribe"
REASON = "unsubscribed"
# The outcome kind the owner's own results use for an opt-out (`outcomes.kind`).
OUTCOME_KIND = "unsubscribe"
SOURCE = "unsubscribe_link"
AUDIT_ACTION = "contact.unsubscribed"

log = logging.getLogger("nod.unsubscribe")


def _record_outcome(db: Session, contact: Contact, now: datetime) -> None:
    """An opt-out outcome on the contact's latest sent message, once."""
    latest = db.scalars(
        select(Message)
        .where(Message.contact_id == contact.id, Message.status == "sent")
        .order_by(Message.sent_at.desc().nulls_last(), Message.id.desc())
        .limit(1)
    ).first()
    if latest is None:
        return
    known = db.scalar(
        select(func.count(Outcome.id)).where(
            Outcome.message_id == latest.id, Outcome.kind == OUTCOME_KIND
        )
    )
    if not known:
        db.add(
            Outcome(message_id=latest.id, kind=OUTCOME_KIND, occurred_on=now.date(), actor=ACTOR)
        )
        db.flush()


def _already_audited(db: Session, contact: Contact) -> bool:
    return bool(
        db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.action == AUDIT_ACTION,
                AuditEvent.entity == "contact",
                AuditEvent.entity_id == str(contact.id),
            )
        )
    )


def token_exists(db: Session, token: str) -> bool:
    """Read-only: whether a contact carries `token`; the confirm page writes nothing."""
    return db.scalar(select(Contact.id).where(Contact.unsubscribe_token == token)) is not None


def unsubscribe(db: Session, token: str, now: datetime) -> bool:
    """Suppress the contact behind `token` and stop everything; False when no contact has it."""
    contact = db.scalars(
        select(Contact)
        .where(Contact.unsubscribe_token == token)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if contact is None:
        return False
    if contact.email is not None:
        suppress_opt_out(db, contact.email, reason=REASON, source=SOURCE, actor=ACTOR)
    stop_sequence(db, contact, REASON, now)
    discard_lead(db, contact.lead_id, "unsubscribed")
    _record_outcome(db, contact, now)
    if not _already_audited(db, contact):
        audit.record(
            db,
            actor=ACTOR,
            action=AUDIT_ACTION,
            entity="contact",
            entity_id=contact.id,
            details={"contact_id": contact.id},
        )
        log.info("unsubscribed contact_id=%d", contact.id)
    return True

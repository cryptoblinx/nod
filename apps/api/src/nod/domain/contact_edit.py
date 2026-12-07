"""The owner corrects or drops a contact from the panel.

An edit replaces the decision-maker's details by hand, under the same rules as adding one
(region, suppression, no duplicate address, a written source). It is refused once an email to the
contact was approved or has left: the approved text is bound to the old person, and a sent one
already reached them. A new name or address sends the drafts not yet approved back to be written
again, so a text written for the old person is never approved for the new one. A rejection stops
the sequence and throws away what has not left yet. Callers commit.
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from nod.adapters.calls import CallRecorder
from nod.adapters.contacts import FoundContact
from nod.adapters.verifier import DisabledVerifier, EmailVerifier
from nod.db.models import Contact, Message
from nod.domain import audit
from nod.domain.contacts import (
    DOUBTFUL,
    MANUAL,
    NOT_VERIFIED,
    READY,
    _check,
    _make_ready,
    refuse_unlisted_on_test_lead,
    stop_sequence,
)
from nod.domain.contacts_verification import run_verifier
from nod.domain.review import clear_approval

REJECTED = "rejected"
REJECTED_BY_OWNER = "owner"
EDITABLE_STATES = (READY, DOUBTFUL)
# Once an email is approved or out, the contact it was written for is part of its record.
LOCKING_MESSAGE_STATES = ("approved", "scheduled", "sending", "sent", "uncertain", "bounced")
UNSENT_STATES = ("draft", "in_review", "approved", "scheduled")
DISCARD_REASON = "contact_rejected"
DRAFT_STATES = ("draft", "in_review")
REDO_NOTE = "The contact changed (name or email): write this email again for the new person."


class ContactLocked(ValueError):
    """The contact cannot be changed now; the message says why in words for the owner."""


def _locked_contact(db: Session, contact_id: int) -> Contact:
    contact = db.scalars(
        select(Contact).where(Contact.id == contact_id).with_for_update()
    ).one_or_none()
    if contact is None:
        raise LookupError(f"contact {contact_id} does not exist")
    return contact


def edit_contact(
    db: Session,
    contact_id: int,
    *,
    name: str,
    job_title: str | None,
    job_level: str | None,
    email: str,
    source_detail: str,
    linkedin_url: str | None,
    actor: str,
    now: datetime,
    verifier: EmailVerifier,
    recorder: CallRecorder,
    test_recipients: tuple[str, ...] = (),
) -> Contact:
    """Replace a ready or doubtful contact's details by hand; it is then ready, as the owner's
    own."""
    contact = _locked_contact(db, contact_id)
    if contact.status not in EDITABLE_STATES:
        raise ContactLocked("Only a contact with a decision-maker can be edited.")
    # The contact's messages are locked too, in id order: an approval running at the same moment
    # either finishes first (and the edit is refused) or waits for the edit's redo below.
    messages = db.scalars(
        select(Message)
        .where(Message.contact_id == contact.id, Message.status != "discarded")
        .order_by(Message.id)
        .with_for_update()
    ).all()
    if any(message.status in LOCKING_MESSAGE_STATES for message in messages):
        raise ContactLocked(
            "This contact already has an email approved or sent. Send it back to Review or "
            "cancel it first; if it was sent, add a new contact instead."
        )
    found = FoundContact(
        name=name,
        job_title=job_title,
        job_level=job_level,
        email=email,
        email_verified=False,
        source=MANUAL,
        source_detail=source_detail,
        linkedin_url=linkedin_url,
        country=contact.country,
    )
    normalized = _check(db, found, own_id=contact.id)  # ContactRejected names the broken rule
    refuse_unlisted_on_test_lead(db, contact.lead_id, normalized, test_recipients)
    if normalized == contact.email:
        verification = contact.verification  # the same address: its verdict still holds
    elif isinstance(verifier, DisabledVerifier):
        verification = NOT_VERIFIED
    else:
        verification = run_verifier(verifier, recorder, normalized)
    person_changed = normalized != contact.email or name != contact.name
    _make_ready(db, contact, found, normalized, actor=actor, now=now, verification=verification)
    redone = _redo_drafts(messages) if person_changed else []
    audit.record(
        db,
        actor=actor,
        action="contact.edited",
        entity="contact",
        entity_id=contact.id,
        details={"contact_id": contact.id, "lead_id": str(contact.lead_id), "redone": redone},
    )
    db.flush()
    return contact


def _redo_drafts(messages: list[Message]) -> list[int]:
    """Drafts written for the old person go back to be written again; their ids."""
    redone = []
    for message in messages:
        if message.status not in DRAFT_STATES:
            continue
        clear_approval(message)
        message.status = "draft"
        message.redo_note = REDO_NOTE
        redone.append(message.id)
    return redone


def reject_contact(db: Session, contact_id: int, *, actor: str, now: datetime) -> Contact:
    """The owner drops a contact: nothing more is written to it, and what has not left is
    discarded."""
    contact = _locked_contact(db, contact_id)
    if contact.status == REJECTED:
        raise ContactLocked("This contact is already rejected.")
    contact.status = REJECTED
    contact.rejection_reason = REJECTED_BY_OWNER
    contact.updated_at = now
    stop_sequence(db, contact, REJECTED_BY_OWNER, now)
    unsent = db.scalars(
        select(Message)
        .where(Message.contact_id == contact.id, Message.status.in_(UNSENT_STATES))
        .with_for_update()
    ).all()
    for message in unsent:
        clear_approval(message)
        message.status = "discarded"
        message.reason = DISCARD_REASON
    audit.record(
        db,
        actor=actor,
        action="contact.rejected",
        entity="contact",
        entity_id=contact.id,
        details={
            "contact_id": contact.id,
            "lead_id": str(contact.lead_id),
            "discarded": [message.id for message in unsent],
        },
    )
    db.flush()
    return contact

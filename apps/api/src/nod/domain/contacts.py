"""Decision-makers: who may be written to, and the only door a contact goes through to `ready`.

The operator's recipient policy and the need for a verifiable source are enforced here at the
origin, before a row exists, so the database CHECKs are a second line and never the first.
Callers commit (`search_contacts` commits each step itself). Logs and audit details carry ids,
codes and counts, never an address.
"""

import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

from nod.adapters.calls import CallRecorder
from nod.adapters.contacts import FoundContact
from nod.adapters.verifier import DisabledVerifier, EmailVerifier, Verification
from nod.db.models import AuditEvent, Contact, Lead, Mailbox, Message
from nod.db.models.contacts import SOURCES
from nod.domain import audit
from nod.domain.contacts_verification import run_verifier
from nod.domain.leads import is_mailable, lead_context, lead_state
from nod.domain.legal.addresses import normalize_address
from nod.domain.legal.region import CAN_SPAM_BASIS, check_recipient
from nod.domain.legal.suppression import find_suppression
from nod.domain.test_leads import is_test_lead

log = logging.getLogger("nod.contacts")

SessionFactory = Callable[[], Session]

PENDING = "awaiting_person"
READY = "ready"
DOUBTFUL = "risky"
MANUAL = "manual"
# The owner removed the contact from the panel (`contact_edit.reject_contact`): kept, never written
# to.
REMOVED = "rejected"
REMOVED_ACTION = "contact.rejected"
DISCARDED_MESSAGE = "discarded"
NOT_VERIFIED = "unverified"
# Why a pending contact was parked after a candidate: the verifier said no or nothing, or there is
# no verifier at all. Both mean a provider lookup was spent on it today.
UNVERIFIED_REASON = "verification"
NO_VERIFIER_REASON = "no_verifier"
# The provider was asked and gave nobody usable (no decision-maker, or only refused candidates).
NO_DECISION_MAKER_REASON = "no_decision_maker"
# The provider could not read the lead's site at all (refused, timed out, no such name).
SITE_UNREACHABLE_REASON = "site_unreachable"
PARKED_REASONS = (
    UNVERIFIED_REASON,
    NO_VERIFIER_REASON,
    NO_DECISION_MAKER_REASON,
    SITE_UNREACHABLE_REASON,
)
# Providers that find nobody by themselves: asking them costs nothing and counts for nothing.
FREE_PROVIDERS = frozenset({"manual", "disabled"})
# After this many unusable candidates a contact is never asked again automatically (the owner can
# still add the decision-maker by hand).
MAX_SEARCH_ATTEMPTS = 3
EXHAUSTED_REASON = "verification_exhausted"

# Reason -> an English message for a 422. Never the address.
MESSAGES = {
    "eu_country": "This recipient is in the EU",
    "non_us_country": "This recipient is not in the United States",
    "eu_domain": "This recipient's email domain is an EU domain",
    "legal_basis": "This recipient has no valid legal basis",
    "no_source": "A verifiable source is required for this contact",
    "suppressed": "This address is on the suppression list",
    "duplicate": "This address already belongs to another contact",
    "lead_not_mailable": "This lead is no longer open to cold email",
    "not_risky": "This contact's address is not marked doubtful",
    "test_lead": "A test lead only takes one of the test addresses (NOD_TEST_RECIPIENTS)",
}


class ContactRejected(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(MESSAGES.get(reason, "This contact was rejected"))
        self.reason = reason


@dataclass(frozen=True)
class ContactRow:
    contact_id: int
    lead_id: UUID
    company: str | None
    website: str | None
    name: str | None
    job_title: str | None
    job_level: str | None
    email: str | None
    email_verified: bool
    source: str | None
    source_detail: str | None
    status: str
    verification: str
    last_message_status: str | None
    last_message_dry_run: bool
    linkedin_url: str | None = None
    # When and by whom the contact was removed; None while it is not.
    removed_at: datetime | None = None
    removed_by: str | None = None


@dataclass(frozen=True)
class ContactsPage:
    items: list[ContactRow]
    total: int


def refuse_unlisted_on_test_lead(
    db: Session, lead_id: UUID, normalized: str, test_recipients: tuple[str, ...]
) -> None:
    """A made-up test company only ever gets one of the owner's test addresses."""
    if normalized not in test_recipients and is_test_lead(db.get(Lead, lead_id)):
        raise ContactRejected("test_lead")


def _has_verifiable_source(found: FoundContact, *, verifier_follows: bool) -> bool:
    """A manual contact and a candidate still to be verified need a stated source (where
    it was seen); any other contact needs the provider to vouch for the address."""
    if found.source not in SOURCES:
        return False
    if found.source == MANUAL or verifier_follows:
        return bool((found.source_detail or "").strip())
    return found.email_verified


def _check(
    db: Session, found: FoundContact, *, own_id: int | None, verifier_follows: bool = False
) -> str:
    """Raise ContactRejected for the first failed rule; otherwise return the normalized email.

    `verifier_follows`: the candidate is about to be sent to the verifier, whose verdict
    is what makes an automatic address ready, so the provider's own flag is not asked for.
    """
    email = normalize_address(found.email)  # InvalidAddress (a ValueError) for a bad shape
    verdict = check_recipient(country=found.country, email=email, legal_basis=CAN_SPAM_BASIS)
    if not verdict.ok:
        raise ContactRejected(verdict.reason or "non_us_country")
    if not _has_verifiable_source(found, verifier_follows=verifier_follows):
        raise ContactRejected("no_source")
    if find_suppression(db, email) is not None:
        raise ContactRejected("suppressed")
    taken = select(Contact.id).where(Contact.email == email)
    if own_id is not None:
        taken = taken.where(Contact.id != own_id)
    if db.scalar(taken.limit(1)) is not None:
        raise ContactRejected("duplicate")
    return email


def check_candidate(db: Session, found: FoundContact, *, own_id: int | None) -> str:
    """The rules for a provider candidate that the verifier will judge next; its normalized email.

    Raises ContactRejected (or InvalidAddress) like `_check`; the provider's own flag is not asked.
    """
    return _check(db, found, own_id=own_id, verifier_follows=True)


def _fill(
    contact: Contact,
    found: FoundContact,
    email: str,
    now: datetime,
    *,
    status: str,
    verification: str,
) -> None:
    contact.name = found.name
    contact.job_title = found.job_title
    contact.job_level = found.job_level
    contact.email = email
    # Verified means deliverable, and only that: a catch-all address never shows as verified.
    contact.email_verified = verification == Verification.DELIVERABLE
    contact.verification = verification
    contact.rejection_reason = None
    contact.source = found.source
    contact.source_detail = found.source_detail
    contact.linkedin_url = found.linkedin_url
    contact.status = status
    contact.updated_at = now


def _record_ready(db: Session, contact: Contact, actor: str) -> None:
    audit.record(
        db,
        actor=actor,
        action="contact.ready",
        entity="contact",
        entity_id=contact.id,
        details={
            "contact_id": contact.id,
            "lead_id": str(contact.lead_id),
            "source": contact.source,
        },
    )


def _make_ready(
    db: Session,
    contact: Contact,
    found: FoundContact,
    email: str,
    *,
    actor: str,
    now: datetime,
    verification: str,
) -> None:
    """The only place a contact becomes `ready`. An automatic candidate needs a verdict."""
    if found.source != MANUAL and verification != Verification.DELIVERABLE:
        raise ValueError(
            "an automatic candidate becomes ready only when its address is deliverable"
        )
    _fill(contact, found, email, now, status=READY, verification=verification)
    db.flush()
    _record_ready(db, contact, actor)


def accept_found(
    db: Session,
    pending: Contact,
    found: FoundContact,
    *,
    actor: str,
    now: datetime,
    verification: str,
) -> Contact:
    """Fill the pending contact with a decision-maker and make it `ready`, or raise.

    `verification` is the verdict already reached for this address; an automatic candidate must be
    deliverable (callers that still have to ask a verifier use `verify_and_accept`). On a rejection
    the pending row is left exactly as it was.
    """
    if pending.status != PENDING:
        raise ValueError("only a pending contact can be filled")
    email = _check(db, found, own_id=pending.id)
    _make_ready(db, pending, found, email, actor=actor, now=now, verification=verification)
    return pending


def _park(db: Session, pending: Contact, verification: str, reason: str, now: datetime) -> str:
    """The candidate is not usable: nothing of it is kept, only how far its check got."""
    pending.verification = verification
    pending.rejection_reason = reason
    pending.updated_at = now
    db.flush()
    return PENDING


def apply_verdict(
    db: Session,
    pending: Contact,
    found: FoundContact,
    email: str,
    verdict: Verification,
    *,
    verified: bool,
    actor: str,
    now: datetime,
) -> str:
    """Write what the verifier said about a candidate and return the contact's resulting state.

    `ready` when deliverable; `risky` when the domain accepts everything (the owner decides);
    otherwise
    the contact stays `awaiting_person` with the reason. `verified` False means there is no
    verifier at all: nothing automatic is ever ready then.
    """
    if not verified:
        return _park(db, pending, Verification.UNKNOWN, NO_VERIFIER_REASON, now)
    if verdict == Verification.DELIVERABLE:
        _make_ready(db, pending, found, email, actor=actor, now=now, verification=verdict)
        return READY
    if verdict == Verification.CATCH_ALL:
        _fill(pending, found, email, now, status=DOUBTFUL, verification=verdict)
        db.flush()
        return DOUBTFUL
    return _park(db, pending, verdict, UNVERIFIED_REASON, now)


def verify_and_accept(
    db: Session,
    pending: Contact,
    found: FoundContact,
    verifier: EmailVerifier,
    recorder: CallRecorder,
    now: datetime,
    *,
    actor: str = "system",
) -> str:
    """Check the candidate, ask the verifier, and return the contact's resulting state.

    For callers that hold a session anyway; the hourly search verifies outside any transaction and
    uses `apply_verdict`. A rule rejection raises before the verifier is paid.
    """
    if pending.status != PENDING:
        raise ValueError("only a pending contact can be filled")
    email = check_candidate(db, found, own_id=pending.id)
    if isinstance(verifier, DisabledVerifier):
        return apply_verdict(
            db, pending, found, email, Verification.UNKNOWN, verified=False, actor=actor, now=now
        )
    verdict = run_verifier(verifier, recorder, email)
    return apply_verdict(db, pending, found, email, verdict, verified=True, actor=actor, now=now)


def accept_doubtful(db: Session, contact_id: int, *, actor: str, now: datetime) -> Contact:
    """The owner accepts a doubtful address: `risky` becomes `ready`. LookupError when unknown."""
    contact = db.get(Contact, contact_id, with_for_update=True)
    if contact is None:
        raise LookupError("no such contact")
    if contact.status != DOUBTFUL:
        raise ContactRejected("not_risky")
    contact.status = READY
    contact.updated_at = now
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="contact.accepted_doubtful",
        entity="contact",
        entity_id=contact.id,
        details={"contact_id": contact.id},
    )
    return contact


def add_manual(
    db: Session,
    *,
    lead_id: UUID,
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
    """The owner's decision-maker for a lead: fills its pending contact, or adds another one.

    The address is verified too, but whatever the verdict the contact is `ready`: it is the owner's
    own decision, and `verification` shows him what the verifier said (`unverified` without one).

    LookupError when nod never took the lead (it has no contact at all).
    """
    contacts = db.scalars(
        select(Contact).where(Contact.lead_id == lead_id).order_by(Contact.id)
    ).all()
    if not contacts:
        raise LookupError("nod has no contact for this lead")
    if not is_mailable(lead_state(db, lead_id)):
        # A bounced, unsubscribed or answered lead: a new contact would never be written to.
        raise ContactRejected("lead_not_mailable")
    lead = lead_context(db, lead_id)  # not None: the lead state check above found its row
    found = FoundContact(
        name=name,
        job_title=job_title,
        job_level=job_level,
        email=email,
        email_verified=False,
        source=MANUAL,
        source_detail=source_detail,
        linkedin_url=linkedin_url,
        country=lead.country,
    )
    pending = next((c for c in contacts if c.status == PENDING), None)
    normalized = _check(db, found, own_id=pending.id if pending else None)
    refuse_unlisted_on_test_lead(db, lead_id, normalized, test_recipients)
    if isinstance(verifier, DisabledVerifier):
        verification: str = NOT_VERIFIED
    else:
        verification = run_verifier(verifier, recorder, normalized)
    if pending is not None:
        _make_ready(db, pending, found, normalized, actor=actor, now=now, verification=verification)
        return pending
    pattern = contacts[0]
    contact = Contact(
        lead_id=lead_id,
        campaign_id=pattern.campaign_id,
        country=pattern.country,
        us_state=pattern.us_state,
        variant=pattern.variant,
        unsubscribe_token=secrets.token_urlsafe(32),
        created_at=now,
        status=PENDING,
    )
    db.add(contact)
    _make_ready(db, contact, found, normalized, actor=actor, now=now, verification=verification)
    return contact


def stop_sequence(db: Session, contact: Contact, reason: str, now: datetime) -> None:
    """Stop the contact's sequence; the first reason stays."""
    if contact.sequence_stopped_at is not None:
        return
    contact.sequence_stopped_at = now
    contact.stop_reason = reason
    db.flush()


def stop_agent_thread(db: Session, contact: Contact, now: datetime) -> None:
    """From now on the agent never writes in this contact's thread; the first moment stays."""
    if contact.agent_stopped_at is not None:
        return
    contact.agent_stopped_at = now
    db.flush()


def list_by_company(db: Session, *, status: str | None, limit: int, offset: int) -> ContactsPage:
    """Contacts by company name, each with the state of its latest live message.

    Without `status` the removed contacts are left out: they only show when asked for by name
    (`rejected`), with when and by whom each was removed.
    """
    removal = (
        select(AuditEvent.entity_id, AuditEvent.at, AuditEvent.actor)
        .where(AuditEvent.action == REMOVED_ACTION, AuditEvent.entity == "contact")
        .distinct(AuditEvent.entity_id)
        .order_by(AuditEvent.entity_id, AuditEvent.id.desc())
        .subquery()
    )
    latest = (
        select(Message.contact_id, Message.status, Mailbox.send_mode)
        .join(Mailbox, Mailbox.id == Message.mailbox_id)
        .where(Message.status != DISCARDED_MESSAGE)
        .distinct(Message.contact_id)
        .order_by(Message.contact_id, Message.step_number.desc(), Message.id.desc())
        .subquery()
    )
    query = (
        select(
            Contact.id,
            Contact.lead_id,
            Lead.company,
            Lead.website,
            Contact.name,
            Contact.job_title,
            Contact.job_level,
            Contact.email,
            Contact.email_verified,
            Contact.source,
            Contact.source_detail,
            Contact.status,
            Contact.verification,
            latest.c.status,
            latest.c.send_mode,
            Contact.linkedin_url,
            removal.c.at,
            removal.c.actor,
        )
        .join(Lead, Lead.id == Contact.lead_id, isouter=True)
        .join(latest, latest.c.contact_id == Contact.id, isouter=True)
        .join(removal, removal.c.entity_id == cast(Contact.id, String), isouter=True)
    )
    if status is not None:
        query = query.where(Contact.status == status)
    else:
        query = query.where(Contact.status != REMOVED)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(
        query.order_by(Lead.company.asc().nulls_last(), Contact.id).limit(limit).offset(offset)
    ).all()
    items = [
        ContactRow(
            contact_id=row[0],
            lead_id=row[1],
            company=row[2],
            website=row[3],
            name=row[4],
            job_title=row[5],
            job_level=row[6],
            email=row[7],
            email_verified=bool(row[8]),
            source=row[9],
            source_detail=row[10],
            status=row[11],
            verification=row[12],
            last_message_status=row[13],
            last_message_dry_run=row[14] == "dry_run",
            linkedin_url=row[15],
            removed_at=row[16] if row[11] == REMOVED else None,
            removed_by=row[17] if row[11] == REMOVED else None,
        )
        for row in rows
    ]
    return ContactsPage(items=items, total=total)

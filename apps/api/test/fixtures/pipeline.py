"""Factories for the engine tables.

Plain functions, not fixtures: a test builds the world it needs. Every factory works inside the
caller's session, flushes, and returns the new row (or its id), so a test can roll everything back.
"""

import secrets
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nod import clock
from nod.db.models import (
    Campaign,
    Contact,
    Footer,
    Lead,
    Mailbox,
    Message,
    Sequence,
    SequenceStep,
)
from nod.domain.legal.footer import footer_for_contact
from nod.domain.messages.hashing import content_hash

BASE_URL = "https://outreach.example.com"
DEFAULT_FOOTER = (
    "This is a commercial message from {company}, {postal_address}.\n"
    "To stop these emails: {unsubscribe_url}"
)
FOOTER_COMPANY = "Example Sender LLC"
FOOTER_ADDRESS = "100 Main Street, Austin, TX 78701"
# What the settings fixtures carry so that `live` is not stopped for a missing address or name
# unless a test takes one of them away: a real-looking address and one assistant name for every
# mailbox.
SETTINGS_POSTAL_ADDRESS = "100 Main Street, Miami, FL 33101"
SETTINGS_ASSISTANT_NAME = "Ada Test"
SETTINGS_OWNER_NAME = "Alex"
CAMPAIGN_OFFER = "We take the month-end bookkeeping off the desk of small accounting firms."
# A first email that passes the validator and the cold-outreach guide: no dash, emoji, price,
# tell, offer, link or template opening; a close; one open question as the last line; 50
# to 80 words. Message tests start from a draft that is
# already clean.
CLEAN_BODY = (
    "Hi Ana, Brandco Accounting has a Staff Accountant seat open, and the posting puts the "
    "month-end close first. Picture the last Friday of the month with the bank reconciliations "
    "still waiting on one desk. That part of the month can get a lot lighter. Who ends up "
    "staying late to finish them?\n\nSam"
)
STEP_INSTRUCTIONS = "Write a short, plain-text note about the signal. One question, no pitch."


def make_lead(
    db: Session,
    *,
    campaign: Campaign,
    company: str = "Brandco Accounting",
    website: str | None = "https://brandco.example.com",
    status: str = "qualified",
    country: str = "US",
    region: str | None = "TX",
    signal_title: str | None = "Staff Accountant",
    signal_url: str | None = "https://jobs.example.com/1",
    signal_summary: str | None = None,
    person_hint: str | None = None,
    origin: str = "import",
    **overrides,
) -> Lead:
    """A lead of the campaign with its one signal inline; `overrides` set any other column."""
    fields = {
        "campaign_id": campaign.id,
        "company": company,
        "website": website,
        "country": country,
        "region": region,
        "status": status,
        "signal_title": signal_title,
        "signal_url": signal_url,
        "signal_summary": signal_summary,
        "person_hint": person_hint,
        "origin": origin,
        "dedupe_key": f"lead-{uuid4().hex[:12]}",
    }
    fields.update(overrides)
    lead = Lead(**fields)
    db.add(lead)
    db.flush()
    return lead


FOOTER_IN_FORCE_SINCE = datetime(2026, 1, 1, tzinfo=UTC)  # well before every fixture NOW


def make_footer(
    db: Session,
    *,
    version: int = 1,
    body: str = DEFAULT_FOOTER,
    effective_from: datetime | None = None,
) -> Footer:
    """A footer in force since a fixed past instant, so a frozen-clock test finds it on any day."""
    footer = Footer(
        version=version,
        company=FOOTER_COMPANY,
        postal_address=FOOTER_ADDRESS,
        body=body,
        effective_from=effective_from or FOOTER_IN_FORCE_SINCE,
    )
    db.add(footer)
    db.flush()
    return footer


def make_mailbox(
    db: Session,
    *,
    send_mode: str = "dry_run",
    spacing_minutes: int = 0,
    daily_limit: int = 30,
    ramp_start: date | None = None,
    timezone: str = "America/Chicago",
) -> Mailbox:
    position = db.scalar(select(func.count(Mailbox.id))) + 1
    domain = "send.example.com"
    mailbox = Mailbox(
        address=f"sender{position}@{domain}",
        display_name="Example Sender",
        domain=domain,
        provider="smtp-test",
        timezone=timezone,
        read_status="ok",
        send_status="ok",
        send_mode=send_mode,
        daily_limit=daily_limit,
        ramp_start=ramp_start,
        spacing_minutes=spacing_minutes,
    )
    db.add(mailbox)
    db.flush()
    return mailbox


def make_campaign(
    db: Session,
    *,
    mailbox: Mailbox,
    name: str = "consulting-us-test",
    playbook: str = "outreach-test",
    steps: tuple[tuple[int, str, int], ...] = ((1, "A", 0), (2, "A", 3)),
) -> Campaign:
    """A campaign with its sequence; each step is (step, variant, wait_days)."""
    campaign = Campaign(
        name=name,
        playbook=playbook,
        segment="accounting_us",
        mailbox_id=mailbox.id,
        target_title="Owner or COO",
        signature="Ana",
        offer=CAMPAIGN_OFFER,
        status="active",
    )
    db.add(campaign)
    db.flush()
    sequence = Sequence(campaign_id=campaign.id, name=name)
    db.add(sequence)
    db.flush()
    db.add_all(
        SequenceStep(
            sequence_id=sequence.id,
            step=step,
            variant=variant,
            wait_days=wait_days,
            instructions=STEP_INSTRUCTIONS,
        )
        for step, variant, wait_days in steps
    )
    db.flush()
    return campaign


def make_contact(
    db: Session,
    *,
    campaign: Campaign,
    lead_id: UUID | None = None,
    email: str | None = "ana@brandco.example.com",
    source: str | None = "manual",
    source_detail: str | None = "team page",
    status: str = "ready",
    **overrides,
) -> Contact:
    """A contact of the campaign; `overrides` set any other column (country, legal_basis, ...).

    Without `lead_id` the contact hangs from a new lead of the campaign.
    """
    if lead_id is None:
        lead_id = make_lead(db, campaign=campaign).id
    fields = {
        "lead_id": lead_id,
        "campaign_id": campaign.id,
        "name": "Ana Brandco",
        "job_title": "Owner",
        "job_level": "business_owner",
        "email": email,
        "email_verified": True,
        "source": source,
        "source_detail": source_detail,
        "country": "US",
        "us_state": "TX",
        "status": status,
        "unsubscribe_token": secrets.token_urlsafe(32),
    }
    fields.update(overrides)
    contact = Contact(**fields)
    db.add(contact)
    db.flush()
    return contact


def make_message(
    db: Session,
    *,
    contact: Contact,
    step_number: int = 1,
    status: str = "in_review",
    subject: str = "Your Staff Accountant opening",
    body: str = CLEAN_BODY,
    footer: Footer,
    approved_by: str | None = None,
    kind: str = "cold",
    sample: bool = False,
) -> Message:
    """A message of the contact's campaign, hashed over the footer it would really carry.

    With `approved_by` the approval is complete (who, when, the approved hash, the SMTP id) so the
    row satisfies the approval_complete check; the state then defaults to "approved".
    """
    campaign = db.get(Campaign, contact.campaign_id)
    step = None
    if kind == "cold":
        step = db.scalars(
            select(SequenceStep)
            .join(Sequence, Sequence.id == SequenceStep.sequence_id)
            .where(Sequence.campaign_id == campaign.id, SequenceStep.step == step_number)
            .order_by(SequenceStep.variant)
            .limit(1)
        ).one()
    digest = content_hash(
        subject,
        body,
        footer_for_contact(footer, token=contact.unsubscribe_token, base_url=BASE_URL),
        db.get(Mailbox, campaign.mailbox_id).display_name,
    )
    fields = {
        "contact_id": contact.id,
        "campaign_id": campaign.id,
        "step_id": step.id if step is not None else None,
        "step_number": step_number,
        "mailbox_id": campaign.mailbox_id,
        "subject": subject,
        "body": body,
        "footer_version": footer.version,
        "content_hash": digest,
        "status": status,
        "kind": kind,
        "sample": sample,
        "expires_on": clock.now().date() + timedelta(days=7),
    }
    if approved_by is not None:
        fields.update(
            status="approved" if status == "in_review" else status,
            approved_by=approved_by,
            approved_at=clock.now(),
            approved_hash=digest,
            message_id_smtp=f"<{uuid4().hex}@brandco.example.com>",
        )
    message = Message(**fields)
    db.add(message)
    db.flush()
    return message

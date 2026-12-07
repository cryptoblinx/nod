"""Test leads: a made-up company in one of nod's campaigns, so the owner can walk the whole path
(lead, contact, draft, review, send) without a real recipient.

A test lead is a row of `leads` with `origin = 'test'`, one signal and no website: the contact
search finds nobody, so the owner adds the contact by hand, with one of his test addresses. The
send guard `test_lead` keeps any mail to a test lead to those addresses, also once the gate is
complete, so creating one needs NOD_TEST_RECIPIENTS. Callers commit.
"""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import insert
from sqlalchemy.orm import Session

from nod import clock
from nod.db.models import Campaign, Lead
from nod.domain import audit
from nod.domain.campaigns import ACTIVE

QUALIFIED = "qualified"
TEST_ORIGIN = "test"
TEST_COUNTRY = "US"
TEST_STATE_US = "TX"
TEST_KEY_PREFIX = "test-lead:"
TEST_SIGNAL_TITLE = "Staff accountant (test posting)"
TEST_SIGNAL_TASKS = "Test lead added from the panel: month-end close and reconciliations."
DEFAULT_TEST_COMPANY = "Test Accounting Co"
MAX_COMPANY = 120


class RefusedTestLead(ValueError):
    """A test lead cannot be made; the message says why in words for the owner."""


def campaign_is_active(db: Session, campaign_id: int) -> bool:
    """Whether the campaign is active, so contact search takes its leads on the next run."""
    campaign = db.get(Campaign, campaign_id)
    return campaign is not None and campaign.status == ACTIVE


def create_test_lead(
    db: Session,
    campaign_id: int,
    company: str | None,
    *,
    actor: str = "system",
    now: datetime | None = None,
    test_recipients: tuple[str, ...] = (),
) -> Lead:
    """A made-up qualified US lead with a current signal and no website, in a campaign of nod.

    RefusedTestLead unless NOD_TEST_RECIPIENTS has addresses (`test_recipients`); LookupError for
    a campaign that does not exist.
    """
    if not test_recipients:
        raise RefusedTestLead(
            "Test leads need NOD_TEST_RECIPIENTS: the addresses a test email may go to."
        )
    if db.get(Campaign, campaign_id) is None:
        raise LookupError(f"campaign {campaign_id} does not exist")
    stamp = now or clock.now()
    name = (company or "").strip()[:MAX_COMPANY] or DEFAULT_TEST_COMPANY
    lead_id = uuid4()
    lead = db.scalars(
        insert(Lead)
        .values(
            id=lead_id,
            campaign_id=campaign_id,
            company=name,
            country=TEST_COUNTRY,
            region=TEST_STATE_US,
            status=QUALIFIED,
            origin=TEST_ORIGIN,
            dedupe_key=f"{TEST_KEY_PREFIX}{lead_id}",
            signal_title=TEST_SIGNAL_TITLE,
            signal_url=f"https://example.invalid/test/{lead_id}",
            signal_summary=TEST_SIGNAL_TASKS,
            created_at=stamp,
            updated_at=stamp,
        )
        .returning(Lead)
    ).one()
    audit.record(
        db,
        actor=actor,
        action="test_lead.created",
        entity="lead",
        entity_id=str(lead_id),
        details={"lead_id": str(lead_id), "campaign_id": campaign_id},
    )
    db.flush()
    return lead


def is_test_lead(lead: Lead | None) -> bool:
    """A lead that came in as a test (`origin = test`): only the owner's test addresses get mail."""
    return lead is not None and lead.origin == TEST_ORIGIN

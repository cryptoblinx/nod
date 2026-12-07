"""`nod demo`: an invented mailbox, footer, campaign and ten leads, so a new install has something
to walk through (find the contact, read the draft, approve, send) before any real data exists.

Nothing here can reach a real person. Every name is under example.com, the mailbox is created in
`dry_run`, and the leads carry the `test` origin, which the send guard keeps away from anyone but
the owner's own test addresses even on a live mailbox. While the demo mailbox exists no mailbox of
the database can be switched to `live`, so the demo's footer (an invented company and address)
never reaches real mail. The seed refuses a database that already holds a mailbox, a campaign or
a lead. Callers commit.
"""

from dataclasses import dataclass
from datetime import datetime, time

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from nod.constants import DEMO_MAILBOX_ADDRESS
from nod.db.models import Campaign, Lead, Mailbox
from nod.domain import campaigns, mailboxes
from nod.domain.leads import dedupe_key

ACTOR = "demo"
DOMAIN = "example.com"
MAILBOX_ADDRESS = DEMO_MAILBOX_ADDRESS
COMPANY = "Example Company LLC"
POSTAL_ADDRESS = "100 Main St, Springfield, IL 62701, United States"
FOOTER_BODY = "{company}, {postal_address}. Unsubscribe: {unsubscribe_url}"
CAMPAIGN_NAME = "Demo: bookkeeping firms"
OFFER = (
    "We set up software that takes over the month-end close for small accounting firms: bank "
    "reconciliations, recurring journal entries and the client reminder emails."
)
PROOF = (
    "Invented for the demo: a twelve-person firm closed its books in three days instead of nine."
)
STEPS = (
    campaigns.StepInput(
        step=1,
        variant="A",
        wait_days=0,
        instructions="Open with the job posting. Ask one question about the month-end close.",
    ),
    campaigns.StepInput(
        step=2,
        variant="A",
        wait_days=4,
        instructions="A short follow-up: one new detail, the same question, no pressure.",
    ),
)
# (company, state, city, employees, posting title)
FIRMS = (
    ("Maple Ledger", "TX", "Austin", 12, "Staff Accountant"),
    ("Harbor Street Books", "CA", "San Diego", 8, "Bookkeeper"),
    ("Northfield Tax and Accounting", "IL", "Naperville", 21, "Senior Accountant"),
    ("Juniper Bookkeeping", "NY", "Albany", 6, "Accounts Payable Clerk"),
    ("Copper Canyon CPAs", "AZ", "Tucson", 15, "Staff Accountant"),
    ("Lakeshore Accounting Group", "OH", "Cleveland", 30, "Accounting Manager"),
    ("Pine and Post Advisors", "WA", "Tacoma", 9, "Bookkeeper"),
    ("Riverbend Financial Services", "TN", "Chattanooga", 18, "Payroll Specialist"),
    ("Bluegrass Books", "KY", "Lexington", 5, "Staff Accountant"),
    ("Granite State Ledgers", "NH", "Concord", 11, "Senior Bookkeeper"),
)


class DemoRefused(ValueError):
    """The database already holds data; the message says what, in words for the owner."""


@dataclass(frozen=True)
class DemoResult:
    mailbox_id: int
    campaign_id: int
    leads: int


def _slug(company: str) -> str:
    return "-".join(company.lower().split())


def _refuse_if_not_empty(db: Session) -> None:
    for model, noun in ((Mailbox, "mailbox"), (Campaign, "campaign"), (Lead, "lead")):
        if db.scalar(select(model.id).limit(1)) is not None:
            raise DemoRefused(
                f"this database already holds a {noun}; the demo only goes into an empty one"
            )


def _lead_rows(campaign_id: int) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for company, state, city, employees, title in FIRMS:
        website = f"https://{_slug(company)}.{DOMAIN}"
        rows.append(
            {
                "campaign_id": campaign_id,
                "company": company,
                "website": website,
                "country": "US",
                "region": state,
                "city": city,
                "employees": employees,
                "status": "qualified",
                "origin": "test",
                "dedupe_key": dedupe_key(company, state, website),
                "signal_title": title,
                "signal_url": f"{website}/careers/{_slug(title)}",
                "signal_summary": f"Hiring a {title} to help with the month-end close.",
            }
        )
    return rows


def seed(db: Session, *, now: datetime) -> DemoResult:
    """Write the demo into an empty database."""
    _refuse_if_not_empty(db)
    mailbox = mailboxes.create_mailbox(
        db,
        mailboxes.MailboxInput(
            address=MAILBOX_ADDRESS,
            display_name="Sam at Example Company",
            provider="dry_run",
            spacing_minutes=0,
            send_mode="dry_run",
        ),
        actor=ACTOR,
    )
    if not mailboxes.list_footers(db):
        mailboxes.create_footer(
            db,
            company=COMPANY,
            postal_address=POSTAL_ADDRESS,
            settings_address=None,
            body=FOOTER_BODY,
            actor=ACTOR,
            now=now,
        )
    campaign = campaigns.create_campaign(
        db,
        campaigns.CampaignInput(
            name=CAMPAIGN_NAME,
            segment="accounting_us",
            mailbox_id=mailbox.id,
            window_start=time(0, 0),
            window_end=time(23, 59),
            weekdays=(1, 2, 3, 4, 5, 6, 7),
            target_title="Managing Partner",
            signature="Sam\nExample Company",
            offer=OFFER,
            proof=PROOF,
        ),
        actor=ACTOR,
    )
    campaigns.replace_steps(db, campaign.id, list(STEPS), actor=ACTOR)
    rows = _lead_rows(campaign.id)
    db.execute(insert(Lead), rows)
    db.flush()
    return DemoResult(mailbox_id=mailbox.id, campaign_id=campaign.id, leads=len(rows))

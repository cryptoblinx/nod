"""A committed world for the HTTP tests: the API reads through its own connections, so every
row a test sets up is committed. Time is frozen on a Tuesday at 12:00 in Chicago."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from fixtures.pipeline import (
    make_campaign,
    make_contact,
    make_footer,
    make_lead,
    make_mailbox,
    make_message,
)
from nod.db.engine import make_session_factory
from nod.db.models import Campaign, Contact, Footer, Mailbox, Message
from nod.domain.drafting.compose_candidates import review_date

NOW = datetime(2026, 11, 3, 18, 0, tzinfo=UTC)
TODAY = review_date(NOW)
RAMP_START = NOW.date() - timedelta(days=60)


@dataclass
class ApiWorld:
    db: Session
    engine: object
    mailbox: Mailbox
    campaign: Campaign
    footer: Footer
    count: int = 0

    def message(
        self,
        *,
        step_number: int = 1,
        status: str = "in_review",
        approved_by: str | None = None,
        **fields,
    ) -> Message:
        """A due message of a fresh contact, created today; committed."""
        self.count += 1
        lead_id = make_lead(
            self.db,
            campaign=self.campaign,
            company=f"Brandco {self.count}",
            signal_url=f"https://jobs.example.com/{self.count}",
        ).id
        contact = make_contact(
            self.db,
            campaign=self.campaign,
            lead_id=lead_id,
            email=f"owner{self.count}@brandco{self.count}.example.com",
        )
        message = make_message(
            self.db,
            contact=contact,
            step_number=step_number,
            # Approved states are reached after the insert: their checks need columns set later.
            status="in_review" if approved_by else status,
            footer=self.footer,
            approved_by=approved_by,
        )
        message.expires_on = TODAY
        message.created_at = NOW
        message.status = status
        if status == "scheduled":
            message.scheduled_for = NOW - timedelta(minutes=5)
        if status == "sent":
            message.scheduled_for = NOW - timedelta(days=1, minutes=5)
            message.sent_at = NOW - timedelta(days=1)
        for name, value in fields.items():
            setattr(message, name, value)
        self.db.commit()
        return message

    def contact_of(self, message: Message) -> Contact:
        return self.db.get(Contact, message.contact_id)

    def stored(self, message: Message) -> Message:
        with make_session_factory(self.engine)() as fresh:
            return fresh.get(Message, message.id)

    def stored_contact(self, contact: Contact) -> Contact:
        with make_session_factory(self.engine)() as fresh:
            return fresh.get(Contact, contact.id)


@pytest.fixture
def api_world(engine, db, frozen_clock) -> ApiWorld:
    frozen_clock.set(NOW)
    mailbox = make_mailbox(db, ramp_start=RAMP_START)
    campaign = make_campaign(db, mailbox=mailbox)
    footer = make_footer(db)
    db.commit()
    return ApiWorld(db, engine, mailbox, campaign, footer)

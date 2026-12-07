"""Helpers and fixtures shared by the contact tests and the files that build on them.

`recorder` is registered in conftest; the rest is imported by name.
"""

from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from fixtures.pipeline import (
    make_campaign,
    make_contact,
    make_lead,
    make_mailbox,
)
from fixtures.search import search_contacts
from nod.adapters.calls import CallRecorder
from nod.adapters.contacts import (
    DryRunContactProvider,
    FoundContact,
)
from nod.adapters.verifier import DisabledVerifier, Verification
from nod.db.engine import make_session_factory
from nod.db.models import AgentCall, Contact

ACTOR = "test"


# A recorder that was never given a database: any verification that tried to record would fail.
UNUSED_RECORDER = CallRecorder(sessionmaker())


DISABLED = {"verifier": DisabledVerifier(), "recorder": UNUSED_RECORDER}


@pytest.fixture
def recorder(engine) -> CallRecorder:
    return CallRecorder(make_session_factory(engine))


class ScriptedVerifier:
    """Answers with one fixed verdict (or raises) and remembers what it was asked."""

    name = "scripted"

    def __init__(self, verdict: Verification | None, cost: str = "0.004") -> None:
        self.verdict = verdict
        self.cost_usd = Decimal(cost)
        self.asked: list[str] = []

    def verify(self, email: str) -> Verification:
        self.asked.append(email)
        if self.verdict is None:
            raise RuntimeError(f"provider down for {email}")
        return self.verdict


def pending_contact(db, *, company: str = "Brandco Accounting", campaign=None) -> Contact:
    """A lead with its signal and the pending contact nod would have taken for it."""
    if campaign is None:
        campaign = make_campaign(db, mailbox=make_mailbox(db))
    lead_id = make_lead(db, campaign=campaign, company=company).id
    return make_contact(
        db,
        campaign=campaign,
        lead_id=lead_id,
        email=None,
        source=None,
        source_detail=None,
        name=None,
        job_title=None,
        job_level=None,
        email_verified=False,
        us_state="TX",
        status="awaiting_person",
    )


def found(**overrides: Any) -> FoundContact:
    fields: dict[str, Any] = {
        "name": "Ana Brandco",
        "job_title": "Owner",
        "job_level": "business_owner",
        "email": "ana@firm.example.com",
        "email_verified": True,
        "source": "web",
        "source_detail": "team page",
        "linkedin_url": "https://www.linkedin.com/in/ana-example",
        "country": "US",
    }
    fields.update(overrides)
    return FoundContact(**fields)


def count(db, *conditions) -> int:
    return db.scalar(select(func.count()).select_from(Contact).where(*conditions))


def run_search(db, recorder, verifier, now, provider=None, *, daily_cap: int = 30):
    return search_contacts(
        db,
        provider or DryRunContactProvider(),
        now,
        daily_cap=daily_cap,
        verifier=verifier,
        recorder=recorder,
    )


def calls(db) -> list[AgentCall]:
    db.rollback()  # the recorder committed in its own session
    return list(db.scalars(select(AgentCall).order_by(AgentCall.id)))

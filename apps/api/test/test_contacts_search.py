"""Candidate search over several addresses, and what a paid lookup costs.

Helpers (pending_contact, found, run_search...) live in test_contacts.py.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fixtures.contacts_world import (
    ScriptedVerifier,
    calls,
    found,
    pending_contact,
    run_search,
)
from sqlalchemy import text

from nod.adapters.calls import CallRecorder
from nod.adapters.contacts import (
    DisabledContactProvider,
    ManualContactProvider,
    build_contact_provider,
)
from nod.adapters.contacts_web import WebTeamContactProvider
from nod.adapters.verifier import Verification
from nod.config import Settings
from nod.db.engine import make_session_factory
from nod.db.models import Campaign
from nod.domain.contacts import ContactRejected, verify_and_accept
from nod.worker.jobs import build_jobs


@pytest.fixture
def recorder(engine) -> CallRecorder:
    return CallRecorder(make_session_factory(engine))


class SequenceVerifier:
    """Answers one verdict per call, in order, and remembers what it was asked."""

    name = "sequence"
    cost_usd = Decimal("0.004")

    def __init__(self, *verdicts: Verification) -> None:
        self.verdicts = list(verdicts)
        self.asked: list[str] = []

    def verify(self, email: str) -> Verification:
        self.asked.append(email)
        return self.verdicts[len(self.asked) - 1]


class FixedCandidates:
    """A paid provider (not manual, not disabled) that returns the same candidates every time."""

    name = "fixed"

    def __init__(self, *emails: str) -> None:
        self.emails = emails
        self.lookups = 0

    def find(self, lead, target_title):
        self.lookups += 1
        return [
            found(email=email, email_verified=False, source_detail="https://firm.example.com/team")
            for email in self.emails
        ]


class Nobody:
    name = "nobody_found"

    def __init__(self) -> None:
        self.lookups = 0

    def find(self, lead, target_title):
        self.lookups += 1
        return []


EMAILS = ("a@firm.example.com", "b@firm.example.com", "c@firm.example.com")


def test_search_contacts_stops_at_the_first_deliverable_candidate(
    db, recorder, frozen_clock
) -> None:
    verifier = SequenceVerifier(
        Verification.UNDELIVERABLE, Verification.DELIVERABLE, Verification.DELIVERABLE
    )
    pending = pending_contact(db)

    counts = run_search(db, recorder, verifier, frozen_clock.now(), FixedCandidates(*EMAILS))

    assert counts == {"found": 1, "rejected": 0, "none": 0, "capped": 0}
    assert verifier.asked == list(EMAILS[:2])  # the third was never paid for
    db.refresh(pending)
    assert (pending.status, pending.email, pending.verification) == (
        "ready",
        EMAILS[1],
        "deliverable",
    )
    assert [c.command for c in calls(db)] == ["verify", "verify"]


def test_a_doubtful_candidate_stops_the_loop_and_waits_for_owner(
    db, recorder, frozen_clock
) -> None:
    verifier = SequenceVerifier(
        Verification.UNKNOWN, Verification.CATCH_ALL, Verification.DELIVERABLE
    )
    pending = pending_contact(db)

    counts = run_search(db, recorder, verifier, frozen_clock.now(), FixedCandidates(*EMAILS))

    assert counts["found"] == 1
    assert verifier.asked == list(EMAILS[:2])
    db.refresh(pending)
    assert (pending.status, pending.email, pending.verification) == (
        "risky",
        EMAILS[1],
        "accept_all",
    )


def test_when_every_candidate_fails_the_contact_is_parked_as_verificacion(
    db, recorder, frozen_clock
) -> None:
    verifier = SequenceVerifier(
        Verification.UNDELIVERABLE, Verification.UNKNOWN, Verification.UNDELIVERABLE
    )
    pending = pending_contact(db)

    counts = run_search(db, recorder, verifier, frozen_clock.now(), FixedCandidates(*EMAILS))

    assert counts == {"found": 0, "rejected": 1, "none": 0, "capped": 0}
    assert verifier.asked == list(EMAILS)
    db.refresh(pending)
    assert (pending.status, pending.email, pending.rejection_reason) == (
        "awaiting_person",
        None,
        "verification",
    )
    assert pending.search_attempts == 1  # one lookup, however many addresses it tried
    assert [c.command for c in calls(db)] == ["verify"] * 3


def test_a_candidate_the_provider_did_not_vouch_for_is_checked_by_the_verifier(
    db, recorder, frozen_clock
) -> None:
    """A provider candidate carries no verdict; the source is where it was seen."""
    pending = pending_contact(db)
    candidate = found(email="ana@firm.example.com", email_verified=False)
    deliverable = ScriptedVerifier(Verification.DELIVERABLE)

    state = verify_and_accept(db, pending, candidate, deliverable, recorder, frozen_clock.now())

    assert state == "ready"
    db.refresh(pending)
    assert (pending.verification, pending.email_verified, pending.source) == (
        "deliverable",
        True,
        "web",
    )
    other = pending_contact(db, company="Other Co", campaign=db.get(Campaign, pending.campaign_id))
    with pytest.raises(ContactRejected) as raised:
        verify_and_accept(
            db,
            other,
            found(email="bob@firm.example.com", source_detail="  "),
            deliverable,
            recorder,
            frozen_clock.now(),
        )
    assert raised.value.reason == "no_source"


def test_a_paid_lookup_that_finds_nobody_parks_the_contact_and_spends_the_cap(
    db, recorder, frozen_clock
) -> None:
    first = pending_contact(db, company="Firm 0")
    pending_contact(db, company="Firm 1", campaign=db.get(Campaign, first.campaign_id))
    provider = Nobody()

    counts = run_search(db, recorder, SequenceVerifier(), frozen_clock.now(), provider, daily_cap=1)

    assert counts == {"found": 0, "rejected": 0, "none": 1, "capped": 1}
    assert provider.lookups == 1
    db.refresh(first)
    assert (first.status, first.rejection_reason, first.search_attempts) == (
        "awaiting_person",
        "no_decision_maker",
        1,
    )
    again = run_search(db, recorder, SequenceVerifier(), frozen_clock.now(), provider, daily_cap=1)
    assert again["capped"] == 1 and provider.lookups == 1  # parked today, and the cap is spent


def test_a_contact_nobody_was_found_for_is_asked_again_tomorrow_and_gives_up_after_three(
    db, recorder, frozen_clock
) -> None:
    provider = Nobody()
    pending = pending_contact(db)
    for day in (9, 10, 11):
        frozen_clock.set(datetime(2026, 10, day, 12, 0, tzinfo=UTC))
        run_search(db, recorder, SequenceVerifier(), frozen_clock.now(), provider)

    db.refresh(pending)
    assert provider.lookups == 3
    assert (pending.rejection_reason, pending.search_attempts) == ("verification_exhausted", 3)
    frozen_clock.set(datetime(2026, 10, 12, 12, 0, tzinfo=UTC))
    run_search(db, recorder, SequenceVerifier(), frozen_clock.now(), provider)
    assert provider.lookups == 3


@pytest.mark.usefixtures("us_only_policy")
def test_a_provider_that_only_returned_refused_candidates_is_parked_as_no_decision_maker(
    db, recorder, frozen_clock
) -> None:
    pending = pending_contact(db)
    verifier = SequenceVerifier()

    counts = run_search(db, recorder, verifier, frozen_clock.now(), FixedCandidates("a@firm.de"))

    assert counts == {"found": 0, "rejected": 1, "none": 0, "capped": 0}
    assert verifier.asked == []  # a rule refused it before the verifier was paid
    db.refresh(pending)
    assert (pending.rejection_reason, pending.search_attempts) == ("no_decision_maker", 1)


def test_the_free_providers_are_not_lookups(db, recorder, frozen_clock) -> None:
    pending = pending_contact(db)
    for provider in (ManualContactProvider(), DisabledContactProvider()):
        run_search(db, recorder, SequenceVerifier(), frozen_clock.now(), provider)
    db.refresh(pending)
    assert (pending.rejection_reason, pending.search_attempts) == (None, 0)


def test_a_success_on_the_third_attempt_is_ready_and_not_exhausted(
    db, recorder, frozen_clock
) -> None:
    pending = pending_contact(db)
    for day, verdict in ((9, Verification.UNDELIVERABLE), (10, Verification.UNKNOWN)):
        frozen_clock.set(datetime(2026, 10, day, 12, 0, tzinfo=UTC))
        run_search(db, recorder, SequenceVerifier(verdict), frozen_clock.now())
    frozen_clock.set(datetime(2026, 10, 11, 12, 0, tzinfo=UTC))

    counts = run_search(
        db, recorder, SequenceVerifier(Verification.DELIVERABLE), frozen_clock.now()
    )

    assert counts["found"] == 1
    db.refresh(pending)
    assert (pending.status, pending.rejection_reason, pending.search_attempts) == (
        "ready",
        None,
        3,
    )


def test_building_the_web_team_provider_needs_a_recorder_and_the_llm(recorder) -> None:
    settings = Settings(
        database_url="postgresql+psycopg://u@localhost/x",
        contact_provider="web_team",
        llm_provider="anthropic",
        llm_api_key="test-key",
        llm_model="strong-model",
        _env_file=None,
    )

    provider = build_contact_provider(settings, recorder=recorder)

    assert isinstance(provider, WebTeamContactProvider)
    assert provider.name == "web_team"
    with pytest.raises(ValueError, match="recorder"):
        build_contact_provider(settings)


def test_the_worker_builds_its_jobs_with_the_web_team_provider() -> None:
    settings = Settings(
        database_url="postgresql+psycopg://u@localhost/x",
        contact_provider="web_team",
        llm_provider="anthropic",
        llm_api_key="test-key",
        llm_model="strong-model",
        _env_file=None,
    )

    jobs = {job.name for job in build_jobs(settings, lambda: None)}

    assert "find_contacts" in jobs


# --- No network I/O inside a database transaction ----------------------------------


class Probe:
    """A paid provider that notes how many database connections are in use while it works."""

    name = "probe"

    def __init__(self, engine) -> None:
        self.engine = engine
        self.in_use: list[int] = []

    def find(self, lead, target_title):
        self.in_use.append(self.engine.pool.checkedout())
        return []


class Meddling(FixedCandidates):
    """Another process touches the contact while the provider is working on it."""

    def __init__(self, during, *emails: str) -> None:
        super().__init__(*emails)
        self.during = during

    def find(self, lead, target_title):
        self.during()
        return super().find(lead, target_title)


def test_no_transaction_is_open_while_the_provider_works(
    db, engine, recorder, frozen_clock
) -> None:
    first = pending_contact(db, company="Firm 0")
    for n in (1, 2):
        pending_contact(db, company=f"Firm {n}", campaign=db.get(Campaign, first.campaign_id))
    probe = Probe(engine)

    run_search(db, recorder, SequenceVerifier(), frozen_clock.now(), probe)

    assert probe.in_use == [0, 0, 0]  # not even the planning read is still open


def test_the_verifier_runs_with_no_connection_checked_out(
    db, engine, recorder, frozen_clock
) -> None:
    """The verifier is HTTP too, so it runs outside any session; the apply only writes."""
    seen: list[int] = []

    class Verifier(SequenceVerifier):
        def verify(self, email: str) -> Verification:
            seen.append(engine.pool.checkedout())
            return super().verify(email)

    pending = pending_contact(db)
    verifier = Verifier(Verification.UNDELIVERABLE, Verification.DELIVERABLE)

    counts = run_search(db, recorder, verifier, frozen_clock.now(), FixedCandidates(*EMAILS))

    assert counts["found"] == 1 and len(verifier.asked) == 2
    assert seen == [0, 0]
    assert [c.command for c in calls(db)] == ["verify", "verify"]  # still one row per call
    db.refresh(pending)
    assert (pending.status, pending.email) == ("ready", EMAILS[1])


def test_the_probe_does_see_a_connection_that_is_held(engine) -> None:
    """The technique detects what it claims to."""
    assert engine.pool.checkedout() == 0
    with make_session_factory(engine)() as held:
        held.connection()
        assert engine.pool.checkedout() == 1


def test_a_contact_that_changed_during_the_lookup_is_left_alone(
    db, engine, recorder, frozen_clock
) -> None:
    pending = pending_contact(db)
    contact_id = pending.id
    db.commit()

    def owner_discards_it() -> None:
        with make_session_factory(engine)() as other:
            other.execute(
                text("UPDATE outreach.contacts SET status = 'rejected' WHERE id = :id"),
                {"id": contact_id},
            )
            other.commit()

    verifier = SequenceVerifier(Verification.DELIVERABLE)
    provider = Meddling(owner_discards_it, "a@firm.example.com")

    counts = run_search(db, recorder, verifier, frozen_clock.now(), provider)

    assert counts == {"found": 0, "rejected": 0, "none": 0, "capped": 0}
    # The address was verified before the write; the write is dropped, so nothing else changes.
    assert verifier.asked == ["a@firm.example.com"]
    db.refresh(pending)
    assert (pending.status, pending.email, pending.search_attempts) == (
        "rejected",
        None,
        0,
    )
    assert [c.command for c in calls(db)] == ["verify"]


def test_a_contact_parked_by_another_run_during_the_lookup_is_not_counted_twice(
    db, engine, recorder, frozen_clock
) -> None:
    pending = pending_contact(db)
    contact_id = pending.id
    db.commit()
    now = frozen_clock.now()

    def another_run_parks_it() -> None:
        with make_session_factory(engine)() as other:
            other.execute(
                text(
                    "UPDATE outreach.contacts SET rejection_reason = 'verification', "
                    "updated_at = :now, search_attempts = 1 WHERE id = :id"
                ),
                {"id": contact_id, "now": now},
            )
            other.commit()

    counts = run_search(db, recorder, SequenceVerifier(), now, Meddling(another_run_parks_it))

    assert counts == {"found": 0, "rejected": 0, "none": 0, "capped": 0}
    db.refresh(pending)
    assert pending.search_attempts == 1  # the other run's attempt, not a second one

"""Provider search: the daily cap, parking, attempts and the order candidates are tried in."""

import logging
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fixtures.contacts_world import (
    ACTOR,
    DISABLED,
    ScriptedVerifier,
    calls,
    count,
    found,
    pending_contact,
    run_search,
)
from fixtures.pipeline import (
    make_contact,
    make_lead,
)
from fixtures.search import search_contacts
from sqlalchemy import select, text

from nod.adapters.contacts import (
    DisabledContactProvider,
    DryRunContactProvider,
    ManualContactProvider,
)
from nod.adapters.verifier import DisabledVerifier, DryRunVerifier, Verification
from nod.db.models import AuditEvent, Campaign, Contact
from nod.domain.contacts import (
    add_manual,
    verify_and_accept,
)
from nod.domain.leads import lead_context


def test_search_respects_the_daily_cap(db, recorder, frozen_clock) -> None:
    first = pending_contact(db, company="Firm 0")
    campaign = db.get(Campaign, first.campaign_id)
    for n in range(1, 35):
        pending_contact(db, company=f"Firm {n}", campaign=campaign)
    counts = search_contacts(
        db,
        DryRunContactProvider(),
        frozen_clock.now(),
        daily_cap=30,
        verifier=DryRunVerifier(),
        recorder=recorder,
    )
    assert counts == {"found": 30, "rejected": 0, "none": 0, "capped": 5}
    assert count(db, Contact.status == "ready") == 30
    assert count(db, Contact.status == "awaiting_person") == 5
    # The same local day: nothing more to spend.
    again = search_contacts(
        db,
        DryRunContactProvider(),
        frozen_clock.now(),
        daily_cap=30,
        verifier=DryRunVerifier(),
        recorder=recorder,
    )
    assert again == {"found": 0, "rejected": 0, "none": 0, "capped": 5}
    # The next Madrid day starts a new count.
    frozen_clock.set(datetime(2026, 10, 10, 12, 0, tzinfo=UTC))
    tomorrow = search_contacts(
        db,
        DryRunContactProvider(),
        frozen_clock.now(),
        daily_cap=30,
        verifier=DryRunVerifier(),
        recorder=recorder,
    )
    assert tomorrow == {"found": 5, "rejected": 0, "none": 0, "capped": 0}


def test_manual_additions_do_not_spend_the_provider_cap(db, recorder, frozen_clock) -> None:
    first = pending_contact(db, company="Firm 0")
    campaign = db.get(Campaign, first.campaign_id)
    for n in range(3):
        make_contact(
            db,
            campaign=campaign,
            lead_id=make_lead(db, campaign=campaign, company=f"Manual {n}").id,
            email=f"manual{n}@firm.example.com",
            source="manual",
            source_detail="team page",
            updated_at=frozen_clock.now(),
        )
    counts = search_contacts(
        db,
        DryRunContactProvider(),
        frozen_clock.now(),
        daily_cap=1,
        verifier=DryRunVerifier(),
        recorder=recorder,
    )
    assert counts["found"] == 1


def test_a_provider_that_finds_nobody_leaves_the_contact_pending(
    db, recorder, frozen_clock
) -> None:
    pending = pending_contact(db)
    for provider in (ManualContactProvider(), DisabledContactProvider()):
        counts = search_contacts(
            db,
            provider,
            frozen_clock.now(),
            daily_cap=30,
            verifier=DryRunVerifier(),
            recorder=recorder,
        )
        assert counts == {"found": 0, "rejected": 0, "none": 1, "capped": 0}
    db.refresh(pending)
    assert pending.status == "awaiting_person"


def test_a_rejected_candidate_leaves_the_contact_pending_and_is_counted(
    db, recorder, frozen_clock
) -> None:
    class EuProvider:
        name = "eu"

        def find(self, lead, target_title):
            return [found(email="ana@firm.de")]

    pending = pending_contact(db)
    counts = search_contacts(
        db,
        EuProvider(),
        frozen_clock.now(),
        daily_cap=30,
        verifier=DryRunVerifier(),
        recorder=recorder,
    )
    assert counts == {"found": 0, "rejected": 1, "none": 0, "capped": 0}
    db.refresh(pending)
    assert (pending.status, pending.email) == ("awaiting_person", None)


@pytest.mark.usefixtures("us_only_policy")
def test_search_tries_the_next_candidate_when_the_first_is_rejected(
    db, recorder, frozen_clock
) -> None:
    class TwoCandidates:
        name = "two"

        def find(self, lead, target_title):
            return [found(email="ana@firm.de"), found(email="bob@firm.example.com")]

    pending = pending_contact(db)
    counts = search_contacts(
        db,
        TwoCandidates(),
        frozen_clock.now(),
        daily_cap=30,
        verifier=ScriptedVerifier(Verification.DELIVERABLE),
        recorder=recorder,
    )
    assert counts == {"found": 1, "rejected": 0, "none": 0, "capped": 0}
    db.refresh(pending)
    assert pending.email == "bob@firm.example.com"


def test_search_logs_counts_only(db, recorder, frozen_clock, caplog) -> None:
    company = "Zebra Secret Company"
    pending_contact(db, company=company)
    with caplog.at_level(logging.DEBUG):
        counts = search_contacts(
            db,
            DryRunContactProvider(),
            frozen_clock.now(),
            daily_cap=30,
            verifier=DryRunVerifier(),
            recorder=recorder,
        )
    assert counts["found"] == 1
    assert "found=1" in caplog.text
    assert "dry-run.invalid" not in caplog.text
    assert company not in caplog.text


def test_a_provider_address_of_a_bad_shape_counts_as_rejected(
    db, recorder, frozen_clock, caplog
) -> None:
    class SloppyProvider:
        name = "sloppy"

        def find(self, lead, target_title):
            return [found(email="no-at-sign"), found(email="ana,bob@firm.example.com")]

    pending = pending_contact(db)
    with caplog.at_level(logging.DEBUG, logger="nod"):
        counts = search_contacts(
            db,
            SloppyProvider(),
            frozen_clock.now(),
            daily_cap=30,
            verifier=DryRunVerifier(),
            recorder=recorder,
        )
    assert counts == {"found": 0, "rejected": 1, "none": 0, "capped": 0}
    db.refresh(pending)
    assert (pending.status, pending.email) == ("awaiting_person", None)
    assert "bob@firm" not in caplog.text and "no-at-sign" not in caplog.text


@pytest.mark.usefixtures("us_only_policy")
def test_the_dry_run_provider_reports_the_country_of_the_lead(db, recorder, frozen_clock) -> None:
    pending = pending_contact(db)
    db.execute(
        text("UPDATE outreach.leads SET country = 'CA' WHERE id = :id"), {"id": pending.lead_id}
    )
    lead = lead_context(db, pending.lead_id)

    [candidate] = DryRunContactProvider().find(lead, "Owner or COO")
    counts = search_contacts(
        db,
        DryRunContactProvider(),
        frozen_clock.now(),
        daily_cap=30,
        verifier=DryRunVerifier(),
        recorder=recorder,
    )

    assert candidate.country == "CA"
    assert (counts["found"], counts["rejected"]) == (0, 1)


def test_deliverable_enters_as_ready_and_catch_all_waits_as_risky(
    db, recorder, frozen_clock
) -> None:
    deliverable = pending_contact(db, company="Deliverable Co")
    catch_all = pending_contact(
        db, company="Catch All Co", campaign=db.get(Campaign, deliverable.campaign_id)
    )

    ready = verify_and_accept(
        db,
        deliverable,
        found(),
        ScriptedVerifier(Verification.DELIVERABLE),
        recorder,
        frozen_clock.now(),
    )
    waiting = verify_and_accept(
        db,
        catch_all,
        found(email="bob@firm.example.com"),
        ScriptedVerifier(Verification.CATCH_ALL),
        recorder,
        frozen_clock.now(),
    )

    assert (ready, waiting) == ("ready", "risky")
    assert (deliverable.status, deliverable.verification) == ("ready", "deliverable")
    assert deliverable.email_verified is True
    assert (catch_all.status, catch_all.verification) == ("risky", "accept_all")
    assert catch_all.email == "bob@firm.example.com"
    assert catch_all.email_verified is False  # a catch-all address is never shown as verified
    assert catch_all.rejection_reason is None
    events = db.scalars(select(AuditEvent).where(AuditEvent.action == "contact.ready")).all()
    assert [e.details["contact_id"] for e in events] == [deliverable.id]


@pytest.mark.parametrize("verdict", [Verification.UNDELIVERABLE, Verification.UNKNOWN])
def test_an_undeliverable_or_unknown_address_leaves_the_contact_pending(
    db, recorder, frozen_clock, verdict
) -> None:
    pending = pending_contact(db)

    state = verify_and_accept(
        db, pending, found(), ScriptedVerifier(verdict), recorder, frozen_clock.now()
    )

    assert state == "awaiting_person"
    assert pending.email is None
    assert (pending.verification, pending.rejection_reason) == (verdict.value, "verification")
    assert count(db, Contact.status == "ready") == 0
    assert db.scalars(select(AuditEvent).where(AuditEvent.action == "contact.ready")).all() == []


def test_without_a_verifier_no_automatic_contact_is_ready(db, recorder, frozen_clock) -> None:
    pending = pending_contact(db)
    counts = run_search(db, recorder, DisabledVerifier(), frozen_clock.now())

    assert counts == {"found": 0, "rejected": 1, "none": 0, "capped": 0}
    db.refresh(pending)
    assert (pending.status, pending.email) == ("awaiting_person", None)
    assert (pending.verification, pending.rejection_reason) == ("unknown", "no_verifier")
    assert count(db, Contact.status == "ready") == 0
    assert calls(db) == []  # a disabled verifier is not a paid call


def test_search_tries_the_next_candidate_when_the_first_is_not_deliverable(
    db, recorder, frozen_clock
) -> None:
    class Verdicts:
        name = "by_address"
        cost_usd = Decimal(0)

        def verify(self, email: str) -> Verification:
            if email.startswith("bob@"):
                return Verification.DELIVERABLE
            return Verification.UNDELIVERABLE

    class TwoCandidates:
        name = "two"

        def find(self, lead, target_title):
            return [found(email="ana@firm.example.com"), found(email="bob@firm.example.com")]

    pending = pending_contact(db)

    counts = run_search(db, recorder, Verdicts(), frozen_clock.now(), TwoCandidates())

    assert counts == {"found": 1, "rejected": 0, "none": 0, "capped": 0}
    db.refresh(pending)
    assert (pending.email, pending.verification, pending.rejection_reason) == (
        "bob@firm.example.com",
        "deliverable",
        None,
    )


def test_a_doubtful_candidate_counts_as_found_and_spends_the_cap(
    db, recorder, frozen_clock
) -> None:
    first = pending_contact(db, company="Firm 0")
    pending_contact(db, company="Firm 1", campaign=db.get(Campaign, first.campaign_id))

    counts = run_search(
        db, recorder, ScriptedVerifier(Verification.CATCH_ALL), frozen_clock.now(), daily_cap=1
    )

    assert counts == {"found": 1, "rejected": 0, "none": 0, "capped": 1}
    assert count(db, Contact.status == "risky") == 1


def test_a_failed_verification_is_asked_again_only_the_next_day(db, recorder, frozen_clock) -> None:
    class Counting(DryRunContactProvider):
        lookups = 0

        def find(self, lead, target_title):
            Counting.lookups += 1
            return super().find(lead, target_title)

    verifier = ScriptedVerifier(Verification.UNDELIVERABLE)
    pending = pending_contact(db)

    first = run_search(db, recorder, verifier, frozen_clock.now(), Counting())
    again = run_search(db, recorder, verifier, frozen_clock.now(), Counting())

    assert first["rejected"] == 1
    assert again == {"found": 0, "rejected": 0, "none": 0, "capped": 0}
    assert (Counting.lookups, len(verifier.asked)) == (1, 1)
    frozen_clock.set(datetime(2026, 10, 10, 12, 0, tzinfo=UTC))
    tomorrow = run_search(db, recorder, verifier, frozen_clock.now(), Counting())
    assert tomorrow["rejected"] == 1
    assert Counting.lookups == 2
    db.refresh(pending)
    assert (pending.search_attempts, pending.rejection_reason) == (2, "verification")


def test_failed_verifications_spend_the_daily_cap(db, recorder, frozen_clock) -> None:
    first = pending_contact(db, company="Firm 0")
    for n in range(1, 4):
        pending_contact(db, company=f"Firm {n}", campaign=db.get(Campaign, first.campaign_id))

    counts = run_search(
        db,
        recorder,
        ScriptedVerifier(Verification.UNDELIVERABLE),
        frozen_clock.now(),
        daily_cap=2,
    )

    assert counts == {"found": 0, "rejected": 2, "none": 0, "capped": 2}


def test_a_fresh_contact_is_served_before_an_old_parked_one(db, recorder, frozen_clock) -> None:
    old = pending_contact(db, company="Old Co")
    run_search(db, recorder, ScriptedVerifier(Verification.UNDELIVERABLE), frozen_clock.now())
    fresh = pending_contact(
        db, company="Fresh Co", campaign=db.get(Campaign, old.campaign_id)
    )  # a higher id than the parked one
    frozen_clock.set(datetime(2026, 10, 10, 12, 0, tzinfo=UTC))

    counts = run_search(
        db,
        recorder,
        ScriptedVerifier(Verification.DELIVERABLE),
        frozen_clock.now(),
        daily_cap=1,
    )

    assert counts == {"found": 1, "rejected": 0, "none": 0, "capped": 1}
    db.refresh(old)
    db.refresh(fresh)
    assert (fresh.status, old.status) == ("ready", "awaiting_person")


def test_a_contact_that_fails_three_times_is_never_asked_again(db, recorder, frozen_clock) -> None:
    class Counting(DryRunContactProvider):
        lookups = 0

        def find(self, lead, target_title):
            Counting.lookups += 1
            return super().find(lead, target_title)

    verifier = ScriptedVerifier(Verification.UNDELIVERABLE)
    pending = pending_contact(db)
    for day in (9, 10, 11):
        frozen_clock.set(datetime(2026, 10, day, 12, 0, tzinfo=UTC))
        run_search(db, recorder, verifier, frozen_clock.now(), Counting())

    db.refresh(pending)
    assert Counting.lookups == 3
    assert (pending.status, pending.rejection_reason, pending.search_attempts) == (
        "awaiting_person",
        "verification_exhausted",
        3,
    )

    frozen_clock.set(datetime(2026, 10, 12, 12, 0, tzinfo=UTC))
    fourth = run_search(db, recorder, verifier, frozen_clock.now(), Counting())

    assert fourth == {"found": 0, "rejected": 0, "none": 0, "capped": 0}
    assert (Counting.lookups, len(verifier.asked)) == (3, 3)
    db.refresh(pending)
    assert pending.verification == "undeliverable"


def test_owner_can_still_add_an_exhausted_contact_by_hand(db, recorder, frozen_clock) -> None:
    verifier = ScriptedVerifier(Verification.UNDELIVERABLE)
    pending = pending_contact(db)
    for day in (9, 10, 11):
        frozen_clock.set(datetime(2026, 10, day, 12, 0, tzinfo=UTC))
        run_search(db, recorder, verifier, frozen_clock.now())

    contact = add_manual(
        db,
        lead_id=pending.lead_id,
        name="Ana",
        job_title=None,
        job_level=None,
        email="ana@firm.example.com",
        source_detail="team page",
        linkedin_url=None,
        actor=ACTOR,
        now=frozen_clock.now(),
        **DISABLED,
    )

    assert contact.id == pending.id
    assert (contact.status, contact.rejection_reason) == ("ready", None)


def test_a_success_after_a_failure_is_not_exhausted(db, recorder, frozen_clock) -> None:
    pending = pending_contact(db)
    run_search(db, recorder, ScriptedVerifier(Verification.UNDELIVERABLE), frozen_clock.now())
    frozen_clock.set(datetime(2026, 10, 10, 12, 0, tzinfo=UTC))

    run_search(db, recorder, ScriptedVerifier(Verification.DELIVERABLE), frozen_clock.now())

    db.refresh(pending)
    assert (pending.status, pending.rejection_reason, pending.search_attempts) == (
        "ready",
        None,
        2,
    )

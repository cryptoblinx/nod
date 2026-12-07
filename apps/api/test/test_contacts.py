import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from fixtures.contacts_world import (
    ACTOR,
    DISABLED,
    ScriptedVerifier,
    calls,
    count,
    found,
    pending_contact,
)
from fixtures.pipeline import (
    make_campaign,
    make_contact,
    make_footer,
    make_lead,
    make_mailbox,
    make_message,
)
from fixtures.search import search_contacts
from sqlalchemy import select, text

from nod.adapters.contacts import (
    DisabledContactProvider,
    DryRunContactProvider,
    ManualContactProvider,
    build_contact_provider,
)
from nod.adapters.verifier import DryRunVerifier, Verification
from nod.config import Settings
from nod.db.models import AuditEvent, Campaign, Contact
from nod.domain.contacts import (
    ContactRejected,
    accept_doubtful,
    accept_found,
    add_manual,
    list_by_company,
    stop_sequence,
    verify_and_accept,
)
from nod.domain.leads import lead_context
from nod.domain.legal.addresses import InvalidAddress
from nod.domain.legal.suppression import suppress
from nod.worker.jobs import JOB_NAMES, build_jobs

pytestmark = pytest.mark.usefixtures("us_only_policy")


@pytest.mark.parametrize(
    ("country", "email", "reason"),
    [
        ("DE", "ana@firm.example.com", "eu_country"),
        ("AT", "ana@firm.example.com", "eu_country"),
        ("US", "ana@firm.de", "eu_domain"),
        ("US", "ana@firm.eu", "eu_domain"),
    ],
)
def test_an_eu_contact_is_rejected_at_creation(db, frozen_clock, country, email, reason) -> None:
    pending = pending_contact(db)
    with pytest.raises(ContactRejected) as raised:
        accept_found(
            db,
            pending,
            found(country=country, email=email),
            actor=ACTOR,
            now=frozen_clock.now(),
            verification="deliverable",
        )
    assert raised.value.reason == reason
    assert email not in str(raised.value)
    db.refresh(pending)
    assert pending.status == "awaiting_person"
    assert pending.email is None
    assert count(db, Contact.status == "ready") == 0


def test_an_eu_manual_address_is_rejected_at_creation(db, frozen_clock) -> None:
    pending = pending_contact(db)
    with pytest.raises(ContactRejected) as raised:
        add_manual(
            db,
            lead_id=pending.lead_id,
            name="Ana",
            job_title=None,
            job_level=None,
            email="ana@firm.de",
            source_detail="team page",
            linkedin_url=None,
            actor=ACTOR,
            now=frozen_clock.now(),
            **DISABLED,
        )
    assert raised.value.reason == "eu_domain"
    assert count(db, Contact.status == "ready") == 0


def test_a_contact_without_a_verifiable_source_never_enters(db, frozen_clock) -> None:
    pending = pending_contact(db)
    with pytest.raises(ContactRejected) as raised:
        add_manual(
            db,
            lead_id=pending.lead_id,
            name="Ana",
            job_title=None,
            job_level=None,
            email="ana@firm.example.com",
            source_detail="  ",
            linkedin_url=None,
            actor=ACTOR,
            now=frozen_clock.now(),
            **DISABLED,
        )
    assert raised.value.reason == "no_source"
    with pytest.raises(ContactRejected) as raised:
        accept_found(
            db,
            pending,
            found(source="web", email_verified=False),
            actor=ACTOR,
            now=frozen_clock.now(),
            verification="deliverable",
        )
    assert raised.value.reason == "no_source"
    db.refresh(pending)
    assert pending.status == "awaiting_person"
    assert count(db, Contact.status == "ready") == 0


def test_a_suppressed_address_is_not_added(db, frozen_clock) -> None:
    pending = pending_contact(db)
    suppress(
        db,
        kind="domain",
        value="firm.example.com",
        reason="unsubscribed",
        source="test",
        actor=ACTOR,
    )
    with pytest.raises(ContactRejected) as raised:
        accept_found(
            db, pending, found(), actor=ACTOR, now=frozen_clock.now(), verification="deliverable"
        )
    assert raised.value.reason == "suppressed"
    db.refresh(pending)
    assert (pending.status, pending.email) == ("awaiting_person", None)


def test_an_address_already_used_by_another_contact_is_a_duplicate(db, frozen_clock) -> None:
    pending = pending_contact(db)
    other = pending_contact(
        db, company="Other Firm", campaign=db.get(Campaign, pending.campaign_id)
    )
    accept_found(
        db, pending, found(), actor=ACTOR, now=frozen_clock.now(), verification="deliverable"
    )
    with pytest.raises(ContactRejected) as raised:
        accept_found(
            db,
            other,
            found(email="  ANA@firm.example.com "),
            actor=ACTOR,
            now=frozen_clock.now(),
            verification="deliverable",
        )
    assert raised.value.reason == "duplicate"


def test_an_accepted_contact_is_filled_normalized_and_audited(db, frozen_clock) -> None:
    pending = pending_contact(db)
    contact = accept_found(
        db,
        pending,
        found(email=" Ana@Firm.Example.com "),
        actor=ACTOR,
        now=frozen_clock.now(),
        verification="deliverable",
    )
    assert contact is pending
    assert contact.status == "ready"
    assert contact.email == "ana@firm.example.com"
    assert (contact.name, contact.job_title, contact.job_level) == (
        "Ana Brandco",
        "Owner",
        "business_owner",
    )
    assert (contact.source, contact.source_detail, contact.email_verified) == (
        "web",
        "team page",
        True,
    )
    assert contact.linkedin_url == "https://www.linkedin.com/in/ana-example"
    assert contact.updated_at == frozen_clock.now()
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "contact.ready")).one()
    assert event.details == {
        "contact_id": contact.id,
        "lead_id": str(contact.lead_id),
        "source": "web",
    }


def test_dry_run_contacts_use_the_reserved_invalid_domain(db, recorder, frozen_clock) -> None:
    pending = pending_contact(db)
    lead = lead_context(db, pending.lead_id)
    candidates = DryRunContactProvider().find(lead, "Owner or COO")
    assert len(candidates) == 1
    assert candidates[0].email.endswith("@dry-run.invalid")
    assert candidates[0].email == f"owner.{pending.lead_id.hex[:8]}@dry-run.invalid"
    assert (candidates[0].source, candidates[0].email_verified) == ("dry_run", True)
    counts = search_contacts(
        db,
        DryRunContactProvider(),
        frozen_clock.now(),
        daily_cap=30,
        verifier=DryRunVerifier(),
        recorder=recorder,
    )
    assert counts == {"found": 1, "rejected": 0, "none": 0, "capped": 0}
    db.refresh(pending)
    assert pending.status == "ready"
    assert pending.email.endswith("@dry-run.invalid")


def test_manual_add_fills_the_pending_contact_of_the_lead(db, frozen_clock) -> None:
    pending = pending_contact(db)
    contact = add_manual(
        db,
        lead_id=pending.lead_id,
        name="Ana Brandco",
        job_title="Owner",
        job_level="business_owner",
        email="Ana@Firm.Example.com",
        source_detail="Team page, brandco.example.com/team",
        linkedin_url=None,
        actor=ACTOR,
        now=frozen_clock.now(),
        **DISABLED,
    )
    assert contact.id == pending.id
    assert contact.status == "ready"
    assert (contact.source, contact.email_verified) == ("manual", False)
    assert contact.email == "ana@firm.example.com"
    assert count(db, Contact.lead_id == pending.lead_id) == 1


def test_manual_add_creates_a_second_contact_when_the_lead_has_none_pending(
    db, frozen_clock
) -> None:
    pending = pending_contact(db)
    first = accept_found(
        db, pending, found(), actor=ACTOR, now=frozen_clock.now(), verification="deliverable"
    )
    second = add_manual(
        db,
        lead_id=first.lead_id,
        name="Bob Brandco",
        job_title="COO",
        job_level="coo",
        email="bob@firm.example.com",
        source_detail="LinkedIn profile",
        linkedin_url="https://www.linkedin.com/in/bob-example",
        actor=ACTOR,
        now=frozen_clock.now(),
        **DISABLED,
    )
    assert second.id != first.id
    assert second.lead_id == first.lead_id
    assert second.status == "ready"
    assert second.unsubscribe_token != first.unsubscribe_token
    assert (second.country, second.us_state, second.campaign_id, second.variant) == (
        first.country,
        first.us_state,
        first.campaign_id,
        first.variant,
    )
    assert count(db, Contact.lead_id == first.lead_id) == 2


def test_manual_add_for_a_lead_outreach_never_took_is_refused(db, frozen_clock) -> None:
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    lead_id = make_lead(db, campaign=campaign).id
    with pytest.raises(LookupError):
        add_manual(
            db,
            lead_id=lead_id,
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
    assert count(db) == 0


def test_stop_sequence_stops_once(db, frozen_clock) -> None:
    contact = accept_found(
        db,
        pending_contact(db),
        found(),
        actor=ACTOR,
        now=frozen_clock.now(),
        verification="deliverable",
    )
    stop_sequence(db, contact, "replied", frozen_clock.now())
    assert (contact.sequence_stopped_at, contact.stop_reason) == (
        frozen_clock.now(),
        "replied",
    )
    frozen_clock.set(datetime(2026, 10, 10, 12, 0, tzinfo=UTC))
    stop_sequence(db, contact, "unsubscribe", frozen_clock.now())
    assert contact.stop_reason == "replied"
    assert contact.sequence_stopped_at == datetime(2026, 10, 9, 12, 0, tzinfo=UTC)


def test_list_by_company_shows_the_company_and_the_last_message(db, frozen_clock) -> None:
    pending_a = pending_contact(db, company="Alpha Accounting")
    campaign = db.get(Campaign, pending_a.campaign_id)
    pending_b = pending_contact(db, company="Beta Books", campaign=campaign)
    contact_a = accept_found(
        db, pending_a, found(), actor=ACTOR, now=frozen_clock.now(), verification="deliverable"
    )
    footer = make_footer(db)
    make_message(db, contact=contact_a, step_number=1, status="discarded", footer=footer)
    make_message(db, contact=contact_a, step_number=2, status="in_review", footer=footer)
    page = list_by_company(db, status=None, limit=10, offset=0)
    assert page.total == 2
    first, second = page.items
    assert (first.company, first.website) == ("Alpha Accounting", "https://brandco.example.com")
    assert first.contact_id == contact_a.id
    assert first.lead_id == contact_a.lead_id
    assert first.email == "ana@firm.example.com"
    assert (first.status, first.source, first.source_detail) == (
        "ready",
        "web",
        "team page",
    )
    assert first.last_message_status == "in_review"
    assert first.last_message_dry_run is True
    assert (second.company, second.contact_id) == ("Beta Books", pending_b.id)
    assert second.last_message_status is None
    assert second.last_message_dry_run is False
    pending_only = list_by_company(db, status="awaiting_person", limit=10, offset=0)
    assert [row.company for row in pending_only.items] == ["Beta Books"]
    assert pending_only.total == 1
    assert list_by_company(db, status=None, limit=1, offset=1).items[0].company == "Beta Books"


def test_build_contact_provider_picks_the_implementation() -> None:
    base: dict[str, Any] = {"database_url": "postgresql+psycopg://u@localhost/x", "_env_file": None}
    assert isinstance(build_contact_provider(Settings(**base)), ManualContactProvider)
    assert isinstance(
        build_contact_provider(Settings(contact_provider="disabled", **base)),
        DisabledContactProvider,
    )
    assert isinstance(
        build_contact_provider(Settings(contact_provider="dry_run", **base)),
        DryRunContactProvider,
    )
    assert Settings(**base).contact_search_daily_cap == 30


def test_the_search_job_is_registered_hourly() -> None:
    settings = Settings(database_url="postgresql+psycopg://u@localhost/x", _env_file=None)
    jobs = {job.name: job for job in build_jobs(settings, lambda: None)}
    assert "find_contacts" in JOB_NAMES
    assert jobs["find_contacts"].schedule.seconds == 3600


@pytest.mark.parametrize(
    "email", ["ana,bob@firm.example.com", "ana@firm.example.com.", "ana@firm.de.", "no-at-sign"]
)
def test_a_malformed_manual_address_is_refused_and_the_contact_stays_pending(
    db, frozen_clock, email
) -> None:
    pending = pending_contact(db)
    with pytest.raises(InvalidAddress):
        add_manual(
            db,
            lead_id=pending.lead_id,
            name="Ana Brandco",
            job_title=None,
            job_level=None,
            email=email,
            source_detail="team page",
            linkedin_url=None,
            actor=ACTOR,
            now=frozen_clock.now(),
            **DISABLED,
        )
    db.refresh(pending)
    assert (pending.status, pending.email) == ("awaiting_person", None)


@pytest.mark.parametrize("status", ["discarded", "replied", "meeting"])
def test_a_manual_contact_for_a_lead_that_is_not_mailable_is_refused(
    db, frozen_clock, status
) -> None:
    pending = pending_contact(db)
    db.execute(
        text("UPDATE outreach.leads SET status = :status WHERE id = :id"),
        {"status": status, "id": pending.lead_id},
    )
    with pytest.raises(ContactRejected) as caught:
        add_manual(
            db,
            lead_id=pending.lead_id,
            name="Ana Brandco",
            job_title=None,
            job_level=None,
            email="ana@firm.example.com",
            source_detail="team page",
            linkedin_url=None,
            actor=ACTOR,
            now=frozen_clock.now(),
            **DISABLED,
        )
    assert caught.value.reason == "lead_not_mailable"


def test_a_manual_contact_takes_the_country_of_the_lead(db, frozen_clock) -> None:
    pending = pending_contact(db)
    db.execute(
        text("UPDATE outreach.leads SET country = 'CA' WHERE id = :id"), {"id": pending.lead_id}
    )  # the lead's country was corrected after the contact was made

    with pytest.raises(ContactRejected) as raised:
        add_manual(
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

    assert raised.value.reason == "non_us_country"
    assert count(db, Contact.status == "ready") == 0


@pytest.mark.parametrize("verification", ["unverified", "unknown", "accept_all"])
def test_the_door_to_ready_refuses_an_automatic_candidate_that_is_not_deliverable(
    db, frozen_clock, verification
) -> None:
    pending = pending_contact(db)
    with pytest.raises(ValueError, match="deliverable"):
        accept_found(
            db,
            pending,
            found(),
            actor=ACTOR,
            now=frozen_clock.now(),
            verification=verification,
        )
    assert pending.status == "awaiting_person"


def test_a_manual_contact_is_ready_but_marked_unverified_when_unknown(db, frozen_clock) -> None:
    pending = pending_contact(db)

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

    assert (contact.status, contact.verification) == ("ready", "unverified")
    assert contact.email_verified is False


@pytest.mark.parametrize(
    ("verdict", "expected_verified"),
    [
        (Verification.DELIVERABLE, True),
        (Verification.CATCH_ALL, False),
        (Verification.UNDELIVERABLE, False),
        (Verification.UNKNOWN, False),
    ],
)
def test_a_manual_contact_is_always_ready_and_shows_what_the_verifier_said(
    db, recorder, frozen_clock, verdict, expected_verified
) -> None:
    pending = pending_contact(db)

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
        verifier=ScriptedVerifier(verdict),
        recorder=recorder,
    )

    assert contact.status == "ready"
    assert contact.verification == verdict.value
    assert contact.email_verified is expected_verified
    assert len(calls(db)) == 1


def test_a_second_manual_contact_is_verified_too(db, recorder, frozen_clock) -> None:
    first = accept_found(
        db,
        pending_contact(db),
        found(),
        actor=ACTOR,
        now=frozen_clock.now(),
        verification="deliverable",
    )

    second = add_manual(
        db,
        lead_id=first.lead_id,
        name="Bob",
        job_title=None,
        job_level=None,
        email="bob@firm.example.com",
        source_detail="LinkedIn",
        linkedin_url=None,
        actor=ACTOR,
        now=frozen_clock.now(),
        verifier=ScriptedVerifier(Verification.CATCH_ALL),
        recorder=recorder,
    )

    assert (second.status, second.verification) == ("ready", "accept_all")


def test_a_manual_address_a_rule_refuses_is_never_sent_to_the_verifier(
    db, recorder, frozen_clock
) -> None:
    pending = pending_contact(db)
    verifier = ScriptedVerifier(Verification.DELIVERABLE)

    with pytest.raises(ContactRejected):
        add_manual(
            db,
            lead_id=pending.lead_id,
            name="Ana",
            job_title=None,
            job_level=None,
            email="ana@firm.de",
            source_detail="team page",
            linkedin_url=None,
            actor=ACTOR,
            now=frozen_clock.now(),
            verifier=verifier,
            recorder=recorder,
        )

    assert verifier.asked == []
    assert calls(db) == []


def test_each_verification_is_recorded_in_agent_calls_with_its_cost(
    db, recorder, frozen_clock
) -> None:
    pending = pending_contact(db)
    verifier = ScriptedVerifier(Verification.DELIVERABLE, cost="0.004")

    verify_and_accept(db, pending, found(), verifier, recorder, frozen_clock.now())

    [row] = calls(db)
    assert (row.command, row.model, row.message_id, row.ok) == (
        "verify",
        "scripted",
        None,
        True,
    )
    assert row.cost_usd == Decimal("0.004")
    assert (row.tokens_in, row.tokens_out) == (0, 0)


def test_a_verifier_that_fails_is_recorded_as_failed_and_reads_as_unknown(
    db, recorder, frozen_clock, caplog
) -> None:
    pending = pending_contact(db)

    with caplog.at_level(logging.DEBUG, logger="nod"):
        state = verify_and_accept(
            db, pending, found(), ScriptedVerifier(None), recorder, frozen_clock.now()
        )

    assert state == "awaiting_person"
    assert (pending.verification, pending.rejection_reason) == ("unknown", "verification")
    [row] = calls(db)
    assert (row.ok, row.cost_usd) == (False, Decimal(0))
    assert "firm.example.com" not in caplog.text and "provider down" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_a_candidate_a_rule_refuses_is_never_sent_to_the_verifier(
    db, recorder, frozen_clock
) -> None:
    pending = pending_contact(db)
    verifier = ScriptedVerifier(Verification.DELIVERABLE)

    with pytest.raises(ContactRejected):
        verify_and_accept(
            db, pending, found(email="ana@firm.de"), verifier, recorder, frozen_clock.now()
        )

    assert verifier.asked == []
    assert calls(db) == []


def test_only_a_pending_contact_can_be_verified_and_filled(db, recorder, frozen_clock) -> None:
    ready = accept_found(
        db,
        pending_contact(db),
        found(),
        actor=ACTOR,
        now=frozen_clock.now(),
        verification="deliverable",
    )
    with pytest.raises(ValueError, match="pending"):
        verify_and_accept(
            db,
            ready,
            found(email="x@firm.example.com"),
            ScriptedVerifier(Verification.DELIVERABLE),
            recorder,
            frozen_clock.now(),
        )


def doubtful_contact(db, company: str = "Doubt Co") -> Contact:
    campaign = db.scalars(select(Campaign)).first()
    return make_contact(
        db,
        campaign=campaign,
        lead_id=make_lead(db, campaign=campaign, company=company).id,
        source="web",
        status="risky",
        verification="accept_all",
        email_verified=False,
    )


def test_owner_can_accept_a_doubtful_contact_and_it_is_audited(db, frozen_clock) -> None:
    pending_contact(db)
    doubtful = doubtful_contact(db)

    contact = accept_doubtful(db, doubtful.id, actor="user:admin", now=frozen_clock.now())

    assert contact is doubtful
    assert (contact.status, contact.verification) == ("ready", "accept_all")
    assert contact.email_verified is False
    assert contact.updated_at == frozen_clock.now()
    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "contact.accepted_doubtful")
    ).one()
    assert (event.actor, event.entity, event.details) == (
        "user:admin",
        "contact",
        {"contact_id": doubtful.id},
    )


@pytest.mark.parametrize("status", ["ready", "awaiting_person", "rejected"])
def test_only_a_doubtful_contact_can_be_accepted_as_doubtful(db, frozen_clock, status) -> None:
    campaign = db.get(Campaign, pending_contact(db).campaign_id)
    other = make_contact(
        db,
        campaign=campaign,
        lead_id=make_lead(db, campaign=campaign, company="Other Co").id,
        email=None if status != "ready" else "other@firm.example.com",
        source=None if status != "ready" else "manual",
        source_detail=None if status != "ready" else "team page",
        status=status,
    )

    with pytest.raises(ContactRejected) as raised:
        accept_doubtful(db, other.id, actor=ACTOR, now=frozen_clock.now())

    assert raised.value.reason == "not_risky"
    assert other.status == status
    assert (
        db.scalars(select(AuditEvent).where(AuditEvent.action == "contact.accepted_doubtful")).all()
        == []
    )


def test_accepting_an_unknown_contact_as_doubtful_is_a_lookup_error(db, frozen_clock) -> None:
    with pytest.raises(LookupError):
        accept_doubtful(db, 987654, actor=ACTOR, now=frozen_clock.now())


def test_the_contact_list_shows_the_verification_and_filters_doubtful(db, frozen_clock) -> None:
    pending_contact(db)
    doubtful_contact(db)

    page = list_by_company(db, status="risky", limit=10, offset=0)

    assert [(row.company, row.verification) for row in page.items] == [("Doubt Co", "accept_all")]

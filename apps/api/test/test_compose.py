"""Drafting: the daily caps, first emails, and one bad item never stopping the others."""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import pytest
from fixtures.compose_world import (
    NOW,
    RecordingDrafter,
    build_world,
    mark_sent,
    promote_to_autonomous,
    run,
    stored,
)
from fixtures.pipeline import (
    BASE_URL,
    make_mailbox,
    make_message,
)
from sqlalchemy import text

from nod.db.engine import make_session_factory
from nod.db.models import Contact, Message
from nod.domain.contacts import stop_sequence
from nod.domain.drafting import compose
from nod.domain.drafting.compose import (
    FIRST_EMAIL_DAILY_CAP,
    FOLLOW_UP_DAILY_CAP,
    MAX_DRAFT_ATTEMPTS,
    draft_due,
    review_date,
)
from nod.domain.drafting.compose_candidates import first_email_cap
from nod.domain.drafting.drafter import (
    Draft,
    DraftRequest,
)
from nod.domain.legal.footer import footer_for_contact
from nod.domain.legal.suppression import suppress
from nod.domain.messages.hashing import content_hash


def test_the_caps_are_the_numbers_in_the_rules() -> None:
    assert (FIRST_EMAIL_DAILY_CAP, FOLLOW_UP_DAILY_CAP, MAX_DRAFT_ATTEMPTS) == (25, 60, 2)


def test_first_emails_stop_at_25_a_day_in_with_approval(engine, db, frozen_clock) -> None:
    build_world(db, contacts=30)
    drafter = RecordingDrafter()

    counts = run(engine, drafter)

    assert counts["first"] == 25
    assert counts["capped"] == 5
    rows = stored(engine)
    assert len(rows) == 25
    assert {row.status for row in rows} == {"draft"}
    assert len(drafter.requests) == 25
    assert counts == {
        "first": 25,
        "follow_ups": 0,
        "redone": 0,
        "invalid": 0,
        "skipped_no_signal": 0,
        "skipped_no_footer": 0,
        "skipped_no_offer": 0,
        "skipped_suppressed": 0,
        "skipped_stopped": 0,
        "skipped_lead_state": 0,
        "capped": 5,
    }


def test_a_stored_first_email_carries_what_review_and_sending_need(
    engine, db, frozen_clock
) -> None:
    world = build_world(db)
    run(engine, RecordingDrafter())

    [row] = stored(engine)

    contact = world.contacts[0]
    footer_text = footer_for_contact(
        world.footer, token=contact.unsubscribe_token, base_url=BASE_URL
    )
    assert (row.step_number, row.status, row.problems, row.reason) == (1, "draft", [], None)
    assert row.contact_id == contact.id
    assert row.campaign_id == world.campaign.id
    assert row.mailbox_id == world.mailbox.id
    assert row.footer_version == world.footer.version
    assert row.expires_on == date(2026, 11, 2)
    assert row.created_at == NOW
    assert row.draft_attempts == 1
    assert row.content_hash == content_hash(
        row.subject, row.body, footer_text, world.mailbox.display_name
    )


def test_the_cap_day_is_the_operators_date(engine, db, frozen_clock, madrid_day) -> None:
    build_world(db, contacts=30)
    before_midnight = datetime(2026, 11, 2, 22, 59, tzinfo=UTC)  # 23:59 in Madrid
    after_midnight = datetime(2026, 11, 2, 23, 1, tzinfo=UTC)  # 00:01 on the 3rd in Madrid
    assert review_date(before_midnight) == date(2026, 11, 2)
    assert review_date(after_midnight) == date(2026, 11, 3)

    first_day = run(engine, RecordingDrafter(), before_midnight)
    second_day = run(engine, RecordingDrafter(), after_midnight)

    assert first_day["first"] == 25
    assert second_day["first"] == 5
    assert second_day["capped"] == 0
    assert len(stored(engine)) == 30
    assert len(stored(engine, Message.expires_on == date(2026, 11, 3))) == 5


def test_autonomous_uses_the_mailbox_limits_instead(engine, db, frozen_clock) -> None:
    build_world(db, contacts=30, mailbox_limit=20)
    promote_to_autonomous(db, NOW)

    counts = run(engine, RecordingDrafter())

    assert counts["first"] == 20
    assert counts["capped"] == 10


def test_autonomous_cap_is_20_while_the_mailbox_is_in_its_ramp(engine, db, frozen_clock) -> None:
    world = build_world(db, contacts=30, mailbox_limit=30)
    promote_to_autonomous(db, NOW)

    assert world.mailbox.ramp_start is None
    assert first_email_cap(db, NOW) == 20
    counts = run(engine, RecordingDrafter())
    assert counts["first"] == 20
    assert counts["capped"] == 10


def test_autonomous_cap_is_the_mailbox_limit_after_four_weeks_of_ramp(
    engine, db, frozen_clock
) -> None:
    world = build_world(db, contacts=35, mailbox_limit=30)
    world.mailbox.ramp_start = NOW.date() - timedelta(days=28)
    db.commit()
    promote_to_autonomous(db, NOW)

    assert first_email_cap(db, NOW) == 30
    counts = run(engine, RecordingDrafter())
    assert counts["first"] == 30
    assert counts["capped"] == 5
    world.mailbox.ramp_start = NOW.date() - timedelta(days=27)
    db.commit()
    assert first_email_cap(db, NOW) == 20


def test_autonomous_ignores_mailboxes_that_cannot_send(engine, db, frozen_clock) -> None:
    world = build_world(db, contacts=30, mailbox_limit=20)
    paused = make_mailbox(db, daily_limit=30)
    paused.send_status = "paused"
    off = make_mailbox(db, daily_limit=30, send_mode="disabled")
    assert off.id != paused.id
    db.commit()
    promote_to_autonomous(db, NOW)

    assert run(engine, RecordingDrafter())["first"] == 20
    assert world.mailbox.daily_limit == 20


def test_the_campaign_limit_also_caps_its_first_emails(engine, db, frozen_clock) -> None:
    build_world(db, contacts=10, campaign_limit=4)

    counts = run(engine, RecordingDrafter())

    assert counts["first"] == 4
    assert counts["capped"] == 6
    assert run(engine, RecordingDrafter())["first"] == 0


def test_follow_ups_stop_at_60_and_wait_for_their_due_day(engine, db, frozen_clock) -> None:
    world = build_world(db, contacts=70)
    sent_at = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
    for contact in world.contacts:
        mark_sent(db, contact, world.footer, sent_at)
    db.commit()
    drafter = RecordingDrafter()

    too_early = run(engine, drafter, datetime(2026, 11, 4, 12, 0, tzinfo=UTC))
    assert too_early["follow_ups"] == 0
    assert drafter.requests == []

    due = run(engine, drafter, datetime(2026, 11, 5, 8, 0, tzinfo=UTC))
    assert due["follow_ups"] == 60
    assert due["capped"] == 10
    assert len(stored(engine, Message.step_number == 2)) == 60

    later = run(engine, drafter, datetime(2026, 11, 5, 15, 0, tzinfo=UTC))
    assert later["follow_ups"] == 0
    assert later["capped"] == 10


def test_a_follow_up_is_drafted_the_day_it_falls_due_in_the_operators_zone(
    engine, db, frozen_clock, madrid_day
) -> None:
    world = build_world(db)
    # 23:30 UTC on the 2nd is 00:30 on the 3rd in Madrid, so the 3 days are up on the 6th there.
    mark_sent(db, world.contacts[0], world.footer, datetime(2026, 11, 2, 23, 30, tzinfo=UTC))
    db.commit()
    still_the_5th_in_madrid = datetime(2026, 11, 5, 22, 59, tzinfo=UTC)
    the_6th_in_madrid = datetime(2026, 11, 5, 23, 1, tzinfo=UTC)

    assert run(engine, RecordingDrafter(), still_the_5th_in_madrid)["follow_ups"] == 0
    assert run(engine, RecordingDrafter(), the_6th_in_madrid)["follow_ups"] == 1


def test_a_stopped_sequence_gets_no_follow_up(engine, db, frozen_clock) -> None:
    world = build_world(db, contacts=2)
    for contact in world.contacts:
        mark_sent(db, contact, world.footer, NOW)
    stop_sequence(db, world.contacts[0], "replied", NOW)
    db.commit()

    counts = run(engine, RecordingDrafter(), NOW + timedelta(days=4))

    assert counts["follow_ups"] == 1
    [follow_up] = stored(engine, Message.step_number == 2)
    assert follow_up.contact_id == world.contacts[1].id


def test_a_stopped_contact_gets_no_first_email(engine, db, frozen_clock) -> None:
    world = build_world(db)
    stop_sequence(db, world.contacts[0], "unsubscribe", NOW)
    db.commit()

    assert run(engine, RecordingDrafter())["first"] == 0


@dataclass
class ChangesTheContact(RecordingDrafter):
    """While it drafts, another session stops the contact's sequence or suppresses its address."""

    factory: object = None
    contact_id: int = 0
    stop: bool = True

    def draft(self, request: DraftRequest) -> Draft:
        with self.factory() as other:
            contact = other.get(Contact, self.contact_id)
            if self.stop:
                stop_sequence(other, contact, "replied", NOW)
            else:
                suppress(
                    other,
                    kind="email",
                    value=contact.email,
                    reason="unsubscribed",
                    source="t",
                    actor="t",
                )
            other.commit()
        return super().draft(request)


@pytest.mark.parametrize(
    ("stop", "key"), [(True, "skipped_stopped"), (False, "skipped_suppressed")]
)
def test_a_contact_stopped_or_suppressed_while_drafting_gets_no_row(
    engine, db, frozen_clock, stop, key
) -> None:
    world = build_world(db, contacts=2)
    factory = make_session_factory(engine)
    drafter = ChangesTheContact(factory=factory, contact_id=world.contacts[0].id, stop=stop)

    counts = draft_due(factory, drafter, NOW, unsubscribe_base_url=BASE_URL)

    assert counts[key] == 1
    assert counts["first"] == 1
    assert [row.contact_id for row in stored(engine)] == [world.contacts[1].id]


@pytest.mark.parametrize(
    ("stop", "key"), [(True, "skipped_stopped"), (False, "skipped_suppressed")]
)
def test_a_redo_whose_contact_changed_while_drafting_is_left_as_it_was(
    engine, db, frozen_clock, stop, key
) -> None:
    world = build_world(db)
    message = make_message(db, contact=world.contacts[0], status="draft", footer=world.footer)
    message.redo_note = "Shorter."
    db.commit()
    factory = make_session_factory(engine)
    drafter = ChangesTheContact(factory=factory, contact_id=world.contacts[0].id, stop=stop)

    counts = draft_due(factory, drafter, NOW, unsubscribe_base_url=BASE_URL)

    [row] = stored(engine)
    assert (row.subject, row.body, row.redo_note) == (
        message.subject,
        message.body,
        "Shorter.",
    )
    assert (counts[key], counts["redone"]) == (1, 0)


def test_a_redo_of_a_stopped_contact_is_not_even_drafted(engine, db, frozen_clock) -> None:
    world = build_world(db)
    message = make_message(db, contact=world.contacts[0], status="draft", footer=world.footer)
    message.redo_note = "Shorter."
    stop_sequence(db, world.contacts[0], "replied", NOW)
    db.commit()
    drafter = RecordingDrafter()

    counts = run(engine, drafter)

    assert drafter.requests == []
    assert counts["skipped_stopped"] == 1


def test_a_doubtful_contact_is_never_drafted(engine, db, frozen_clock) -> None:
    world = build_world(db, contacts=2)
    world.contacts[0].status = "risky"
    world.contacts[0].verification = "accept_all"
    db.commit()
    drafter = RecordingDrafter()

    counts = run(engine, drafter)

    assert counts["first"] == 1
    assert [row.contact_id for row in stored(engine)] == [world.contacts[1].id]
    assert len(drafter.requests) == 1


def test_a_redo_of_a_contact_that_is_no_longer_ready_is_not_drafted(
    engine, db, frozen_clock
) -> None:
    world = build_world(db)
    message = make_message(db, contact=world.contacts[0], status="draft", footer=world.footer)
    message.redo_note = "Shorter."
    world.contacts[0].status = "risky"
    db.commit()
    drafter = RecordingDrafter()

    counts = run(engine, drafter)

    assert drafter.requests == []
    assert (counts["skipped_suppressed"], counts["redone"]) == (1, 0)
    [row] = stored(engine)
    assert row.redo_note == "Shorter."


@dataclass
class ExplodesOnce(RecordingDrafter):
    calls: int = 0

    def draft(self, request: DraftRequest) -> Draft:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("lead data that must not reach the log line")
        return super().draft(request)


def test_an_unexpected_error_on_one_item_does_not_stop_the_others(
    engine, db, frozen_clock, caplog
) -> None:
    build_world(db, contacts=2)
    drafter = ExplodesOnce()

    with caplog.at_level(logging.INFO):
        counts = run(engine, drafter)

    assert (counts["invalid"], counts["first"]) == (1, 1)
    assert len(drafter.requests) == 1
    [row] = stored(engine)
    assert row.status == "draft"
    failure = next(r for r in caplog.records if "drafting item failed" in r.getMessage())
    assert "RuntimeError" in failure.getMessage()
    assert "lead data" not in failure.getMessage()
    assert f"message_id={drafter.requests[0].message_id - 1}" in failure.getMessage()


def test_a_failure_while_storing_one_item_does_not_stop_the_others(
    engine, db, frozen_clock, monkeypatch
) -> None:
    build_world(db, contacts=2)
    real_store = compose._store
    calls = []

    def store_that_fails_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database went away")
        return real_store(*args, **kwargs)

    monkeypatch.setattr(compose, "_store", store_that_fails_once)

    counts = run(engine, RecordingDrafter())

    assert (counts["invalid"], counts["first"]) == (1, 1)
    assert len(stored(engine)) == 1


def test_a_paused_campaign_drafts_nothing_new(engine, db, frozen_clock) -> None:
    world = build_world(db)
    world.campaign.status = "paused"
    db.commit()

    counts = run(engine, RecordingDrafter())

    assert counts["first"] == 0
    assert stored(engine) == []


@pytest.mark.parametrize("status", ["replied", "meeting", "discarded"])
def test_a_lead_past_contacted_gets_no_first_email(engine, db, frozen_clock, status) -> None:
    world = build_world(db)
    db.execute(
        text("UPDATE outreach.leads SET status = :status WHERE id = :id"),
        {"status": status, "id": world.contacts[0].lead_id},
    )
    db.commit()
    drafter = RecordingDrafter()

    counts = run(engine, drafter)

    assert (counts["first"], counts["skipped_lead_state"]) == (0, 1)
    assert drafter.requests == []
    assert stored(engine) == []


def test_a_follow_up_of_a_lead_that_replied_is_not_drafted(engine, db, frozen_clock) -> None:
    world = build_world(db)
    mark_sent(db, world.contacts[0], world.footer, NOW - timedelta(days=5))
    db.execute(
        text("UPDATE outreach.leads SET status = 'replied' WHERE id = :id"),
        {"id": world.contacts[0].lead_id},
    )
    db.commit()

    counts = run(engine, RecordingDrafter())

    assert (counts["follow_ups"], counts["skipped_lead_state"]) == (0, 1)

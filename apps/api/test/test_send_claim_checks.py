"""Checks made when a message is claimed, after the guards: building the email itself."""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from fixtures.reply_world import answer_for, scene, with_assistant
from fixtures.send_world import CHICAGO, NOW, World

from nod.domain.sending.claim import _last_send

BAD_ADDRESS = "ana,bob@firm.example.com"


def test_an_address_corrupted_in_the_database_goes_to_review_and_the_queue_moves_on(
    world: World, caplog
) -> None:
    broken = world.message()
    good = world.message()
    world.sql(
        "UPDATE outreach.contacts SET email = :email WHERE id = :id",
        email=BAD_ADDRESS,
        id=broken.contact_id,
    )

    with caplog.at_level(logging.DEBUG, logger="nod"):
        counts = world.tick()

    first = world.stored(broken)
    assert (first.status, first.reason) == ("in_review", "mime")
    assert (first.approved_by, first.approved_hash, first.scheduled_for) == (None, None, None)
    assert world.stored(good).status == "sent"
    assert (counts["sent"], counts["to_review"]) == (1, 1)
    assert world.counter() == 1  # the refused message never took a slot of the day
    assert len(world.emls()) == 1
    assert "send.to_review" in world.audit_actions()
    assert BAD_ADDRESS not in caplog.text
    assert "bob@firm" not in caplog.text
    assert "mime" in caplog.text


def test_a_display_name_with_a_line_break_goes_to_review_instead_of_crashing(
    world: World, caplog
) -> None:
    world.sql(
        "UPDATE outreach.mailboxes SET display_name = :name WHERE id = :id",
        name="Sam\r\nBcc: someone@other.example.com",
        id=world.mailbox.id,
    )
    world.db.refresh(world.mailbox)
    message = world.message()  # approved after the name was corrupted, so its hash matches

    with caplog.at_level(logging.DEBUG, logger="nod"):
        counts = world.tick()

    stored = world.stored(message)
    assert (stored.status, stored.reason) == ("in_review", "mime")
    assert counts["sent"] == 0
    assert world.emls() == []
    assert "someone@other.example.com" not in caplog.text


def test_a_tick_after_a_mime_refusal_runs_normally(world: World) -> None:
    broken = world.message()
    world.sql(
        "UPDATE outreach.contacts SET email = :email WHERE id = :id",
        email=BAD_ADDRESS,
        id=broken.contact_id,
    )
    world.tick()
    later = world.message()

    assert world.tick()["sent"] == 1
    assert world.stored(later).status == "sent"
    assert world.stored(broken).status == "in_review"


# --- guard 12: only qualified and contacted leads are mailable ----------------------


@pytest.mark.parametrize("status", ["replied", "meeting"])
def test_a_lead_past_contacted_is_discarded_at_send(world: World, status) -> None:
    message = world.message()
    world.sql(
        "UPDATE outreach.leads SET status = :status WHERE id = :id",
        status=status,
        id=world.contact_of(message).lead_id,
    )

    counts = world.tick()

    stored = world.stored(message)
    assert (stored.status, stored.reason) == ("discarded", "lead_not_mailable")
    assert (counts["sent"], counts["discarded"]) == (0, 1)
    assert world.emls() == []


def test_a_follow_up_to_a_contacted_lead_still_goes_out(world: World) -> None:
    message = world.message()
    world.sql(
        "UPDATE outreach.leads SET status = 'contacted' WHERE id = :id",
        id=world.contact_of(message).lead_id,
    )

    assert world.tick()["sent"] == 1


# --- guard 14: the recipient's window at send time -------------------------------------


def test_a_message_due_at_three_in_the_morning_waits_for_eight(world: World, frozen_clock) -> None:
    three_am = datetime(2026, 11, 3, 3, 0, tzinfo=CHICAGO)  # Tuesday, recipient in Texas
    frozen_clock.set(three_am)
    message = world.message(scheduled_for=three_am - timedelta(hours=6))

    counts = world.tick()

    stored = world.stored(message)
    assert stored.status == "scheduled"
    assert stored.scheduled_for == datetime(2026, 11, 3, 8, 0, tzinfo=CHICAGO)
    assert (counts["sent"], counts["rescheduled"]) == (0, 1)
    assert world.counter() == 0
    assert world.emls() == []
    assert "send.rescheduled" in world.audit_actions()


def test_a_message_due_on_saturday_waits_for_monday(world: World, frozen_clock) -> None:
    saturday_noon = datetime(2026, 11, 7, 12, 0, tzinfo=CHICAGO)
    frozen_clock.set(saturday_noon)
    message = world.message(scheduled_for=saturday_noon - timedelta(hours=1))

    world.tick()

    stored = world.stored(message)
    assert stored.status == "scheduled"
    assert stored.scheduled_for == datetime(2026, 11, 9, 8, 0, tzinfo=CHICAGO)
    assert world.emls() == []


def test_a_message_due_after_closing_waits_for_the_next_morning(world: World, frozen_clock) -> None:
    evening = datetime(2026, 11, 3, 17, 30, tzinfo=CHICAGO)
    frozen_clock.set(evening)
    message = world.message(scheduled_for=evening - timedelta(hours=2))

    world.tick()

    assert world.stored(message).scheduled_for == datetime(2026, 11, 4, 8, 0, tzinfo=CHICAGO)


def test_inside_the_window_it_goes_out_at_once(world: World, frozen_clock) -> None:
    opening = datetime(2026, 11, 3, 8, 0, tzinfo=CHICAGO)
    frozen_clock.set(opening)
    message = world.message(scheduled_for=opening - timedelta(minutes=5))

    assert world.tick()["sent"] == 1
    assert world.stored(message).status == "sent"


# --- spacing counts a message another worker has claimed -------------------------------------


def test_a_message_in_flight_holds_the_next_one_for_the_spacing(world: World) -> None:
    world.message(status="sending")  # claimed by another worker, not recorded yet
    waiting = world.message()
    world.sql(
        "UPDATE outreach.mailboxes SET spacing_minutes = 5 WHERE id = :id", id=world.mailbox.id
    )

    counts = world.tick()

    assert (counts["sent"], counts["waiting"]) == (0, 1)
    assert world.stored(waiting).status == "scheduled"


def test_without_spacing_an_in_flight_message_holds_nothing(world: World) -> None:
    world.message(status="sending")
    other = world.message()

    assert world.tick()["sent"] == 1
    assert world.stored(other).status == "sent"


# --- the visible sender name is part of what the owner approved
# ---------------------------------------


def test_changing_the_visible_sender_name_after_approval_sends_the_message_back_to_review(
    world: World,
) -> None:
    message = world.message()
    world.sql(
        "UPDATE outreach.mailboxes SET display_name = :name WHERE id = :id",
        name="Someone Else",
        id=world.mailbox.id,
    )

    counts = world.tick()

    stored = world.stored(message)
    assert (stored.status, stored.reason) == ("in_review", "hash")
    assert (stored.approved_by, stored.approved_hash) == (None, None)
    assert (counts["sent"], counts["to_review"]) == (0, 1)
    assert world.emls() == []


def test_an_unchanged_sender_name_sends_normally(world: World) -> None:
    message = world.message()

    assert world.tick()["sent"] == 1
    assert world.stored(message).status == "sent"


# --- the spacing compares instants, whatever shape the stored timestamp has ----------------------


class _StubDb:
    """Answers the two queries `_last_send` makes: nothing in flight, then the last send."""

    def __init__(self, last: datetime) -> None:
        self._answers = iter([0, last])

    def scalar(self, _statement):
        return next(self._answers)


def test_spacing_compares_in_utc_even_with_naive_last_send(world: World) -> None:
    message = world.message()
    naive = datetime(2026, 11, 3, 17, 58)  # stored as a naive UTC instant
    aware = naive.replace(tzinfo=UTC)

    from_naive = _last_send(_StubDb(naive), world.mailbox, message, NOW)
    from_aware = _last_send(_StubDb(aware), world.mailbox, message, NOW)

    assert from_naive == from_aware == aware
    assert from_naive.utcoffset() == timedelta(0)


def test_spacing_converts_a_last_send_in_another_zone_to_utc(world: World) -> None:
    message = world.message()
    chicago = datetime(2026, 11, 3, 11, 58, tzinfo=CHICAGO)  # 17:58 UTC

    found = _last_send(_StubDb(chicago), world.mailbox, message, NOW)

    assert found.utcoffset() == timedelta(0)
    assert found == datetime(2026, 11, 3, 17, 58, tzinfo=UTC)


def test_the_sent_block_matches_the_approved_hash_with_the_optout_line(world: World) -> None:
    # The opt-out line is inside the hash, so the setting cannot change what goes out
    # without a new approval.
    with_assistant(world, optout=True)
    approved_with_line = answer_for(world, scene(world), optout=True)
    approved_without = answer_for(world, scene(world), optout=False)

    counts = world.tick()

    assert world.stored(approved_with_line).status == "sent"
    stale = world.stored(approved_without)
    assert (stale.status, stale.reason) == ("in_review", "hash")
    assert (stale.approved_by, stale.approved_hash) == (None, None)
    assert (counts["sent"], counts["to_review"]) == (1, 1)
    assert len(world.emls()) == 1


def test_a_footer_with_a_placeholder_address_never_renders_and_the_claim_sends_to_review(
    world: World,
) -> None:
    """A footer saved with a marker instead of the street cannot go out."""
    message = world.message()
    world.sql(
        "UPDATE outreach.footers SET postal_address = :address",
        address="<street>, Miami, FL <zip>",
    )

    counts = world.tick()

    row = world.stored(message)
    assert (row.status, row.reason) == ("in_review", "footer")
    assert (row.approved_by, row.approved_hash) == (None, None)
    assert counts["to_review"] == 1
    assert counts["sent"] == 0
    assert world.counter() == 0
    assert world.emls() == []

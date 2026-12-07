"""Mailbox health in dry run: two hard bounces in a day, or over 3 % of a 34-send week, pause it."""

import logging
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from fixtures.send_world import CHICAGO, NOW, ScriptedSender, World, go_autonomous, scripted
from sqlalchemy import select

from nod.adapters.sender import Rejected, Uncertain
from nod.db.models import AuditEvent, Mailbox
from nod.domain import autonomy
from nod.domain.health import (
    BOUNCE_RATE_LIMIT,
    HARD_BOUNCES_PER_DAY,
    MIN_SAMPLE_7D,
    WINDOW_DAYS,
    check_health,
)
from nod.domain.mailboxes import update_mailbox
from nod.domain.pause_reasons import add_pause_reason

SENT_AT = NOW - timedelta(hours=1)


def fill(world: World, *, sent: int, bounced: int, when=SENT_AT) -> None:
    for index in range(sent):
        world.message(status="bounced" if index < bounced else "sent", sent_at=when)


def check(world: World) -> dict[str, int]:
    with world.factory() as db:
        counts = check_health(db, NOW)
        db.commit()
    return counts


def level(world: World) -> str:
    with world.factory() as db:
        return autonomy.current(db, autonomy.SEND_ACTION).level


def test_the_limits_are_the_spec_ones() -> None:
    assert Decimal("0.03") == BOUNCE_RATE_LIMIT
    assert (HARD_BOUNCES_PER_DAY, MIN_SAMPLE_7D, WINDOW_DAYS) == (2, 34, 7)


def test_one_bounce_in_twenty_does_not_pause(world) -> None:
    go_autonomous(world.db)
    fill(world, sent=20, bounced=1)  # 5 %, but one bounce in twenty is noise

    counts = check(world)

    mailbox = world.mailbox_row()
    assert counts == {"checked": 1, "paused": 0}
    assert (mailbox.send_status, mailbox.pause_reason) == ("ok", None)
    assert level(world) == "autonomous"


def test_two_hard_bounces_in_a_day_pause_and_demote(world) -> None:
    go_autonomous(world.db)
    fill(world, sent=20, bounced=2)

    counts = check(world)

    mailbox = world.mailbox_row()
    assert counts == {"checked": 1, "paused": 1}
    assert (mailbox.send_status, mailbox.pause_reason) == ("paused", "bounces")
    assert level(world) == "with_approval"
    with world.factory() as db:
        details = db.scalars(
            select(AuditEvent.details).where(AuditEvent.action == "autonomy.demoted")
        ).all()
    assert [(d["action"], d["cause"]) for d in details] == [
        ("send_email", "bounces_over_3"),
        ("reply_email", "bounces_over_3"),
    ]


def spread(world: World, *, sent: int, bounce_days_ago: tuple[int, ...]) -> None:
    """`sent` sends over the last six days, a bounce on each of `bounce_days_ago` (one a day)."""
    for index in range(sent):
        days_ago = index % 6
        bounced = days_ago in bounce_days_ago and index // 6 == 0
        world.message(
            status="bounced" if bounced else "sent",
            sent_at=SENT_AT - timedelta(days=days_ago),
        )


@pytest.mark.parametrize(("sent", "paused"), [(34, True), (33, False)])
def test_three_percent_over_thirty_four_sends_in_seven_days_pauses(world, sent, paused) -> None:
    spread(world, sent=sent, bounce_days_ago=(1, 3))  # never two bounces on one day

    counts = check(world)

    assert counts == {"checked": 1, "paused": int(paused)}
    expected = ("paused", "bounces") if paused else ("ok", None)
    mailbox = world.mailbox_row()
    assert (mailbox.send_status, mailbox.pause_reason) == expected


def test_one_bounce_in_thirty_four_sends_is_under_three_percent(world) -> None:
    spread(world, sent=34, bounce_days_ago=(2,))  # 1 / 34 = 2.9 %

    assert check(world) == {"checked": 1, "paused": 0}


def test_sends_older_than_the_window_do_not_count(world) -> None:
    fill(world, sent=34, bounced=2, when=NOW - timedelta(days=WINDOW_DAYS + 1))
    fill(world, sent=5, bounced=0)

    assert check(world) == {"checked": 1, "paused": 0}


def test_a_resume_is_not_re_paused_by_the_bounces_before_it(world) -> None:
    fill(world, sent=10, bounced=2)
    assert check(world)["paused"] == 1

    with world.factory() as db:
        update_mailbox(
            db,
            world.mailbox.id,
            {"send_status": "ok"},
            actor="owner",
            now=NOW,
            unsubscribe_base_url="https://outreach.example.com",
        )
        db.commit()
    assert world.mailbox_row().resumed_at == NOW
    assert world.mailbox_row().paused_at is None  # a resume clears the pause instant
    assert check(world) == {"checked": 1, "paused": 0}  # the same two bounces, before the resume

    fill(world, sent=2, bounced=2, when=NOW + timedelta(minutes=10))  # two new ones, after it
    with world.factory() as db:
        counts = check_health(db, NOW + timedelta(hours=1))
        db.commit()
    assert counts == {"checked": 1, "paused": 1}


def test_pause_reasons_accumulate_instead_of_overwriting(world) -> None:
    world.sql("UPDATE outreach.mailboxes SET send_status = 'paused', pause_reason = 'send_errors'")
    fill(world, sent=10, bounced=2)

    first = check(world)
    second = check(world)

    assert (first["paused"], second["paused"]) == (1, 0)
    assert world.mailbox_row().pause_reason == "send_errors; bounces"


def test_a_reason_already_there_is_not_added_twice() -> None:
    mailbox = Mailbox(pause_reason="bounces")

    assert add_pause_reason(mailbox, "bounces") is False
    assert add_pause_reason(mailbox, "spam_complaint") is True
    assert mailbox.pause_reason == "bounces; spam_complaint"


def test_a_mailbox_already_paused_for_bounces_is_not_paused_again(world) -> None:
    fill(world, sent=10, bounced=2)

    first = check(world)
    second = check(world)

    assert (first["paused"], second["paused"]) == (1, 0)
    with world.factory() as db:
        actions = db.scalars(
            select(AuditEvent.action).where(AuditEvent.action == "mailbox.paused")
        ).all()
    assert len(actions) == 1


def test_only_the_mailbox_local_day_counts(world) -> None:
    # Yesterday in Chicago: six sends, three bounced. Today: ten clean sends.
    fill(world, sent=6, bounced=3, when=NOW - timedelta(days=1))
    fill(world, sent=10, bounced=0)

    counts = check(world)

    assert counts == {"checked": 1, "paused": 0}
    assert world.mailbox_row().send_status == "ok"


def test_a_mailbox_with_no_sends_today_is_checked_and_left_alone(world) -> None:
    assert check(world) == {"checked": 1, "paused": 0}
    assert world.mailbox_row().send_status == "ok"


# --- boundaries ------------------------------------------------------------------------------


def window_world(world: World, *, bounce_at: datetime) -> dict[str, int]:
    """32 clean sends today and two bounces at `bounce_at`: 34 sends only if the bounces count."""
    fill(world, sent=32, bounced=0)
    fill(world, sent=2, bounced=2, when=bounce_at)
    return check(world)


def test_a_send_on_local_day_six_back_counts(world) -> None:
    first_instant = datetime(2026, 10, 28, 0, 0, tzinfo=CHICAGO)  # today is 2026-11-03

    assert window_world(world, bounce_at=first_instant) == {"checked": 1, "paused": 1}


def test_a_send_on_local_day_seven_back_does_not(world) -> None:
    last_instant = datetime(2026, 10, 27, 23, 59, tzinfo=CHICAGO)

    assert window_world(world, bounce_at=last_instant) == {"checked": 1, "paused": 0}


@pytest.mark.parametrize(("bounced", "paused"), [(3, False), (4, True)])
def test_exactly_three_percent_does_not_pause_and_over_it_does(world, bounced, paused) -> None:
    spread(world, sent=100, bounce_days_ago=tuple(range(1, bounced + 1)))

    assert check(world) == {"checked": 1, "paused": int(paused)}


def test_bounces_seen_without_a_pause_log_at_debug_only(world, caplog) -> None:
    fill(world, sent=10, bounced=1)

    with caplog.at_level(logging.INFO, logger="nod.health"):
        check(world)

    assert "bounces seen" not in caplog.text


# --- send-time rejections and the level safety net --------------------------------------------


def rejected_tick(world: World, count: int) -> dict[str, int]:
    for _ in range(count):
        world.message()
    return world.tick(sender_factory=scripted(ScriptedSender(Rejected(550, True))))


def test_two_send_time_hard_bounces_pause_through_the_real_path(world) -> None:
    go_autonomous(world.db)

    counts = rejected_tick(world, 2)

    assert counts["rejected"] == 2
    assert world.mailbox_row().send_status == "ok"  # the send path alone does not pause
    assert check(world) == {"checked": 1, "paused": 1}
    mailbox = world.mailbox_row()
    assert (mailbox.send_status, mailbox.pause_reason) == ("paused", "bounces")
    assert level(world) == "with_approval"


def test_one_send_time_hard_bounce_does_not_pause(world) -> None:
    go_autonomous(world.db)

    rejected_tick(world, 1)

    assert check(world) == {"checked": 1, "paused": 0}
    assert (world.mailbox_row().send_status, level(world)) == ("ok", "autonomous")


def test_a_lost_demotion_is_repaired_by_the_health_check(world, monkeypatch, caplog) -> None:
    go_autonomous(world.db)
    for _ in range(3):
        world.message(approved_by="auto")

    def failing_demote(*args, **kwargs):
        raise RuntimeError("database went away")

    with monkeypatch.context() as patched, caplog.at_level(logging.ERROR):
        patched.setattr(autonomy, "demote", failing_demote)
        counts = world.tick(sender_factory=scripted(ScriptedSender(Uncertain("timeout"))))

    assert counts["uncertain"] == 3  # the tick finished; the failure did not escape
    assert "RuntimeError" in caplog.text
    assert "database went away" not in caplog.text
    mailbox = world.mailbox_row()
    assert (mailbox.send_status, mailbox.pause_reason) == ("paused", "send_errors")
    assert level(world) == "autonomous"  # the pause was stored, the demotion was lost

    check(world)
    check(world)  # idempotent

    assert level(world) == "with_approval"
    with world.factory() as db:
        causes = db.execute(
            select(AuditEvent.details["action"].astext, AuditEvent.details["cause"].astext).where(
                AuditEvent.action == "autonomy.demoted"
            )
        ).all()
    assert [tuple(row) for row in causes] == [
        ("send_email", "repair"),
        ("reply_email", "repair"),
    ]


def test_the_health_pause_stamps_its_instant_and_a_later_reason_does_not_move_it(world) -> None:
    fill(world, sent=20, bounced=2)

    check(world)

    assert world.mailbox_row().paused_at == NOW
    with world.factory() as db:
        mailbox = db.get(Mailbox, world.mailbox.id)
        assert add_pause_reason(mailbox, "spam_complaint") is True  # another reason, same pause
        db.commit()
    assert world.mailbox_row().paused_at == NOW


def test_the_send_error_pause_stamps_its_instant_and_a_resume_clears_it(world) -> None:
    go_autonomous(world.db)
    for _ in range(3):
        world.message(approved_by="auto")

    world.tick(sender_factory=scripted(ScriptedSender(Uncertain("timeout"))))

    mailbox = world.mailbox_row()
    assert (mailbox.send_status, mailbox.pause_reason) == ("paused", "send_errors")
    assert mailbox.paused_at == NOW
    with world.factory() as db:
        update_mailbox(
            db,
            world.mailbox.id,
            {"send_status": "ok"},
            actor="owner",
            now=NOW + timedelta(hours=2),
            unsubscribe_base_url="https://outreach.example.com",
        )
        db.commit()
    resumed = world.mailbox_row()
    assert (resumed.send_status, resumed.paused_at) == ("ok", None)

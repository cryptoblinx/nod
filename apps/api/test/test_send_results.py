"""What a send answer does (sent, bounced, retried, errors), the send jobs and the logs."""

import logging
from datetime import timedelta
from email.message import EmailMessage

from fixtures.send_world import (
    LOCAL_DAY,
    NOW,
    ScriptedSender,
    go_autonomous,
    scripted,
)
from sqlalchemy import select

from nod.adapters.sender import (
    Rejected,
    Uncertain,
)
from nod.db.models import (
    AuditEvent,
    Lead,
    Message,
)
from nod.domain import autonomy
from nod.domain.legal.suppression import find_suppression
from nod.domain.sending.claim import Claimed
from nod.domain.sending.send import (
    STUCK_AFTER,
    record_result,
    resolve_uncertain,
    sweep_stuck,
)
from nod.domain.sending.uncertain import confirm_sent
from nod.worker.jobs import JOB_NAMES, build_jobs
from nod.worker.scheduler import Every

# --- results ---------------------------------------------------------------------------------


def test_accepted_is_audited_without_the_text(world) -> None:
    message = world.message()
    world.tick()

    with world.factory() as db:
        event = db.scalars(select(AuditEvent).where(AuditEvent.action == "message.sent")).one()
    assert event.details == {"message_id": message.id, "step_number": 1, "dry_run": True}


def test_a_hard_bounce_suppresses_discards_the_lead_and_gives_the_count_back(world) -> None:
    message = world.message()
    contact = world.contact_of(message)

    counts = world.tick(sender_factory=scripted(ScriptedSender(Rejected(550, True))))

    assert world.stored(message).status == "bounced"
    assert counts["rejected"] == 1
    assert world.counter() == 0
    with world.factory() as db:
        assert find_suppression(db, contact.email) is not None
        lead = db.execute(
            select(Lead.status, Lead.status_reason).where(Lead.id == contact.lead_id)
        ).one()
    assert tuple(lead) == ("discarded", "hard_bounce")
    assert world.mailbox_row().consecutive_send_errors == 0  # a bounce is not a send error


def test_a_soft_rejection_goes_back_to_scheduled_later(world) -> None:
    message = world.message()

    counts = world.tick(sender_factory=scripted(ScriptedSender(Rejected(451, False))))

    row = world.stored(message)
    assert row.status == "scheduled"
    assert row.scheduled_for > NOW
    assert counts["rejected"] == 1
    assert world.counter() == 0
    assert world.mailbox_row().consecutive_send_errors == 1


def test_a_hard_bounce_is_not_a_mailbox_send_error(world) -> None:
    for _ in range(4):
        world.message()

    counts = world.tick(sender_factory=scripted(ScriptedSender(Rejected(550, True))))

    mailbox = world.mailbox_row()
    assert counts["rejected"] == 4
    assert (mailbox.consecutive_send_errors, mailbox.send_status) == (0, "ok")
    assert mailbox.pause_reason is None


def test_three_send_errors_in_a_row_pause_and_demote(world) -> None:
    go_autonomous(world.db)
    messages = [world.message(approved_by="auto") for _ in range(4)]
    sender = ScriptedSender(Uncertain("timeout"))

    counts = world.tick(sender_factory=scripted(sender))

    assert sender.sent == 3
    assert counts["uncertain"] == 3
    mailbox = world.mailbox_row()
    assert (mailbox.send_status, mailbox.pause_reason) == ("paused", "send_errors")
    assert mailbox.consecutive_send_errors == 3
    with world.factory() as db:
        assert autonomy.current(db, autonomy.SEND_ACTION).level == "with_approval"
    states = [world.stored(message).status for message in messages]
    assert states == ["uncertain", "uncertain", "uncertain", "in_review"]


def test_send_errors_add_their_reason_to_the_ones_already_there(world) -> None:
    world.sql(
        "UPDATE outreach.mailboxes SET send_status = 'paused', pause_reason = 'spam_complaint'"
    )
    for _ in range(3):
        world.message(status="sending")
        # a result for a message claimed before the pause is still recorded
    with world.factory() as db:
        ids = list(db.scalars(select(Message.id).order_by(Message.id)))
    for message_id in ids:
        claimed = Claimed(
            message_id=message_id,
            mailbox_id=world.mailbox.id,
            local_date=LOCAL_DAY,
            send_mode="dry_run",
            email=EmailMessage(),
        )
        with world.factory() as db:
            record_result(db, claimed, Uncertain("timeout"), NOW)
            db.commit()

    assert world.mailbox_row().pause_reason == "spam_complaint; send_errors"


def test_an_error_run_is_broken_by_a_success(world) -> None:
    for _ in range(2):
        world.message()
    world.tick(sender_factory=scripted(ScriptedSender(Uncertain("timeout"))))
    assert world.mailbox_row().consecutive_send_errors == 2

    world.message()
    world.tick()

    mailbox = world.mailbox_row()
    assert (mailbox.consecutive_send_errors, mailbox.send_status) == (0, "ok")


def test_a_dry_run_send_never_starts_the_ramp(world) -> None:
    """`ramp_start` is only ever set by an accepted live send."""
    world.sql("UPDATE outreach.mailboxes SET ramp_start = NULL")
    world.message()

    world.tick()

    assert world.mailbox_row().ramp_start is None


# --- the jobs and the logs -------------------------------------------------------------------


def test_the_send_jobs_are_registered(world) -> None:
    jobs = {job.name: job for job in build_jobs(world.settings, world.factory)}

    assert "send" in JOB_NAMES
    assert "resolve_uncertain" in JOB_NAMES
    assert jobs["send"].schedule == Every(30)
    assert jobs["resolve_uncertain"].schedule == Every(600)
    message = world.message()
    assert jobs["send"].run(world.factory, NOW)["sent"] == 1
    assert world.stored(message).status == "sent"
    assert jobs["resolve_uncertain"].run(world.factory, NOW) == {
        "swept": 0,
        "resolved": 0,
        "unresolved": 0,
    }


def test_sending_older_than_ten_minutes_becomes_uncertain_in_the_uncertain_job(world) -> None:
    stale = world.message(status="sending", updated_at=NOW - STUCK_AFTER - timedelta(minutes=1))
    fresh = world.message(status="sending", updated_at=NOW - timedelta(minutes=2))
    jobs = {job.name: job for job in build_jobs(world.settings, world.factory)}

    counts = jobs["resolve_uncertain"].run(world.factory, NOW)

    assert STUCK_AFTER == timedelta(minutes=10)
    assert counts["swept"] == 1
    assert world.stored(stale).status == "uncertain"
    assert world.stored(fresh).status == "sending"
    assert world.emls() == []  # a swept message is never sent again


def test_a_sweep_does_not_refund_the_counter(world) -> None:
    world.set_counter(1)
    world.message(status="sending", updated_at=NOW - timedelta(hours=1))

    with world.factory() as db:
        assert sweep_stuck(db, NOW) == 1
        db.commit()

    assert world.counter() == 1  # the mail may have gone out


def test_the_sweep_boundary_is_exactly_ten_minutes(world) -> None:
    exact = world.message(status="sending", updated_at=NOW - STUCK_AFTER)
    over = world.message(status="sending", updated_at=NOW - STUCK_AFTER - timedelta(seconds=1))

    with world.factory() as db:
        assert sweep_stuck(db, NOW) == 1
        db.commit()

    assert world.stored(exact).status == "sending"
    assert world.stored(over).status == "uncertain"


def test_a_resolved_uncertain_resets_the_error_count(world) -> None:
    message = world.message()
    world.tick()  # the dry-run outbox now holds the mail
    world.sql(
        "UPDATE outreach.messages SET status = 'uncertain', sent_at = NULL WHERE id = :id",
        id=message.id,
    )
    world.sql("UPDATE outreach.mailboxes SET consecutive_send_errors = 2")

    counts = resolve_uncertain(world.factory, settings=world.settings)

    assert counts == {"resolved": 1, "unresolved": 0}
    assert world.mailbox_row().consecutive_send_errors == 0


def test_sending_never_logs_addresses_or_text(world, caplog) -> None:
    message = world.message()
    world.message(approved_by="auto")
    with caplog.at_level(logging.DEBUG):
        world.tick()

    for secret in ("owner1@", "brandco1", message.subject, "Staff Accountant", "month-end"):
        assert secret not in caplog.text


# --- one way to settle a message as sent ------------------------------------------------


class FoundSender(ScriptedSender):
    """A live sender that finds every probed mail in Sent."""

    def find_sent(self, probe):
        return True


def _live_uncertain(world) -> Message:
    message = world.message(status="uncertain")
    world.sql(
        "UPDATE outreach.mailboxes SET send_mode = 'live', ramp_start = NULL,"
        " consecutive_send_errors = 2"
    )
    world.open_gate()
    return message


def test_confirm_sent_ends_the_error_run_and_starts_the_ramp_of_a_live_cold_mail(world) -> None:
    message = _live_uncertain(world)

    with world.factory() as db:
        confirm_sent(db, message.id, actor="owner", now=NOW)
        db.commit()

    mailbox = world.mailbox_row()
    assert world.stored(message).status == "sent"
    assert (mailbox.consecutive_send_errors, mailbox.ramp_start) == (0, LOCAL_DAY)


def test_a_resolved_live_uncertain_starts_the_ramp(world) -> None:
    message = _live_uncertain(world)
    found = FoundSender(None)

    counts = resolve_uncertain(
        world.factory, settings=world.settings, sender_factory=lambda *_a, **_k: found
    )

    assert counts == {"resolved": 1, "unresolved": 0}
    assert world.stored(message).status == "sent"
    assert world.mailbox_row().ramp_start == LOCAL_DAY
    assert world.mailbox_row().consecutive_send_errors == 0

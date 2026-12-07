"""Sending due mail through the dry-run sender behind every guard."""

import logging
import threading
from datetime import datetime, timedelta
from email import message_from_bytes, policy

import pytest
from fixtures.pipeline import (
    BASE_URL,
)
from fixtures.send_world import (
    CHICAGO,
    NOW,
    ScriptedSender,
    go_autonomous,
    run_in_threads,
    scripted,
)
from sqlalchemy import text

from nod.adapters.sender import (
    LiveSenderUnavailable,
    LiveSendingLocked,
    UnsubscribeBaseUnsafe,
)
from nod.cli import main, run_commands
from nod.domain import control
from nod.domain.contacts import stop_sequence
from nod.domain.legal.footer import footer_for_contact
from nod.domain.legal.suppression import suppress
from nod.domain.messages.hashing import content_hash
from nod.domain.sending import claim as claim_module
from nod.domain.sending.mode import set_send_mode
from nod.domain.sending.send import (
    MAX_SENDS_PER_TICK,
    recover_stuck,
    resolve_uncertain,
)

# --- The owner -------------------------------------------------------------------


pytestmark = pytest.mark.usefixtures("us_only_policy")


def test_nothing_leaves_without_owner_in_with_approval(world) -> None:
    message = world.message(approved_by="auto")

    counts = world.tick()

    row = world.stored(message)
    assert (row.status, row.reason) == ("in_review", "autonomy")
    assert (row.approved_by, row.approved_at, row.approved_hash) == (None, None, None)
    assert (row.scheduled_for, row.message_id_smtp) == (None, None)
    assert counts["to_review"] == 1
    assert counts["sent"] == 0
    assert world.emls() == []
    assert world.counter() == 0


def test_autonomous_sends_what_the_system_approved(world) -> None:
    go_autonomous(world.db)
    message = world.message(approved_by="auto")

    counts = world.tick()

    assert world.stored(message).status == "sent"
    assert counts["sent"] == 1
    assert len(world.emls()) == 1


# --- Once, and never again after a restart ----------------------------------


def test_a_double_claim_sends_once(world) -> None:
    message = world.message()

    results = run_in_threads(2, world.tick)

    assert sum(counts["sent"] for counts in results) == 1
    assert len(world.emls()) == 1
    assert world.stored(message).status == "sent"
    assert world.counter() == 1


def test_a_row_locked_by_another_worker_is_skipped_not_waited_on(world, engine) -> None:
    held = world.message()
    free = world.message()
    finished = threading.Event()
    counts: dict[str, int] = {}

    def worker() -> None:
        counts.update(world.tick())
        finished.set()

    thread = threading.Thread(target=worker)
    with engine.connect() as other:
        other.execute(
            text("SELECT id FROM outreach.messages WHERE id = :id FOR UPDATE"), {"id": held.id}
        )
        thread.start()
        done_in_time = finished.wait(timeout=15)
        other.rollback()
    thread.join(timeout=30)

    assert done_in_time, "the tick waited on a row another worker holds"
    assert world.stored(free).status == "sent"
    assert world.stored(held).status == "scheduled"
    assert counts["sent"] == 1


def test_a_restart_never_resends(world) -> None:
    message = world.message(status="sending")

    with world.factory() as db:
        assert recover_stuck(db, NOW) == 1
        db.commit()
    counts = world.tick()

    assert world.stored(message).status == "uncertain"
    assert counts["sent"] == 0
    assert world.emls() == []


def test_the_worker_command_recovers_stuck_messages_before_its_loop(
    world, cli_env, clean_root_logger, monkeypatch
) -> None:
    message = world.message(status="sending")
    seen: dict[str, str] = {}

    def loop(*_args, **_kwargs) -> int:
        seen["status"] = world.stored(message).status
        return 0

    monkeypatch.setattr(run_commands, "run", loop)

    assert main(["worker"]) == 0
    assert seen == {"status": "uncertain"}


# --- The daily cap ------------------------------------------------------------------


@pytest.mark.parametrize(("count", "sent"), [(29, True), (30, False)])
def test_cap_boundaries_29_30_31(world, count, sent) -> None:
    world.set_counter(count)
    message = world.message()

    counts = world.tick()

    row = world.stored(message)
    assert world.counter() == 30
    if sent:
        assert row.status == "sent"
        assert len(world.emls()) == 1
    else:
        assert row.status == "scheduled"
        assert row.scheduled_for.astimezone(CHICAGO) == datetime(2026, 11, 4, 8, 0, tzinfo=CHICAGO)
        assert counts["rescheduled"] == 1
        assert world.emls() == []


def test_the_31st_is_never_sent(world) -> None:
    world.set_counter(29)
    first, second = world.message(), world.message()

    counts = world.tick()

    assert (world.stored(first).status, world.stored(second).status) == ("sent", "scheduled")
    assert counts["sent"] == 1
    assert counts["rescheduled"] == 1
    assert world.counter() == 30
    assert len(world.emls()) == 1


def test_two_workers_race_for_the_last_slot(world, monkeypatch) -> None:
    world.set_counter(29)
    messages = [world.message(), world.message()]
    # Hold each worker just after it read the counter: without the mailbox lock both read 29.
    real = claim_module.counter_value
    barrier = threading.Barrier(2, timeout=1.5)

    def slow(db, mailbox_id, local_date):
        value = real(db, mailbox_id, local_date)
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass
        return value

    monkeypatch.setattr(claim_module, "counter_value", slow)

    run_in_threads(2, world.tick)

    states = sorted(world.stored(message).status for message in messages)
    assert states == ["scheduled", "sent"]
    assert world.counter() == 30
    assert len(world.emls()) == 1


# --- Suppression and region once more at send --------------------------------


@pytest.mark.parametrize("level", ["with_approval", "autonomous"])
@pytest.mark.parametrize("kind", ["email", "domain"])
def test_suppression_is_checked_again_at_send(world, level, kind) -> None:
    if level == "autonomous":
        go_autonomous(world.db)
    message = world.message(approved_by="owner" if level == "with_approval" else "auto")
    email = world.contact_of(message).email
    value = email if kind == "email" else email.rpartition("@")[2]
    suppress(world.db, kind=kind, value=value, reason="unsubscribed", source="test", actor="owner")
    world.db.commit()

    counts = world.tick()

    row = world.stored(message)
    assert (row.status, row.reason) == ("discarded", "suppressed")
    assert counts["discarded"] == 1
    assert world.emls() == []


def test_an_eu_recipient_is_refused_again_at_send(world) -> None:
    message = world.message()
    world.sql(
        "UPDATE outreach.contacts SET email = 'ana@firm.de' WHERE id = :id", id=message.contact_id
    )

    world.tick()

    row = world.stored(message)
    assert (row.status, row.reason) == ("discarded", "eu_domain")
    assert world.emls() == []


# --- The footer, and the hash ------------------------------------------------------


@pytest.mark.parametrize("broken", ["no_address_placeholder", "no_link"])
def test_no_footer_address_or_link_means_no_send(world, broken) -> None:
    message = world.message()
    if broken == "no_address_placeholder":
        world.sql("UPDATE outreach.footers SET body = replace(body, '{postal_address}', 'x')")
    else:
        world.settings = world.settings.model_copy(update={"unsubscribe_base_url": ""})

    counts = world.tick()

    row = world.stored(message)
    assert (row.status, row.reason) == ("in_review", "footer")
    assert row.approved_by is None
    assert counts["to_review"] == 1
    assert world.emls() == []


def test_a_body_changed_behind_the_app_is_not_sent(world) -> None:
    message = world.message()
    world.sql(
        "UPDATE outreach.messages SET body = body || ' P.S. Extra.' WHERE id = :id",
        id=message.id,
    )

    world.tick()

    row = world.stored(message)
    assert (row.status, row.reason) == ("in_review", "hash")
    assert (row.approved_by, row.approved_hash, row.scheduled_for) == (None, None, None)
    # The owner reviews the text as it really is now, so approving it later can match.
    footer_text = footer_for_contact(
        world.footer, token=world.contact_of(message).unsubscribe_token, base_url=BASE_URL
    )
    assert row.content_hash == content_hash(
        row.subject, row.body, footer_text, world.mailbox.display_name
    )
    assert world.emls() == []


# --- Uncertain ----------------------------------------------------------------------


def test_uncertain_is_resolved_from_the_dry_run_outbox(world) -> None:
    sent, lost = world.message(), world.message()
    world.tick()
    assert len(world.emls()) == 2
    world.sql(
        "UPDATE outreach.messages SET status = 'uncertain', sent_at = NULL WHERE id = :id",
        id=sent.id,
    )
    # The other one never reached the outbox.
    world.sql(
        "UPDATE outreach.messages SET status = 'uncertain', sent_at = NULL, "
        "message_id_smtp = '<lost@send.example.com>' WHERE id = :id",
        id=lost.id,
    )

    counts = resolve_uncertain(world.factory, settings=world.settings)

    assert counts == {"resolved": 1, "unresolved": 1}
    assert world.stored(sent).status == "sent"
    assert world.stored(sent).sent_at == NOW
    assert world.stored(lost).status == "uncertain"


def test_a_sender_that_raises_leaves_the_message_uncertain(world, caplog) -> None:
    message = world.message()
    sender = ScriptedSender(RuntimeError("connection reset by ana@brandco1.example.com"))

    with caplog.at_level(logging.DEBUG):
        counts = world.tick(sender_factory=scripted(sender))

    assert world.stored(message).status == "uncertain"
    assert counts["uncertain"] == 1
    assert world.counter() == 1  # the count stays: the mail may have gone out
    assert "ana@" not in caplog.text
    assert "connection reset" not in caplog.text


# --- Live ---------------------------------------------------------------------------


def test_a_live_mailbox_never_sends_while_the_gate_is_open(world) -> None:
    message = world.message()
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")

    counts = world.tick()

    assert world.stored(message).status == "scheduled"
    assert counts["waiting"] == 1
    assert counts["sent"] == 0
    assert world.emls() == []
    assert world.counter() == 0


def test_a_live_mailbox_with_the_gate_complete_still_cannot_send(world) -> None:
    message = world.message()
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")
    world.open_gate()

    counts = world.tick()

    assert world.stored(message).status == "scheduled"  # the claim was given back
    assert world.counter() == 0
    assert counts["sent"] == 0
    assert world.emls() == []


def test_set_send_mode_live_is_refused(world) -> None:
    with pytest.raises(LiveSendingLocked):
        set_send_mode(
            world.db, world.mailbox.id, "live", actor="owner", unsubscribe_base_url=BASE_URL
        )
    assert world.mailbox_row().send_mode == "dry_run"

    world.open_gate()
    with pytest.raises(LiveSenderUnavailable):
        set_send_mode(
            world.db, world.mailbox.id, "live", actor="owner", unsubscribe_base_url=BASE_URL
        )
    assert world.mailbox_row().send_mode == "dry_run"


@pytest.mark.parametrize(
    "base",
    [
        "http://127.0.0.1:8400",
        "http://localhost:8400",
        "https://localhost",
        "https://[::1]:8400",
        "http://outreach.example.com",
        "outreach.example.com",
        "",
    ],
)
def test_live_mode_is_refused_while_the_unsubscribe_base_is_loopback_or_not_https(
    world, base
) -> None:
    for gate_open in (False, True):  # the unsubscribe check comes before the gate check
        if gate_open:
            world.open_gate()
        with pytest.raises(UnsubscribeBaseUnsafe, match="loopback or not https") as caught:
            set_send_mode(
                world.db, world.mailbox.id, "live", actor="owner", unsubscribe_base_url=base
            )
        assert isinstance(caught.value, LiveSendingLocked)
        assert world.mailbox_row().send_mode == "dry_run"
    assert "mailbox.send_mode" not in world.audit_actions()


def test_set_send_mode_switches_between_disabled_and_dry_run(world) -> None:
    set_send_mode(
        world.db, world.mailbox.id, "disabled", actor="owner", unsubscribe_base_url=BASE_URL
    )
    set_send_mode(
        world.db, world.mailbox.id, "dry_run", actor="owner", unsubscribe_base_url=BASE_URL
    )
    world.db.commit()

    assert world.mailbox_row().send_mode == "dry_run"
    assert world.audit_actions().count("mailbox.send_mode") == 2
    with pytest.raises(ValueError):
        set_send_mode(
            world.db, world.mailbox.id, "smtp", actor="owner", unsubscribe_base_url=BASE_URL
        )


# --- the lead, contacts and the file ----------------------------------------------------------


def test_the_first_send_marks_the_lead_contacted(world) -> None:
    message = world.message()
    lead_id = world.contact_of(message).lead_id
    world.sql("UPDATE outreach.mailboxes SET consecutive_send_errors = 2")

    def lead_row() -> dict:
        world.db.rollback()
        return dict(
            world.db.execute(text("SELECT * FROM outreach.leads WHERE id = :id"), {"id": lead_id})
            .mappings()
            .one()
        )

    before = lead_row()
    world.tick()
    after = lead_row()

    assert (before["status"], after["status"]) == ("qualified", "contacted")
    assert {key for key in before if before[key] != after[key]} == {"status", "updated_at"}
    assert world.mailbox_row().consecutive_send_errors == 0
    row = world.stored(message)
    assert (row.status, row.sent_at) == ("sent", NOW)


def test_dry_run_contacts_only_go_to_dry_run_mailboxes(world) -> None:
    ours = world.message()
    world.sql(
        "UPDATE outreach.contacts SET source = 'dry_run', verification = 'deliverable' "
        "WHERE id = :id",
        id=ours.contact_id,
    )

    world.tick()
    assert world.stored(ours).status == "sent"  # a dry-run mailbox takes dry-run contacts

    other = world.message()
    world.sql(
        "UPDATE outreach.contacts SET source = 'dry_run', verification = 'deliverable' "
        "WHERE id = :id",
        id=other.contact_id,
    )
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")
    world.open_gate()

    world.tick()
    row = world.stored(other)
    assert (row.status, row.reason) == ("discarded", "dry_run_contact")


def test_a_stopped_sequence_discards_its_programmed_follow_ups(world) -> None:
    message = world.message(step_number=2)
    stop_sequence(world.db, world.contact_of(message), "replied", NOW)
    world.db.commit()

    counts = world.tick()

    row = world.stored(message)
    assert (row.status, row.reason) == ("discarded", "sequence_stopped")
    assert counts["discarded"] == 1
    assert world.emls() == []


def test_a_discarded_lead_is_not_written_to(world) -> None:
    message = world.message()
    world.sql(
        "UPDATE outreach.leads SET status = 'discarded' WHERE id = :id",
        id=world.contact_of(message).lead_id,
    )

    world.tick()

    row = world.stored(message)
    assert (row.status, row.reason) == ("discarded", "lead_discarded")


def test_the_eml_holds_the_footer_and_list_unsubscribe(world) -> None:
    message = world.message()
    contact = world.contact_of(message)

    world.tick()

    [path] = world.emls()
    parsed = message_from_bytes(path.read_bytes(), policy=policy.default)
    footer_text = footer_for_contact(
        world.footer, token=contact.unsubscribe_token, base_url=BASE_URL
    )
    assert footer_text in parsed.get_content().replace("\r\n", "\n")
    assert parsed["List-Unsubscribe"] == f"<{BASE_URL}/u/{contact.unsubscribe_token}>"
    assert parsed["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert parsed["Message-ID"] == message.message_id_smtp
    assert parsed["To"] == contact.email


# --- pace: spacing, pause, campaign, mailbox -------------------------------------------------


def test_spacing_holds_the_next_send(world, frozen_clock) -> None:
    world.sql("UPDATE outreach.mailboxes SET spacing_minutes = 10")
    first, second = world.message(), world.message()

    counts = world.tick()
    assert (counts["sent"], counts["waiting"]) == (1, 1)
    assert world.stored(second).status == "scheduled"

    frozen_clock.advance(timedelta(minutes=9))
    assert world.tick()["sent"] == 0

    frozen_clock.advance(timedelta(minutes=1))
    assert world.tick()["sent"] == 1
    assert world.stored(first).status == "sent"
    assert world.stored(second).status == "sent"


def test_global_pause_holds_everything(world) -> None:
    message = world.message()
    control.set_global_pause(world.db, paused=True, reason="check", actor="owner")
    world.db.commit()

    counts = world.tick()

    assert world.stored(message).status == "scheduled"
    assert counts["sent"] == 0
    assert world.emls() == []

    control.set_global_pause(world.db, paused=False, reason=None, actor="owner")
    world.db.commit()
    assert world.tick()["sent"] == 1


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE outreach.campaigns SET status = 'paused'",
        "UPDATE outreach.mailboxes SET send_status = 'paused'",
        "UPDATE outreach.mailboxes SET send_mode = 'disabled'",
    ],
)
def test_a_paused_campaign_or_mailbox_holds_its_mail(world, statement) -> None:
    message = world.message()
    world.sql(statement)

    counts = world.tick()

    assert world.stored(message).status == "scheduled"
    assert counts["waiting"] == 1
    assert world.emls() == []


def test_only_due_messages_are_taken(world) -> None:
    later = world.message(scheduled_for=NOW + timedelta(minutes=1))

    counts = world.tick()

    assert world.stored(later).status == "scheduled"
    assert set(counts.values()) == {0}


def test_a_tick_sends_at_most_fifty(world, monkeypatch) -> None:
    # One mailbox may send 30 a day at most; lift the cap here so only the tick limit is tested.
    monkeypatch.setattr(claim_module, "day_cap", lambda _mailbox, _day: 1000)
    for _ in range(MAX_SENDS_PER_TICK + 2):
        world.message()

    assert world.tick()["sent"] == MAX_SENDS_PER_TICK

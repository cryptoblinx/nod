"""Sending an answer to a reply: its own subset of guards, its own cap, its own trailer."""

import email
from datetime import UTC, datetime, timedelta
from email import policy

import pytest
from fixtures.compose_world import RecordingDrafter
from fixtures.reply_world import (
    ANSWER_BODY,
    answer_for,
    answers,
    reply_row,
    run_replies,
    scene,
    second_campaign,
    signing_for,
    with_assistant,
)
from fixtures.send_world import CHICAGO, NOW, ScriptedSender, World, scripted
from sqlalchemy import select

from nod.adapters.sender import Accepted, Rejected
from nod.db.models import AuditEvent, Mailbox, SendCounter
from nod.domain.drafting.drafter import Draft
from nod.domain.leads import lead_state
from nod.domain.legal.suppression import suppress
from nod.domain.messages.assistant import (
    OPTOUT_LINE,
    ReplySigning,
    parse_assistant_names,
)
from nod.domain.messages.hashing import content_hash
from nod.domain.messages.reply_rules import MAX_REPLIES_PER_DAY
from nod.domain.messages.signature import render_signature, signature_parts
from nod.domain.scheduling import schedule
from nod.domain.sending.send import resolve_uncertain

ANSWER = Draft(subject="", body=ANSWER_BODY)
LINE = (
    "Nora, AI agent on Alex's team. Alex reads every thread; reply 'Alex' to reach them directly."
)


@pytest.fixture
def agent_world(world: World) -> World:
    return with_assistant(world)


def tick(world: World, **kwargs) -> dict[str, int]:
    return world.tick(**kwargs)


def sent_email(world: World):
    [path] = world.emls()
    return email.message_from_bytes(path.read_bytes(), policy=policy.default)


def local(hour: int, *, day: int = 3, month: int = 11) -> datetime:
    return datetime(2026, month, day, hour, 0, tzinfo=CHICAGO).astimezone(UTC)


def test_an_answer_approved_by_owner_goes_out_in_the_thread_with_its_signature_block(
    agent_world: World,
) -> None:
    on = scene(agent_world)
    answer = answer_for(agent_world, on)

    counts = tick(agent_world)

    assert counts["sent"] == 1
    assert agent_world.stored(answer).status == "sent"
    sent = sent_email(agent_world)
    assert sent["In-Reply-To"] == on.reply.message_id_smtp
    assert sent["References"].split() == [on.cold.message_id_smtp, on.reply.message_id_smtp]
    assert sent["Subject"] == answer.subject
    assert sent["Message-ID"] == answer.message_id_smtp
    assert sent["List-Unsubscribe"] is None
    assert sent["List-Unsubscribe-Post"] is None
    body = sent.get_content()
    assert body.startswith(ANSWER_BODY)
    assert body.rstrip().endswith(
        f"{LINE}\nAna\nExample Sender LLC\n100 Main Street, Austin, TX 78701"
    )
    assert "/u/" not in body  # no unsubscribe link


def test_sending_an_answer_attends_the_reply_by_the_agent_and_leaves_the_cold_world_alone(
    agent_world: World,
) -> None:
    older = scene(agent_world, text="Earlier note", received_before=timedelta(hours=5))
    away = scene(
        agent_world,
        contact=older.contact,
        text="Out of office",
        classification="out_of_office",
        received_before=timedelta(hours=3),
    )
    on = scene(
        agent_world, contact=older.contact, text="Tell me more", received_before=timedelta(hours=1)
    )
    answer_for(agent_world, on)
    agent_world.set_counter(7)
    ramp_before = agent_world.mailbox_row().ramp_start

    tick(agent_world)

    # The reply it names and the older interested one are covered by this one answer.
    for covered in (on, older):
        row = reply_row(agent_world, covered)
        assert (row.handled_at, row.handled_by) == (NOW, "agent")
    away_row = reply_row(agent_world, away)
    assert (away_row.handled_at, away_row.handled_by) == (None, None)  # other classes stay
    assert agent_world.counter() == 7  # the cold counter did not move
    assert agent_world.mailbox_row().ramp_start == ramp_before
    with agent_world.factory() as db:
        assert lead_state(db, on.contact.lead_id) == "replied"
        events = list(db.scalars(select(AuditEvent).where(AuditEvent.action == "reply.attended")))
    assert sorted((event.entity_id, event.details["by"]) for event in events) == sorted(
        [(str(older.reply.id), "agent"), (str(on.reply.id), "agent")]
    )


def test_agent_replies_skip_the_cold_footer_cap_and_spacing_but_not_suppression(
    agent_world: World,
) -> None:
    agent_world.sql("UPDATE outreach.mailboxes SET spacing_minutes = 120")
    agent_world.db.refresh(agent_world.mailbox)
    agent_world.set_counter(30)  # the cold daily cap is spent
    cold = agent_world.message()  # a due cold message, held back by that cap
    on = scene(agent_world)
    answer = answer_for(agent_world, on)
    # A cold mail went out a minute ago: the spacing would hold a second cold mail.
    agent_world.sql(
        "UPDATE outreach.messages SET sent_at = :ts WHERE id = :id",
        ts=NOW - timedelta(minutes=1),
        id=on.cold.id,
    )
    # With no public address the cold footer cannot be rendered; an answer has none to render.
    agent_world.settings = agent_world.settings.model_copy(update={"unsubscribe_base_url": ""})

    counts = tick(agent_world)

    assert agent_world.stored(answer).status == "sent"
    assert counts["sent"] == 1
    assert counts["to_review"] == 1  # the cold message needs its footer
    assert agent_world.stored(cold).reason == "footer"
    assert agent_world.counter() == 30


def test_an_answer_does_not_wait_for_cold_spacing_or_cold_cap(agent_world: World) -> None:
    agent_world.sql("UPDATE outreach.mailboxes SET spacing_minutes = 120")
    agent_world.db.refresh(agent_world.mailbox)
    agent_world.set_counter(30)
    on = scene(agent_world)
    answer = answer_for(agent_world, on)
    agent_world.sql(
        "UPDATE outreach.messages SET sent_at = :ts WHERE id = :id",
        ts=NOW - timedelta(minutes=1),
        id=on.cold.id,
    )

    tick(agent_world)

    assert agent_world.stored(answer).status == "sent"


def test_an_answer_to_a_suppressed_address_is_discarded(agent_world: World) -> None:
    on = scene(agent_world)
    answer = answer_for(agent_world, on)
    suppress(
        agent_world.db,
        kind="email",
        value=on.contact.email,
        reason="unsubscribed",
        source="test",
        actor="owner",
    )
    agent_world.db.commit()

    counts = tick(agent_world)

    stored = agent_world.stored(answer)
    assert (stored.status, stored.reason) == ("discarded", "suppressed")
    assert counts["discarded"] == 1
    assert agent_world.emls() == []


def test_an_answer_in_a_thread_the_agent_left_is_discarded(agent_world: World) -> None:
    on = scene(agent_world)
    answer = answer_for(agent_world, on)
    agent_world.sql("UPDATE outreach.contacts SET agent_stopped_at = now()")

    tick(agent_world)

    stored = agent_world.stored(answer)
    assert (stored.status, stored.reason) == ("discarded", "sequence_stopped")


def test_an_answer_goes_to_a_lead_that_replied_but_not_to_one_in_a_meeting(
    agent_world: World,
) -> None:
    sendable = answer_for(agent_world, scene(agent_world))
    meeting = answer_for(agent_world, scene(agent_world, lead_status="meeting"))

    tick(agent_world)

    assert agent_world.stored(sendable).status == "sent"
    stored = agent_world.stored(meeting)
    assert (stored.status, stored.reason) == ("discarded", "lead_not_mailable")


def test_an_answer_whose_text_changed_after_approval_goes_back_to_review(
    agent_world: World,
) -> None:
    answer = answer_for(agent_world, scene(agent_world))
    agent_world.sql(
        "UPDATE outreach.messages SET body = body || ' Extra.' WHERE id = :id", id=answer.id
    )

    tick(agent_world)

    stored = agent_world.stored(answer)
    assert (stored.status, stored.reason) == ("in_review", "hash")


def test_the_assistants_name_is_inside_the_hash_the_sender_checks(agent_world: World) -> None:
    answer = answer_for(agent_world, scene(agent_world), name="Other")

    tick(agent_world)

    assert agent_world.stored(answer).reason == "hash"


def test_without_the_presentation_line_an_answer_goes_back_to_review(
    agent_world: World,
) -> None:
    answer = answer_for(agent_world, scene(agent_world))
    agent_world.settings = agent_world.settings.model_copy(update={"assistant_name": None})

    counts = tick(agent_world)

    stored = agent_world.stored(answer)
    assert (stored.status, stored.reason) == ("in_review", "presentation")
    assert counts["sent"] == 0
    assert agent_world.emls() == []


# --- the night rule and the reply cap ------------------------------------------------------


def test_a_reply_at_night_waits_for_eight_local(agent_world: World, frozen_clock) -> None:
    frozen_clock.set(local(21, day=2))  # Monday 21:00 in Chicago
    answer = answer_for(agent_world, scene(agent_world), due=local(20, day=2))

    counts = tick(agent_world)

    stored = agent_world.stored(answer)
    assert counts["rescheduled"] == 1
    assert stored.status == "scheduled"
    assert stored.scheduled_for == local(8)  # Tuesday 08:00 local
    assert agent_world.emls() == []


def test_a_reply_on_a_friday_night_waits_for_monday_morning(
    agent_world: World, frozen_clock
) -> None:
    frozen_clock.set(local(19, day=6))  # Friday 19:00 in Chicago
    answer = answer_for(agent_world, scene(agent_world), due=local(18, day=6))

    tick(agent_world)

    assert agent_world.stored(answer).scheduled_for == local(8, day=9)  # Monday


def test_a_reply_before_eight_waits_for_eight_the_same_day(
    agent_world: World, frozen_clock
) -> None:
    frozen_clock.set(local(6))
    answer = answer_for(agent_world, scene(agent_world), due=local(5))

    tick(agent_world)

    assert agent_world.stored(answer).scheduled_for == local(8)


def test_a_reply_goes_out_at_any_hour_of_the_window(agent_world: World, frozen_clock) -> None:
    frozen_clock.set(local(16) + timedelta(minutes=30))  # 16:30, inside 08:00-17:00
    answer = answer_for(agent_world, scene(agent_world), due=local(15))

    tick(agent_world)

    assert agent_world.stored(answer).status == "sent"


def test_the_reply_cap_is_ten_a_day_and_the_eleventh_waits_for_tomorrow(
    agent_world: World,
) -> None:
    assert MAX_REPLIES_PER_DAY == 10
    for _ in range(MAX_REPLIES_PER_DAY):
        answer_for(agent_world, scene(agent_world), status="sent", approved_by="owner")
    agent_world.sql(
        "UPDATE outreach.messages SET sent_at = :ts WHERE kind = 'reply'",
        ts=NOW - timedelta(hours=2),
    )
    eleventh = answer_for(agent_world, scene(agent_world))

    counts = tick(agent_world)

    stored = agent_world.stored(eleventh)
    assert counts["rescheduled"] == 1
    assert stored.status == "scheduled"
    assert stored.scheduled_for == local(8, day=4)  # tomorrow at 08:00 local
    assert agent_world.counter() == 0


def test_yesterdays_replies_do_not_count_today(agent_world: World) -> None:
    for _ in range(MAX_REPLIES_PER_DAY):
        answer_for(agent_world, scene(agent_world), status="sent", approved_by="owner")
    agent_world.sql(
        "UPDATE outreach.messages SET sent_at = :ts WHERE kind = 'reply'",
        ts=NOW - timedelta(days=1),
    )
    today = answer_for(agent_world, scene(agent_world))

    tick(agent_world)

    assert agent_world.stored(today).status == "sent"


def test_replies_do_not_spend_the_cold_slots_and_cold_mail_does_not_spend_the_reply_cap(
    agent_world: World,
) -> None:
    agent_world.sql("UPDATE outreach.mailboxes SET daily_limit = 1")
    agent_world.db.refresh(agent_world.mailbox)
    answer_for(agent_world, scene(agent_world))
    cold = agent_world.message()

    counts = tick(agent_world)

    assert counts["sent"] == 2  # one cold slot, one answer: neither took the other's
    assert agent_world.stored(cold).status == "sent"
    assert agent_world.counter() == 1


def test_a_scheduled_answer_does_not_hold_a_cold_slot(agent_world: World) -> None:
    agent_world.sql("UPDATE outreach.mailboxes SET daily_limit = 1, spacing_minutes = 60")
    agent_world.db.refresh(agent_world.mailbox)
    answer_for(agent_world, scene(agent_world), status="sent", approved_by="owner")
    agent_world.sql(
        "UPDATE outreach.messages SET sent_at = :ts WHERE kind = 'reply'",
        ts=NOW - timedelta(minutes=5),
    )
    cold = agent_world.message(status="approved")

    instant = schedule(agent_world.db, cold, NOW)

    assert instant == NOW  # no cold mail is ahead of it, and the answer left no cold trace


# --- results -------------------------------------------------------------------------------


def test_a_soft_rejection_of_an_answer_does_not_refund_the_cold_counter(
    agent_world: World,
) -> None:
    answer = answer_for(agent_world, scene(agent_world))
    agent_world.set_counter(5)

    counts = tick(agent_world, sender_factory=scripted(ScriptedSender(Rejected(451, False))))

    assert counts["rejected"] == 1
    assert agent_world.counter() == 5
    stored = agent_world.stored(answer)
    assert (stored.status, stored.scheduled_for > NOW) == ("scheduled", True)


def test_a_hard_bounce_of_an_answer_suppresses_the_address(agent_world: World) -> None:
    on = scene(agent_world)
    answer = answer_for(agent_world, on)

    tick(agent_world, sender_factory=scripted(ScriptedSender(Rejected(550, True))))

    assert agent_world.stored(answer).status == "bounced"
    assert reply_row(agent_world, on).handled_at is None  # nobody read it: still unattended


def test_a_second_answer_in_the_thread_is_a_second_turn_and_counts_apart(
    agent_world: World,
) -> None:
    on = scene(agent_world)
    first = answer_for(agent_world, on, step_number=1, status="sent", approved_by="owner")
    second = answer_for(agent_world, on, step_number=2)
    sender = ScriptedSender(Accepted("provider-1"))

    tick(agent_world, sender_factory=scripted(sender))

    assert sender.sent == 1
    assert agent_world.stored(first).status == "sent"
    assert agent_world.stored(second).status == "sent"
    with agent_world.factory() as db:
        assert db.scalar(select(SendCounter.sent)) is None


def test_an_answer_confirmed_after_an_uncertain_send_attends_the_reply(
    agent_world: World,
) -> None:
    on = scene(agent_world)
    answer = answer_for(agent_world, on)
    agent_world.tick()
    assert len(agent_world.emls()) == 1
    agent_world.sql(
        "UPDATE outreach.messages SET status = 'uncertain', sent_at = NULL WHERE id = :id",
        id=answer.id,
    )
    agent_world.sql("UPDATE outreach.replies SET handled_at = NULL, handled_by = NULL")

    counts = resolve_uncertain(agent_world.factory, settings=agent_world.settings)

    assert counts == {"resolved": 1, "unresolved": 0}
    assert agent_world.stored(answer).status == "sent"
    row = reply_row(agent_world, on)
    assert (row.handled_at, row.handled_by) == (NOW, "agent")


# --- The name per mailbox, the opt-out line inside the hash ----------------------------


def test_each_answer_is_signed_with_its_mailbox_name_and_a_nameless_mailbox_is_skipped(
    agent_world: World,
) -> None:
    other = second_campaign(agent_world)
    third = second_campaign(agent_world, name="third-test")
    first_mailbox = agent_world.mailbox.address
    second_mailbox = agent_world.db.get(Mailbox, other.mailbox_id).address
    signing = ReplySigning(
        parse_assistant_names(f"{first_mailbox}=Ada Test, {second_mailbox}=Sam Reply"),
        False,
        "Alex",
    )
    on_first = scene(agent_world)
    on_second = scene(agent_world, campaign=other)
    on_third = scene(agent_world, campaign=third)  # a mailbox the setting does not list

    _, counts = run_replies(agent_world, RecordingDrafter(draft_to_return=ANSWER), signing=signing)

    assert (counts["drafted"], counts["skipped_no_name"]) == (2, 1)
    stored = {message.contact_id: message for message in answers(agent_world)}
    assert on_third.contact.id not in stored  # nothing drafted, nothing spent on the model
    for on, name, campaign in (
        (on_first, "Ada Test", agent_world.campaign),
        (on_second, "Sam Reply", other),
    ):
        block = render_signature(name, "Alex", signature_parts(campaign, agent_world.footer))
        mailbox = agent_world.db.get(Mailbox, campaign.mailbox_id)
        assert stored[on.contact.id].content_hash == content_hash(
            stored[on.contact.id].subject, ANSWER_BODY, block, mailbox.display_name
        )


def approve(world: World, answer) -> None:
    """The owner approves the answer exactly as it is stored, due now."""
    world.sql(
        "UPDATE outreach.messages SET status = 'scheduled', approved_by = 'owner', "
        "approved_at = :now, approved_hash = content_hash, scheduled_for = :due, "
        "message_id_smtp = :smtp WHERE id = :id",
        now=NOW,
        due=NOW - timedelta(minutes=5),
        smtp=f"<approved-{answer.id}@send.example.com>",
        id=answer.id,
    )


def test_the_optout_line_is_inside_the_hash_and_leaves_with_the_mail_only_when_enabled(
    agent_world: World,
) -> None:
    mailbox_name = agent_world.mailbox.display_name
    block = render_signature(
        "Nora", "Alex", signature_parts(agent_world.campaign, agent_world.footer)
    )
    drafter = RecordingDrafter(draft_to_return=ANSWER)

    # Enabled: the line is drafted into the block the hash covers.
    scene(agent_world)
    run_replies(agent_world, drafter, signing=signing_for("Nora", optout=True))
    [with_line] = answers(agent_world)
    assert with_line.content_hash == content_hash(
        with_line.subject, ANSWER_BODY, f"{block}\n{OPTOUT_LINE}", mailbox_name
    )
    # Disabled: the hash is the one of the plain block.
    scene(agent_world)
    run_replies(agent_world, drafter, signing=signing_for("Nora", optout=False))
    without_line = answers(agent_world)[1]
    assert without_line.content_hash == content_hash(
        without_line.subject, ANSWER_BODY, block, mailbox_name
    )

    # What leaves is what the owner approved: the line only on the one that carries it.
    approve(agent_world, with_line)
    agent_world.settings = agent_world.settings.model_copy(update={"reply_optout_line": True})
    assert tick(agent_world)["sent"] == 1
    approve(agent_world, without_line)
    agent_world.settings = agent_world.settings.model_copy(update={"reply_optout_line": False})
    assert tick(agent_world)["sent"] == 1
    first, second = (
        email.message_from_bytes(path.read_bytes(), policy=policy.default).get_content()
        for path in agent_world.emls()
    )
    assert first.rstrip().endswith(OPTOUT_LINE)
    assert OPTOUT_LINE not in second

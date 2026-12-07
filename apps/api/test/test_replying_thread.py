"""A thread that moves on under an answer: a newer reply stops it, quotes are told by line
starts, and the one builder of the signature block."""

from dataclasses import dataclass
from datetime import timedelta

import pytest
from fixtures.compose_world import RecordingDrafter
from fixtures.reply_world import (
    ANSWER_BODY,
    NAME,
    answer_for,
    answers,
    promote_replies,
    reply_row,
    run_replies,
    scene,
    sent_body,
    signing_for,
    with_assistant,
)
from fixtures.send_world import NOW, World, go_autonomous
from sqlalchemy import select
from test_inbox import contact_row, deliver, mail_for, sent

from nod.db.models import AuditEvent, Message, Reply
from nod.domain import autonomy, review
from nod.domain.drafting.drafter import Draft, DraftRequest
from nod.domain.inbox import _plain
from nod.domain.messages.hashing import content_hash
from nod.domain.messages.signature import signature_block
from nod.domain.replying import HANDOFF_DISCARD, _discards_of, hand_off
from nod.domain.review_queue import review_item
from nod.domain.sending.claim import _snapshot
from nod.domain.sending.send import send_due

BASE_URL = "https://outreach.example.com"


@pytest.fixture
def agent_world(world: World) -> World:
    return with_assistant(world)


# --- A quote starts at a line start --------------------------------------------------


def test_the_stored_reply_keeps_its_line_starts_and_drops_extra_spaces() -> None:
    assert (
        _plain("Yes   please\n\n   go on\n> quoted  line\n") == "Yes please\ngo on\n> quoted line"
    )
    assert _plain("x" * 6000) == "x" * 5000


def test_a_greater_than_in_a_stored_reply_does_not_hide_the_question(agent_world: World) -> None:
    on = scene(agent_world, text="We have > 20 staff. What is your pricing?")

    model, counts = run_replies(agent_world, RecordingDrafter())

    assert model.requests == []
    assert counts["handoff"] == 1
    assert reply_row(agent_world, on).classification == "wants_human"


def test_a_real_quote_below_the_reply_is_not_read_as_the_persons_words(
    agent_world: World,
) -> None:
    on = scene(agent_world, text="Sounds good, send more.\n> Can we set up a call?\n> Sam")

    model, counts = run_replies(agent_world, RecordingDrafter())

    assert counts["handoff"] == 0
    [request] = model.requests
    assert request.thread[-1] == ("prospect", "Sounds good, send more.")
    assert reply_row(agent_world, on).classification == "interested"


# --- a refusal or an unreadable reply stops the agent in the thread ---------------


@pytest.mark.parametrize(
    ("classification", "stops"),
    [
        ("not_interested", True),
        ("uncertain", True),
        ("interested", False),
        ("out_of_office", False),
    ],
)
def test_the_agent_leaves_a_thread_that_says_no_or_cannot_be_read(
    agent_world: World, classification: str, stops: bool
) -> None:
    message = sent(agent_world)

    deliver(agent_world, mail_for(agent_world, message), classification)

    assert (contact_row(agent_world, message).agent_stopped_at is not None) is stops


def test_a_no_audits_what_it_audited_before(agent_world: World) -> None:
    message = sent(agent_world)

    deliver(agent_world, mail_for(agent_world, message), "not_interested")

    actions = agent_world.audit_actions()
    assert "reply.received" in actions
    assert "reply.handoff" not in actions  # the thread is closed, it is not handed over


# --- a newer reply sends an approved answer back to review ------------------------


@pytest.mark.parametrize(
    "classification", ["not_interested", "interested", "uncertain", "wants_human"]
)
def test_an_approved_answer_goes_back_to_review_when_the_person_wrote_again(
    agent_world: World, classification: str
) -> None:
    on = scene(agent_world, received_before=timedelta(hours=3))
    answer = answer_for(agent_world, on)
    later = scene(
        agent_world,
        contact=on.contact,
        text="Wait, one more thing.",
        classification=classification,
        received_before=timedelta(minutes=30),
    )

    counts = agent_world.tick()

    stored = agent_world.stored(answer)
    assert (stored.status, stored.reason) == ("in_review", "thread_changed")
    assert (stored.approved_by, stored.approved_hash, stored.scheduled_for) == (None, None, None)
    assert stored.in_reply_to == later.reply.message_id_smtp  # it now names the newest reply
    assert (counts["sent"], counts["to_review"]) == (0, 1)
    assert agent_world.emls() == []


def test_owner_rereads_approves_again_and_the_answer_goes_out_in_the_new_thread_position(
    agent_world: World,
) -> None:
    on = scene(agent_world, received_before=timedelta(hours=3))
    answer = answer_for(agent_world, on)
    later = scene(
        agent_world,
        contact=on.contact,
        text="Also, we use Xero.",
        classification="interested",
        received_before=timedelta(minutes=30),
    )
    agent_world.tick()
    waiting = agent_world.stored(answer)

    review.approve(
        agent_world.db, answer.id, shown_hash=waiting.content_hash, actor="owner", now=NOW
    )
    agent_world.db.commit()
    counts = agent_world.tick()

    assert counts["sent"] == 1
    assert agent_world.stored(answer).status == "sent"
    sent_mail = agent_world.emls()[0].read_text(encoding="utf-8")
    assert later.reply.message_id_smtp in sent_mail
    assert reply_row(agent_world, later).handled_by == "agent"
    # The older interested reply is covered by the same answer.
    assert reply_row(agent_world, on).handled_by == "agent"


@pytest.mark.parametrize("classification", ["out_of_office", "unsubscribe", "bounce"])
def test_an_approved_answer_ignores_a_newer_reply_that_is_not_a_person_talking(
    agent_world: World, classification: str
) -> None:
    on = scene(agent_world, received_before=timedelta(hours=3))
    answer = answer_for(agent_world, on)
    scene(
        agent_world,
        contact=on.contact,
        text="Automatic notice.",
        classification=classification,
        received_before=timedelta(minutes=30),
    )

    agent_world.tick()

    assert agent_world.stored(answer).status == "sent"


def test_an_older_reply_does_not_change_the_thread(agent_world: World) -> None:
    on = scene(agent_world, received_before=timedelta(hours=1))
    answer = answer_for(agent_world, on)
    scene(agent_world, contact=on.contact, text="Earlier.", received_before=timedelta(hours=9))

    agent_world.tick()

    assert agent_world.stored(answer).status == "sent"


def test_a_cold_message_ignores_replies_that_came_after_it(agent_world: World) -> None:
    cold = agent_world.message()
    scene(
        agent_world,
        contact=agent_world.contact_of(cold),
        text="Maybe later.",
        classification="out_of_office",
        received_before=timedelta(minutes=1),
    )

    agent_world.tick()

    assert agent_world.stored(cold).status == "sent"


@pytest.mark.parametrize(
    ("classification", "stored", "skipped"),
    [("interested", 0, 1), ("not_interested", 0, 1), ("out_of_office", 1, 0)],
)
def test_a_reply_that_arrives_while_the_drafter_works_counts_only_if_a_person_wrote(
    agent_world: World, classification: str, stored: int, skipped: int
) -> None:
    on = scene(agent_world, received_before=timedelta(hours=1))

    @dataclass
    class WritingDrafter:
        def draft(self, request: DraftRequest) -> Draft:
            with agent_world.factory() as db:
                db.add(
                    Reply(
                        contact_id=on.contact.id,
                        message_id=on.cold.id,
                        message_id_smtp="<late@brandco.example.com>",
                        received_at=NOW - timedelta(minutes=1),
                        classification=classification,
                        body="Actually, one more question.",
                    )
                )
                db.commit()
            return Draft(subject="", body=ANSWER_BODY)

    _, counts = run_replies(agent_world, WritingDrafter())

    assert len(answers(agent_world)) == stored
    assert counts["skipped_stopped"] == skipped


# --- The reply level is its own -------------------------------------------------


def test_a_reply_in_with_approval_is_not_auto_sent_when_cold_is_autonomous(
    agent_world: World,
) -> None:
    go_autonomous(agent_world.db)
    assert autonomy.current(agent_world.db, autonomy.SEND_ACTION).level == "autonomous"
    assert autonomy.current(agent_world.db, autonomy.REPLY_ACTION).level == "with_approval"
    answer = answer_for(agent_world, scene(agent_world), approved_by="auto")
    cold = agent_world.message(approved_by="auto")

    counts = agent_world.tick()

    stored = agent_world.stored(answer)
    assert (stored.status, stored.reason) == ("in_review", "autonomy")
    assert agent_world.stored(cold).status == "sent"  # cold is autonomous: it is not held
    assert counts["sent"] == 1


def test_a_cold_message_in_with_approval_is_not_held_by_the_reply_level_being_autonomous(
    agent_world: World,
) -> None:
    promote_replies(agent_world)
    cold = agent_world.message(approved_by="auto")

    agent_world.tick()

    assert agent_world.stored(cold).reason == "autonomy"


# --- one builder for the signature block --------------------------------------------------


def test_review_queue_edit_and_sender_build_the_same_block(agent_world: World) -> None:
    on = scene(agent_world)
    answer = answer_for(agent_world, on, status="in_review", approved_by=None)
    agent_world.sql(
        "UPDATE outreach.messages SET expires_on = :d WHERE id = :id", d=NOW.date(), id=answer.id
    )
    block = signature_block(agent_world.db, answer, signing_for(NAME))
    assert block.missing is False

    item = review_item(
        agent_world.db, answer.id, unsubscribe_base_url=BASE_URL, signing=signing_for(NAME)
    )
    edited = review.edit(
        agent_world.db,
        answer.id,
        subject=answer.subject,
        body="Edited.",
        actor="owner",
        now=NOW,
        unsubscribe_base_url=BASE_URL,
        signing=signing_for(NAME),
    )
    mailbox = agent_world.mailbox
    sender_side = _snapshot(agent_world.db, edited, mailbox, NOW, BASE_URL, signing_for(NAME))

    assert item.footer_text.encode() == block.text.encode()
    assert sender_side.footer_text.encode() == block.text.encode()
    assert edited.content_hash == content_hash(
        edited.subject, "Edited.", block.text, mailbox.display_name
    )


@pytest.mark.parametrize("missing_name", [None, "", "   "])
def test_a_missing_name_means_the_same_everywhere(agent_world: World, missing_name) -> None:
    on = scene(agent_world)
    answer = answer_for(agent_world, on, status="in_review", approved_by=None)
    agent_world.sql(
        "UPDATE outreach.messages SET expires_on = :d WHERE id = :id", d=NOW.date(), id=answer.id
    )

    block = signature_block(agent_world.db, answer, signing_for(missing_name))
    item = review_item(
        agent_world.db, answer.id, unsubscribe_base_url=BASE_URL, signing=signing_for(missing_name)
    )
    snapshot = _snapshot(
        agent_world.db, answer, agent_world.mailbox, NOW, BASE_URL, signing_for(missing_name)
    )

    assert block.missing is True
    assert "[assistant name not set]" in block.text  # a visible placeholder
    assert item.footer_text == block.text
    assert snapshot.footer_text is None  # the sender cannot build it ...
    assert snapshot.facts.presentation_present is False  # ... and sends it to review
    with pytest.raises(review.NotReviewable) as refused:
        review.edit(
            agent_world.db,
            answer.id,
            subject=answer.subject,
            body="Edited.",
            actor="owner",
            now=NOW,
            unsubscribe_base_url=BASE_URL,
            signing=signing_for(missing_name),
        )
    assert refused.value.reason == "no_assistant_name"


# --- smaller things -----------------------------------------------------------------------


def test_the_thread_id_is_the_id_the_provider_kept_when_it_rewrote_ours(
    agent_world: World,
) -> None:
    on = scene(agent_world)
    agent_world.sql(
        "UPDATE outreach.messages SET provider_id = :pid WHERE id = :id",
        pid="<kept-by-provider@mail.example.com>",
        id=on.cold.id,
    )

    run_replies(agent_world, RecordingDrafter(draft_to_return=Draft(subject="", body=ANSWER_BODY)))

    [answer] = answers(agent_world)
    assert answer.thread_id == "<kept-by-provider@mail.example.com>"
    # It goes out threaded under that id and the reply's.
    review.approve(
        agent_world.db, answer.id, shown_hash=answer.content_hash, actor="owner", now=NOW
    )
    agent_world.db.commit()
    agent_world.tick()
    assert "kept-by-provider@mail.example.com" in agent_world.emls()[0].read_text(encoding="utf-8")
    assert sent_body(agent_world)


def test_the_queue_shows_the_reply_the_answer_names_not_the_latest_one(
    agent_world: World,
) -> None:
    on = scene(agent_world, text="The first thing I wrote.", received_before=timedelta(hours=3))
    answer = answer_for(agent_world, on, status="in_review", approved_by=None)
    scene(agent_world, contact=on.contact, text="A later note.", received_before=timedelta(hours=1))

    item = review_item(
        agent_world.db, answer.id, unsubscribe_base_url=BASE_URL, signing=signing_for(NAME)
    )

    assert item.thread_text == "The first thing I wrote."


def test_nothing_in_the_draft_stage_claims_that_owner_reads_it_first() -> None:
    from test_drafter import make_request

    from nod.domain.drafting.prompts_reply import reply_system_prompt

    system = reply_system_prompt(make_request(kind="reply", step_number=1))

    assert "The sender reads every thread" in system
    assert "before it goes out" not in system


# --- T12: a handoff discards what the agent still had pending for the contact ---------------


def test_a_handoff_discards_the_agent_answers_still_pending_for_that_contact(
    agent_world: World,
) -> None:
    mine = scene(agent_world)
    other = scene(agent_world)
    pending = [
        answer_for(agent_world, mine, step_number=1, status="scheduled"),
        answer_for(agent_world, mine, step_number=2, status="in_review", approved_by=None),
        answer_for(agent_world, mine, step_number=3, status="draft", approved_by=None),
    ]
    sent_already = answer_for(agent_world, mine, step_number=4, status="sent")
    untouched = answer_for(agent_world, other, step_number=1, status="scheduled")
    ids = [m.id for m in pending]

    hand_off(agent_world.db, mine.reply, mine.contact, "body", NOW)
    agent_world.db.commit()

    with agent_world.factory() as fresh:
        for message_id in ids:
            row = fresh.get(Message, message_id)
            assert (row.status, row.reason) == ("discarded", HANDOFF_DISCARD)
            assert row.approved_by is None and row.approved_hash is None
            assert row.scheduled_for is None and row.message_id_smtp is None
        assert fresh.get(Message, sent_already.id).status == "sent"
        other_row = fresh.get(Message, untouched.id)
        assert other_row.status == "scheduled" and other_row.approved_by == "owner"
        events = list(
            fresh.scalars(select(AuditEvent).where(AuditEvent.action == "message.discarded"))
        )
    assert sorted(e.details["message_id"] for e in events) == sorted(ids)
    assert all(
        e.details["contact_id"] == mine.contact.id and e.details["reason"] == HANDOFF_DISCARD
        for e in events
    )
    assert _discards_of(agent_world.db, mine.reply.message_id_smtp) == (0, 0)


def test_a_discarded_answer_is_not_sent_by_the_next_send_tick(agent_world: World) -> None:
    agent_world.open_gate()
    on = scene(agent_world)
    other = scene(agent_world)
    answer_for(agent_world, on, status="scheduled")
    kept = answer_for(agent_world, other, status="scheduled")

    hand_off(agent_world.db, on.reply, on.contact, "body", NOW)
    agent_world.db.commit()
    send_due(agent_world.factory, settings=agent_world.settings)

    sent_ids = [m.id for m in answers(agent_world) if m.status == "sent"]
    assert sent_ids == [kept.id]  # the other contact's answer goes; the handed-over one does not

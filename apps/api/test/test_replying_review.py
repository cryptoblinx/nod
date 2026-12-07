"""Reviewing the agent's answers: their own autonomy action, hash and queue rows."""

from datetime import timedelta

import pytest
from fixtures.compose_world import RecordingDrafter
from fixtures.reply_world import (
    ANSWER_BODY,
    NAME,
    answer_for,
    answers,
    promote_replies,
    run_replies,
    scene,
    signing_for,
    with_assistant,
)
from fixtures.send_world import NOW, World, go_autonomous
from sqlalchemy import select

from nod.db.models import Message
from nod.domain import autonomy, review
from nod.domain.autonomy import REPLY_ACTION, SEND_ACTION, DemotionCause
from nod.domain.drafting.compose_candidates import plan_work
from nod.domain.drafting.drafter import Draft
from nod.domain.messages.hashing import content_hash
from nod.domain.messages.signature import render_signature, signature_parts

BASE_URL = "https://outreach.example.com"


@pytest.fixture
def agent_world(world: World) -> World:
    return with_assistant(world)


def level(world: World, action: str) -> str:
    world.db.commit()
    return autonomy.current(world.db, action).level


def clean(world: World, action: str) -> int:
    return autonomy.current(world.db, action).clean_approvals


def in_review(world: World, **fields) -> Message:
    return answer_for(world, scene(world), status="in_review", approved_by=None, **fields)


def approve(world: World, message: Message) -> Message:
    done = review.approve(
        world.db, message.id, shown_hash=message.content_hash, actor="owner", now=NOW
    )
    world.db.commit()
    return done


def cold_in_review(world: World) -> Message:
    """A cold email waiting for the owner, due today."""
    cold = world.message(status="in_review", approved_by=None)
    world.sql(
        "UPDATE outreach.messages SET expires_on = :day WHERE id = :id", day=NOW.date(), id=cold.id
    )
    world.db.refresh(cold)
    return cold


def auto_answer(world: World) -> Message:
    return answer_for(world, scene(world), approved_by="auto")


# --- approval counts on the action of the message's kind ------------------------------------


def test_reply_approvals_count_on_their_own_action_and_promotion_needs_fifty(
    agent_world: World,
) -> None:
    approved = approve(agent_world, in_review(agent_world))

    assert (approved.status, approved.approved_by) == ("scheduled", "owner")
    assert approved.scheduled_for == NOW  # inside the window: it goes out at once
    assert clean(agent_world, REPLY_ACTION) == 1
    assert clean(agent_world, SEND_ACTION) == 0

    for _ in range(48):
        autonomy.record_owner_approval(
            agent_world.db, action=REPLY_ACTION, corrected=False, actor="owner", now=NOW
        )
    with pytest.raises(autonomy.PromotionRefused):
        autonomy.promote(agent_world.db, REPLY_ACTION, actor="owner", now=NOW)  # 49
    autonomy.record_owner_approval(
        agent_world.db, action=REPLY_ACTION, corrected=False, actor="owner", now=NOW
    )
    assert autonomy.current(agent_world.db, REPLY_ACTION).proposed_at == NOW
    assert (
        autonomy.promote(agent_world.db, REPLY_ACTION, actor="owner", now=NOW).level == "autonomous"
    )
    assert autonomy.current(agent_world.db, SEND_ACTION).level == "with_approval"


def test_reply_counters_are_independent_of_cold_counters(agent_world: World) -> None:
    for _ in range(3):
        autonomy.record_owner_approval(
            agent_world.db, action=SEND_ACTION, corrected=False, actor="owner", now=NOW
        )
    approve(agent_world, in_review(agent_world))
    assert (clean(agent_world, SEND_ACTION), clean(agent_world, REPLY_ACTION)) == (3, 1)

    autonomy.record_correction(agent_world.db, action=REPLY_ACTION, actor="owner", now=NOW)
    assert (clean(agent_world, SEND_ACTION), clean(agent_world, REPLY_ACTION)) == (3, 0)

    autonomy.record_owner_approval(
        agent_world.db, action=SEND_ACTION, corrected=True, actor="owner", now=NOW
    )
    approve(agent_world, in_review(agent_world))
    assert (clean(agent_world, SEND_ACTION), clean(agent_world, REPLY_ACTION)) == (0, 1)


def test_redoing_or_discarding_an_answer_restarts_only_the_reply_streak(
    agent_world: World,
) -> None:
    autonomy.record_owner_approval(
        agent_world.db, action=SEND_ACTION, corrected=False, actor="owner", now=NOW
    )
    approve(agent_world, in_review(agent_world))
    redone = in_review(agent_world)
    review.redo(agent_world.db, redone.id, note="shorter", actor="owner", now=NOW)
    assert (clean(agent_world, SEND_ACTION), clean(agent_world, REPLY_ACTION)) == (1, 0)

    approve(agent_world, in_review(agent_world))
    review.discard(agent_world.db, in_review(agent_world).id, actor="owner", now=NOW)
    assert (clean(agent_world, SEND_ACTION), clean(agent_world, REPLY_ACTION)) == (1, 0)


def test_cold_approvals_still_count_on_the_send_action(agent_world: World) -> None:
    cold = cold_in_review(agent_world)
    approve(agent_world, cold)

    assert (clean(agent_world, SEND_ACTION), clean(agent_world, REPLY_ACTION)) == (1, 0)


# --- The owner touching what the agent sent on its own ------------------------------------------


@pytest.mark.parametrize("how", ["edit", "redo", "discard"])
def test_owner_correcting_an_auto_reply_demotes_the_reply_action(
    agent_world: World, how: str
) -> None:
    promote_replies(agent_world)
    go_autonomous(agent_world.db)
    auto = auto_answer(agent_world)
    other = auto_answer(agent_world)
    cold = agent_world.message(approved_by="auto")

    if how == "edit":
        review.edit(
            agent_world.db,
            auto.id,
            subject=auto.subject,
            body=auto.body + " Alex's words.",
            actor="owner",
            now=NOW,
            unsubscribe_base_url=BASE_URL,
            signing=signing_for(NAME),
        )
    elif how == "redo":
        review.redo(agent_world.db, auto.id, note="warmer", actor="owner", now=NOW)
    else:
        review.discard(agent_world.db, auto.id, actor="owner", now=NOW)
    agent_world.db.commit()

    with agent_world.factory() as db:
        row = autonomy.current(db, REPLY_ACTION)
        expected = (
            "owner_discarded_auto_reply" if how == "discard" else "owner_corrected_auto_reply"
        )
        assert (row.level, row.change_reason) == ("with_approval", expected)
        assert (
            autonomy.current(db, SEND_ACTION).level == "autonomous"
        )  # the cold level is untouched
    assert DemotionCause.OWNER_CORRECTED_AUTO_REPLY.value == "owner_corrected_auto_reply"
    # The other auto-approved, unsent answer goes back to review; the cold one is not touched.
    assert agent_world.stored(other).status == "in_review"
    assert agent_world.stored(other).approved_by is None
    assert agent_world.stored(cold).status == "scheduled"
    assert agent_world.stored(cold).approved_by == "auto"


def test_owner_correcting_an_auto_cold_message_leaves_the_reply_action(
    agent_world: World,
) -> None:
    promote_replies(agent_world)
    go_autonomous(agent_world.db)
    cold = agent_world.message(approved_by="auto")
    auto = auto_answer(agent_world)

    review.discard(agent_world.db, cold.id, actor="owner", now=NOW)
    agent_world.db.commit()

    assert level(agent_world, SEND_ACTION) == "with_approval"
    assert level(agent_world, REPLY_ACTION) == "autonomous"
    assert agent_world.stored(auto).approved_by == "auto"


# --- editing: the block is in the hash -----------------------------------------------------


def test_editing_an_answer_rehashes_it_with_the_signature_block(agent_world: World) -> None:
    message = in_review(agent_world)

    edited = review.edit(
        agent_world.db,
        message.id,
        subject=message.subject,
        body="A new body from Alex.",
        actor="owner",
        now=NOW,
        unsubscribe_base_url=BASE_URL,
        signing=signing_for(NAME),
    )
    agent_world.db.commit()

    block = render_signature(
        NAME, "Alex", signature_parts(agent_world.campaign, agent_world.footer)
    )
    name = agent_world.mailbox.display_name
    assert edited.content_hash == content_hash(edited.subject, "A new body from Alex.", block, name)
    assert (edited.status, edited.corrected) == ("in_review", True)
    approved = approve(agent_world, edited)
    assert approved.status == "scheduled"


def test_an_answer_cannot_be_edited_without_the_assistants_name(agent_world: World) -> None:
    message = in_review(agent_world)

    with pytest.raises(review.NotReviewable) as refused:
        review.edit(
            agent_world.db,
            message.id,
            subject=message.subject,
            body="Changed.",
            actor="owner",
            now=NOW,
            unsubscribe_base_url=BASE_URL,
        )

    assert refused.value.reason == "no_assistant_name"


def test_an_owner_edit_that_breaks_a_rule_is_only_flagged(agent_world: World) -> None:
    message = in_review(agent_world)

    edited = review.edit(
        agent_world.db,
        message.id,
        subject=message.subject,
        body="It costs $9,000, see https://example.com",
        actor="owner",
        now=NOW,
        unsubscribe_base_url=BASE_URL,
        signing=signing_for(NAME),
    )

    assert {"price", "link"} <= set(edited.problems)


# --- autonomous: the validator runs again before the answer is approved alone --------------------


def test_in_autonomous_an_answer_with_a_problem_is_not_approved_on_its_own(
    agent_world: World,
) -> None:
    promote_replies(agent_world)
    message = in_review(agent_world, body="It starts at $3,000.")

    approved = review.approve_auto(agent_world.db, message, NOW)

    assert approved is False
    assert message.status == "in_review"
    assert "price" in message.problems


def test_the_daily_revision_leaves_the_answers_alone(agent_world: World) -> None:
    promote_replies(agent_world)
    go_autonomous(agent_world.db)
    scene(agent_world)
    run_replies(agent_world, RecordingDrafter(draft_to_return=Draft(subject="", body=ANSWER_BODY)))
    [answer] = answers(agent_world)
    agent_world.sql("UPDATE outreach.messages SET status = 'draft' WHERE id = :id", id=answer.id)

    counts = review.run_revision(agent_world.db, NOW)

    assert counts["auto_approved"] == 0
    assert agent_world.stored(answer).status == "draft"


# --- the queue -----------------------------------------------------------------------------


def test_the_queue_shows_an_answer_with_its_block_and_the_reply_it_answers(
    agent_world: World,
) -> None:
    cold_in_review(agent_world)
    on = scene(agent_world, text="Please tell me how it works.")
    answer = answer_for(agent_world, on, status="in_review", approved_by=None)
    agent_world.sql(
        "UPDATE outreach.messages SET expires_on = :day WHERE id = :id",
        day=NOW.date(),
        id=answer.id,
    )
    # created_at takes the database clock; on the real date of NOW the cold rows made above would
    # count as created "today". Two days back keeps the counters about the answer alone.
    agent_world.sql("UPDATE outreach.messages SET created_at = :t", t=NOW - timedelta(days=2))

    queue = review.review_queue(
        agent_world.db, NOW, unsubscribe_base_url=BASE_URL, signing=signing_for(NAME)
    )

    [first, second] = queue.items
    assert (first.id, first.kind) == (answer.id, "reply")  # a person waiting comes first
    assert second.kind == "cold"
    assert first.thread_text == "Please tell me how it works."
    assert second.thread_text is None
    assert first.footer_text.startswith("Nora, AI agent on Alex's team.")
    assert "/u/" not in first.footer_text
    assert (queue.first_today, queue.follow_ups_today) == (0, 0)  # answers are not cold drafts


def test_the_answers_are_not_counted_by_the_cold_drafting_caps(agent_world: World) -> None:
    scene(agent_world)
    run_replies(agent_world, RecordingDrafter(draft_to_return=Draft(subject="", body=ANSWER_BODY)))
    with agent_world.factory() as db:
        assert db.scalar(select(Message.id).where(Message.kind == "reply")) is not None
        plan = plan_work(db, NOW, BASE_URL)
    assert plan.counts["first"] == 0
    assert plan.works == []

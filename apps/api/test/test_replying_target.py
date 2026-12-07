"""Which reply the agent answers: the contact's newest conversational one, once."""

from datetime import timedelta

import pytest
from fixtures.compose_world import RecordingDrafter
from fixtures.reply_world import (
    ANSWER_BODY,
    answers,
    reply_row,
    run_replies,
    scene,
    with_assistant,
)
from fixtures.send_world import NOW, World

from nod.domain import review
from nod.domain.drafting.drafter import Draft
from nod.domain.messages.reply_rules import CONVERSATIONAL


@pytest.fixture
def agent_world(world: World) -> World:
    return with_assistant(world)


def model() -> RecordingDrafter:
    return RecordingDrafter(draft_to_return=Draft(subject="", body=ANSWER_BODY))


def test_conversational_replies_are_the_four_a_person_writes() -> None:
    assert set(CONVERSATIONAL) == {"interested", "not_interested", "uncertain", "wants_human"}


def test_an_out_of_office_after_the_interested_reply_neither_loops_nor_blocks(
    agent_world: World,
) -> None:
    on = scene(agent_world, received_before=timedelta(hours=3))
    scene(
        agent_world,
        contact=on.contact,
        text="I am away until Monday.",
        classification="out_of_office",
        received_before=timedelta(hours=1),
    )
    drafter = model()

    _, first = run_replies(agent_world, drafter)
    _, second = run_replies(agent_world, drafter)

    assert len(drafter.requests) == 1  # drafted once, not once per cycle
    assert first["drafted"] == 1
    assert first["skipped_stopped"] == second["skipped_stopped"] == 0
    assert second["skipped_pending"] == 1
    [answer] = answers(agent_world)
    assert answer.in_reply_to == on.reply.message_id_smtp


def test_two_interested_replies_get_one_answer_to_the_newest(agent_world: World) -> None:
    a = scene(agent_world, text="First note.", received_before=timedelta(hours=4))
    b = scene(
        agent_world, contact=a.contact, text="Second note.", received_before=timedelta(hours=1)
    )
    drafter = model()

    run_replies(agent_world, drafter)
    [answer] = answers(agent_world)
    assert answer.in_reply_to == b.reply.message_id_smtp
    review.approve(
        agent_world.db, answer.id, shown_hash=answer.content_hash, actor="owner", now=NOW
    )
    agent_world.db.commit()
    agent_world.tick()
    _, after = run_replies(agent_world, drafter)

    assert reply_row(agent_world, b).handled_by == "agent"
    assert reply_row(agent_world, a).handled_by == "agent"
    assert len(drafter.requests) == 1  # no second turn is drafted for the older reply
    assert after["drafted"] == 0
    assert len(answers(agent_world)) == 1


@pytest.mark.parametrize("last", ["not_interested", "uncertain", "wants_human"])
def test_nothing_is_planned_when_the_newest_conversational_reply_is_not_interested(
    agent_world: World, last: str
) -> None:
    a = scene(agent_world, text="Sounds interesting.", received_before=timedelta(hours=3))
    scene(
        agent_world,
        contact=a.contact,
        text="Actually, no.",
        classification=last,
        received_before=timedelta(hours=1),
    )
    drafter = model()

    _, counts = run_replies(agent_world, drafter)

    assert drafter.requests == []
    assert answers(agent_world) == []
    assert not any(value for key, value in counts.items() if key != "disabled")


def test_an_interested_reply_after_a_no_is_answered(agent_world: World) -> None:
    a = scene(
        agent_world,
        text="Not now.",
        classification="not_interested",
        received_before=timedelta(hours=3),
    )
    scene(
        agent_world,
        contact=a.contact,
        text="Actually, tell me more.",
        received_before=timedelta(hours=1),
    )
    drafter = model()

    _, counts = run_replies(agent_world, drafter)

    assert counts["drafted"] == 1
    assert len(drafter.requests) == 1

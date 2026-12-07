"""The review screen and its edit and approve routes, for the agent's answers."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from fixtures.auth import ADMIN_PASSWORD
from fixtures.reply_world import NAME, answer_for, scene, with_assistant
from fixtures.send_world import NOW, World

from nod.api.app import create_app
from nod.config import Settings
from nod.domain import autonomy
from nod.domain.messages.hashing import content_hash
from nod.domain.messages.signature import render_signature, signature_parts

LINE = "Nora, AI agent on Alex's team."


def signed_client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url="https://testserver") as client:
        response = client.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        assert response.status_code == 200
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        yield client


@pytest.fixture
def agent_world(world: World) -> World:
    return with_assistant(world)


@pytest.fixture
def named_client(agent_world: World, admin_user) -> Iterator[TestClient]:
    yield from signed_client(agent_world.settings)


@pytest.fixture
def unnamed_client(agent_world: World, admin_user) -> Iterator[TestClient]:
    yield from signed_client(agent_world.settings.model_copy(update={"assistant_name": None}))


def waiting_answer(world: World):
    on = scene(world, text="How does it work for a firm our size?")
    return on, answer_for(world, on, status="in_review", approved_by=None)


def test_the_review_screen_lists_an_answer_with_its_block_and_the_reply(
    agent_world: World, named_client: TestClient
) -> None:
    on, answer = waiting_answer(agent_world)

    [item] = named_client.get("/api/review").json()["items"]

    assert item["id"] == answer.id
    assert item["kind"] == "reply"
    assert item["thread_text"] == on.reply.body
    assert item["footer_text"].startswith(LINE)
    assert "/u/" not in item["footer_text"]
    assert item["content_hash"] == answer.content_hash


def test_owner_edits_an_answer_and_approves_the_new_hash(
    agent_world: World, named_client: TestClient
) -> None:
    _, answer = waiting_answer(agent_world)

    edited = named_client.put(
        f"/api/messages/{answer.id}", json={"subject": answer.subject, "body": "Alex's own words."}
    )

    assert edited.status_code == 200
    block = render_signature(
        NAME, "Alex", signature_parts(agent_world.campaign, agent_world.footer)
    )
    expected = content_hash(
        answer.subject, "Alex's own words.", block, agent_world.mailbox.display_name
    )
    assert edited.json()["content_hash"] == expected
    approved = named_client.post(f"/api/messages/{answer.id}/approve", json={"hash": expected})
    assert approved.status_code == 200
    assert approved.json()["status"] == "scheduled"
    with agent_world.factory() as db:
        assert autonomy.current(db, autonomy.REPLY_ACTION).clean_approvals == 0  # corrected
        assert autonomy.current(db, autonomy.SEND_ACTION).clean_approvals == 0
    assert agent_world.stored(answer).scheduled_for == NOW


def test_approving_an_answer_counts_on_the_reply_action(
    agent_world: World, named_client: TestClient
) -> None:
    _, answer = waiting_answer(agent_world)

    response = named_client.post(
        f"/api/messages/{answer.id}/approve", json={"hash": answer.content_hash}
    )

    assert response.status_code == 200
    with agent_world.factory() as db:
        assert autonomy.current(db, autonomy.REPLY_ACTION).clean_approvals == 1
        assert autonomy.current(db, autonomy.SEND_ACTION).clean_approvals == 0


def test_without_an_assistant_name_an_answer_cannot_be_edited(
    agent_world: World, unnamed_client: TestClient
) -> None:
    _, answer = waiting_answer(agent_world)

    response = unnamed_client.put(
        f"/api/messages/{answer.id}", json={"subject": answer.subject, "body": "Changed."}
    )

    assert response.status_code == 409
    assert "no_assistant_name" in response.json()["detail"]
    assert agent_world.stored(answer).body == answer.body

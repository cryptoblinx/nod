import pytest
from fixtures.phase_d import add_campaign
from sqlalchemy import select

from nod.db.models import AuditEvent
from nod.domain import lessons


def _add(client, **fields):
    body = {"playbook": "outreach-test", "kind": "cold", "body": "Open with the missing hire."}
    return client.post("/api/lessons", json={**body, **fields})


def test_lessons_need_sign_in(client) -> None:
    assert client.get("/api/lessons").status_code == 401
    assert client.post("/api/lessons", json={}).status_code == 401
    assert client.patch("/api/lessons/1", json={"active": False}).status_code == 401
    assert client.delete("/api/lessons/1").status_code == 401


def test_lessons_are_listed_added_toggled_and_deleted(signed_in, api_world, db) -> None:
    playbook = api_world.campaign.playbook
    created = _add(signed_in, playbook=playbook)

    assert created.status_code == 201
    body = created.json()
    assert set(body) == {
        "id", "playbook", "kind", "source", "body", "message_id", "active", "created_at",
        "created_by",
    }  # fmt: skip
    assert (body["playbook"], body["kind"], body["source"], body["active"]) == (
        playbook,
        "cold",
        "manual",
        True,
    )
    assert (body["message_id"], body["created_by"]) == (None, "user:admin")
    # The same text again is the same lesson, not a second row.
    assert _add(signed_in, playbook=playbook).json()["id"] == body["id"]
    add_campaign(db, "other-playbook")
    db.commit()
    other = _add(signed_in, playbook="other-playbook", kind="reply", body="Keep it short.")
    assert other.status_code == 201

    everything = signed_in.get("/api/lessons").json()
    assert [row["playbook"] for row in everything] == sorted(row["playbook"] for row in everything)
    assert len(everything) == 2
    only = signed_in.get("/api/lessons", params={"playbook": playbook}).json()
    assert [row["id"] for row in only] == [body["id"]]

    off = signed_in.patch(f"/api/lessons/{body['id']}", json={"active": False})
    assert off.status_code == 200 and off.json()["active"] is False
    assert lessons.active_texts(db, playbook, "cold") == ()
    assert signed_in.patch(f"/api/lessons/{body['id']}", json={"active": True}).json()["active"]

    assert signed_in.delete(f"/api/lessons/{body['id']}").status_code == 204
    assert signed_in.delete(f"/api/lessons/{body['id']}").status_code == 404
    assert signed_in.patch(f"/api/lessons/{body['id']}", json={"active": True}).status_code == 404
    actions = {
        e.action for e in db.scalars(select(AuditEvent).where(AuditEvent.entity == "lesson"))
    }
    assert {
        "lesson.recorded",
        "lesson.deactivated",
        "lesson.activated",
        "lesson.deleted",
    } <= actions


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": "otro"},
        {"body": ""},
        {"body": "   "},
        {"body": "x" * 301},
        {"playbook": ""},
        {"playbook": "a" * 121},
        {"body": "bad\x00text"},
    ],
)
def test_a_bad_type_or_an_empty_note_is_422(signed_in, api_world, fields) -> None:
    good = {"playbook": api_world.campaign.playbook, **fields}
    assert _add(signed_in, **good).status_code == 422
    assert signed_in.get("/api/lessons").json() == []


def test_a_playbook_no_campaign_carries_is_422_and_a_known_one_is_201(signed_in, api_world) -> None:
    # The short name is what one types; campaigns store the path.
    unknown = _add(signed_in, playbook="accounting_us")

    assert unknown.status_code == 422
    assert unknown.json()["detail"] == "Unknown playbook."
    assert signed_in.get("/api/lessons").json() == []
    assert _add(signed_in, playbook=api_world.campaign.playbook).status_code == 201

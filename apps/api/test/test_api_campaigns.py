import pytest
from fixtures.pipeline import make_mailbox
from sqlalchemy import select

from nod.api.app import ROUTERS
from nod.db.models import AuditEvent, Campaign, Sequence, SequenceStep

NEW_CAMPAIGN = {"name": "free-email", "segment": "accounting_us", "mailbox_id": 1}
STEP = {"step": 1, "variant": "A", "wait_days": 0, "instructions": "Write a short note."}


def _steps(db, campaign_id: int) -> set[tuple[int, str, int]]:
    db.rollback()
    rows = db.execute(
        select(SequenceStep.step, SequenceStep.variant, SequenceStep.wait_days)
        .join(Sequence, Sequence.id == SequenceStep.sequence_id)
        .where(Sequence.campaign_id == campaign_id)
    ).all()
    return {tuple(row) for row in rows}


def test_campaigns_need_sign_in_and_csrf(client, admin_user, api_world) -> None:
    for path in ("/api/campaigns", "/api/campaigns/1/sequence"):
        assert client.get(path).status_code == 401
    assert client.post("/api/campaigns", json=NEW_CAMPAIGN).status_code == 401
    assert client.post("/api/campaigns/1/pause").status_code == 401
    assert client.post("/api/campaigns/1/resume").status_code == 401
    assert client.put("/api/campaigns/1/sequence", json={"steps": []}).status_code == 401
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"}
    )
    assert login.status_code == 200  # signed in, but no X-CSRF-Token header
    assert client.post("/api/campaigns", json=NEW_CAMPAIGN).status_code == 403
    assert client.post("/api/campaigns/1/pause").status_code == 403
    assert client.put("/api/campaigns/1/sequence", json={"steps": []}).status_code == 403
    assert client.get("/api/campaigns").status_code == 200


def test_campaign_creation_needs_no_office_id(api_world, signed_in, db) -> None:
    payload = {**NEW_CAMPAIGN, "mailbox_id": api_world.mailbox.id}

    created = signed_in.post("/api/campaigns", json=payload)

    assert created.status_code == 201
    body = created.json()
    assert (body["name"], body["status"], body["segment"]) == (
        "free-email",
        "active",
        "accounting_us",
    )
    assert body["playbook"] == "free-email"  # no playbook given: the campaign's name
    assert "campaign_name" not in body
    assert _steps(db, body["id"]) == set()
    sequences = db.scalars(select(Sequence).where(Sequence.campaign_id == body["id"])).all()
    assert len(sequences) == 1
    assert len(signed_in.get("/api/campaigns").json()) == 2
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "campaign.created")).one()
    assert event.actor == "user:admin"


def test_a_campaign_can_name_its_own_playbook(api_world, signed_in) -> None:
    payload = {**NEW_CAMPAIGN, "mailbox_id": api_world.mailbox.id, "playbook": "  dental-us "}

    body = signed_in.post("/api/campaigns", json=payload).json()

    assert body["playbook"] == "dental-us"


def test_a_campaign_name_is_taken_once(api_world, signed_in) -> None:
    taken = signed_in.post(
        "/api/campaigns",
        json={**NEW_CAMPAIGN, "mailbox_id": api_world.mailbox.id, "name": api_world.campaign.name},
    )

    assert taken.status_code == 422
    assert isinstance(taken.json()["detail"], str)


def test_a_campaign_name_is_taken_whatever_its_case(api_world, signed_in) -> None:
    shouting = api_world.campaign.name.upper()
    assert shouting != api_world.campaign.name
    taken = signed_in.post(
        "/api/campaigns",
        json={**NEW_CAMPAIGN, "mailbox_id": api_world.mailbox.id, "name": shouting},
    )

    assert taken.status_code == 422


def test_a_campaign_name_is_taken_when_only_postgres_folds_it_the_same(
    api_world, signed_in
) -> None:
    """Python lowers the dotted capital I differently from the unique index on lower(name)."""
    payload = {**NEW_CAMPAIGN, "mailbox_id": api_world.mailbox.id}
    assert signed_in.post("/api/campaigns", json={**payload, "name": "i"}).status_code == 201

    taken = signed_in.post("/api/campaigns", json={**payload, "name": "İ"})

    assert taken.status_code == 422
    assert "already exists" in taken.json()["detail"]


def test_the_campaign_routes_are_exactly_nods_own() -> None:
    routes = {
        (method, route.path)
        for router in ROUTERS
        for route in router.routes
        if route.path.startswith("/api/campaign")
        for method in route.methods
    }
    assert routes == {
        ("GET", "/api/campaigns"),
        ("GET", "/api/campaigns/figures"),
        ("POST", "/api/campaigns"),
        ("POST", "/api/campaigns/{campaign_id}/pause"),
        ("POST", "/api/campaigns/{campaign_id}/resume"),
        ("PATCH", "/api/campaigns/{campaign_id}"),
        ("DELETE", "/api/campaigns/{campaign_id}"),
        ("GET", "/api/campaigns/{campaign_id}/sequence"),
        ("PUT", "/api/campaigns/{campaign_id}/sequence"),
    }


def test_a_campaign_needs_an_existing_mailbox(api_world, signed_in) -> None:
    response = signed_in.post("/api/campaigns", json={**NEW_CAMPAIGN, "mailbox_id": 9999})
    assert response.status_code == 422


@pytest.mark.parametrize(
    "changes",
    [
        {"window_start": "17:00:00", "window_end": "08:00:00"},
        {"weekdays": []},
        {"weekdays": [0]},
        {"weekdays": [8]},
        {"default_timezone": "Mars/Base"},
        {"daily_limit": 0},
        {"language": "fr"},
        {"name": "a\x00b"},
        {"signature": "a\x00b"},
    ],
)
def test_bad_campaign_bodies_are_422(api_world, signed_in, changes) -> None:
    payload = {**NEW_CAMPAIGN, "mailbox_id": api_world.mailbox.id, **changes}
    assert signed_in.post("/api/campaigns", json=payload).status_code == 422


def test_pause_and_resume(api_world, signed_in, db) -> None:
    campaign_id = api_world.campaign.id

    paused = signed_in.post(f"/api/campaigns/{campaign_id}/pause")
    resumed = signed_in.post(f"/api/campaigns/{campaign_id}/resume")

    assert paused.status_code == resumed.status_code == 200
    assert (paused.json()["status"], resumed.json()["status"]) == ("paused", "active")
    db.rollback()
    assert db.get(Campaign, campaign_id).status == "active"
    actions = db.scalars(select(AuditEvent.action).where(AuditEvent.action.like("campaign.%")))
    assert sorted(actions) == ["campaign.state", "campaign.state"]
    assert signed_in.post("/api/campaigns/999/pause").status_code == 404
    assert signed_in.post("/api/campaigns/999/resume").status_code == 404
    assert signed_in.post("/api/campaigns/0/pause").status_code == 422


def test_the_sequence_is_listed_by_step(api_world, signed_in) -> None:
    body = signed_in.get(f"/api/campaigns/{api_world.campaign.id}/sequence").json()

    assert [(s["step"], s["variant"], s["wait_days"]) for s in body["steps"]] == [
        (1, "A", 0),
        (2, "A", 3),
    ]
    assert signed_in.get("/api/campaigns/999/sequence").status_code == 404


def test_steps_in_use_cannot_be_removed(api_world, signed_in, db) -> None:
    api_world.message(step_number=1)  # step (1, A) now has a message
    campaign_id = api_world.campaign.id
    path = f"/api/campaigns/{campaign_id}/sequence"

    blocked = signed_in.put(path, json={"steps": [{**STEP, "step": 2, "wait_days": 3}]})

    assert blocked.status_code == 409
    assert "step 1" in blocked.json()["detail"]
    assert _steps(db, campaign_id) == {(1, "A", 0), (2, "A", 3)}

    # Keeping the used step (changing its wait), dropping the unused one and adding a variant.
    allowed = signed_in.put(
        path,
        json={"steps": [{**STEP, "wait_days": 1}, {**STEP, "variant": "B", "wait_days": 2}]},
    )

    assert allowed.status_code == 200
    assert [(s["step"], s["variant"], s["wait_days"]) for s in allowed.json()["steps"]] == [
        (1, "A", 1),
        (1, "B", 2),
    ]
    assert _steps(db, campaign_id) == {(1, "A", 1), (1, "B", 2)}
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "campaign.sequence")).one()
    assert event.details == {"campaign_id": campaign_id, "step_count": 2}


def test_the_sequence_of_a_new_campaign_can_be_written(api_world, signed_in, db) -> None:
    created = signed_in.post(
        "/api/campaigns", json={**NEW_CAMPAIGN, "mailbox_id": api_world.mailbox.id}
    ).json()

    response = signed_in.put(
        f"/api/campaigns/{created['id']}/sequence",
        json={"steps": [STEP, {**STEP, "step": 2, "wait_days": 4}]},
    )

    assert response.status_code == 200
    assert _steps(db, created["id"]) == {(1, "A", 0), (2, "A", 4)}


@pytest.mark.parametrize(
    "steps",
    [
        [{**STEP, "step": 0}],
        [{**STEP, "step": 6}],
        [{**STEP, "variant": "D"}],
        [{**STEP, "wait_days": -1}],
        [{**STEP, "instructions": ""}],
        [{**STEP, "instructions": "a\x00b"}],
        [STEP, STEP],
        [{**STEP, "step": (i % 5) + 1, "variant": "ABC"[i % 3]} for i in range(16)],
    ],
)
def test_bad_steps_are_422(api_world, signed_in, db, steps) -> None:
    campaign_id = api_world.campaign.id

    response = signed_in.put(f"/api/campaigns/{campaign_id}/sequence", json={"steps": steps})

    assert response.status_code == 422
    assert _steps(db, campaign_id) == {(1, "A", 0), (2, "A", 3)}


def test_a_second_mailbox_can_front_a_campaign(api_world, signed_in) -> None:
    other = make_mailbox(api_world.db)
    api_world.db.commit()

    response = signed_in.post("/api/campaigns", json={**NEW_CAMPAIGN, "mailbox_id": other.id})

    assert response.status_code == 201
    assert response.json()["mailbox_id"] == other.id


SCHEDULE = {
    "window_start": "07:00:00",
    "window_end": "21:00:00",
    "weekdays": [1, 2, 3, 4, 5, 6, 7],
    "default_timezone": "America/New_York",
    "daily_limit": 4,
}


def test_a_created_campaign_schedule_and_limit_can_be_changed(api_world, signed_in, db) -> None:
    campaign_id = api_world.campaign.id

    changed = signed_in.patch(f"/api/campaigns/{campaign_id}", json=SCHEDULE)

    assert changed.status_code == 200
    body = changed.json()
    assert (body["window_start"], body["window_end"]) == ("07:00:00", "21:00:00")
    assert (body["weekdays"], body["daily_limit"]) == ([1, 2, 3, 4, 5, 6, 7], 4)
    assert body["default_timezone"] == "America/New_York"
    db.rollback()
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "campaign.schedule")).one()
    assert event.details["campaign_id"] == campaign_id


@pytest.mark.parametrize(
    "change",
    [
        {"window_start": "21:00:00", "window_end": "07:00:00"},
        {"weekdays": []},
        {"weekdays": [8]},
        {"daily_limit": 0},
        {"default_timezone": "Mars/Base"},
    ],
)
def test_a_bad_schedule_is_refused(api_world, signed_in, change) -> None:
    path = f"/api/campaigns/{api_world.campaign.id}"
    assert signed_in.patch(path, json={**SCHEDULE, **change}).status_code == 422
    assert signed_in.patch("/api/campaigns/999", json=SCHEDULE).status_code == 404


def test_a_campaign_with_no_contact_can_be_deleted(api_world, signed_in, db) -> None:
    campaign_id = api_world.campaign.id

    gone = signed_in.delete(f"/api/campaigns/{campaign_id}")

    assert gone.status_code == 204
    db.rollback()
    assert db.scalar(select(Campaign.id).where(Campaign.id == campaign_id)) is None
    assert _steps(db, campaign_id) == set()
    assert db.scalars(select(AuditEvent).where(AuditEvent.action == "campaign.deleted")).one()
    assert signed_in.delete(f"/api/campaigns/{campaign_id}").status_code == 404


def test_a_campaign_that_already_has_contacts_is_never_deleted(api_world, signed_in, db) -> None:
    api_world.message(step_number=1)

    refused = signed_in.delete(f"/api/campaigns/{api_world.campaign.id}")

    assert refused.status_code == 409
    assert "pause" in refused.json()["detail"].lower()
    db.rollback()
    assert db.get(Campaign, api_world.campaign.id) is not None


def test_editing_and_deleting_need_sign_in_and_csrf(client, admin_user, api_world) -> None:
    assert client.patch("/api/campaigns/1", json=SCHEDULE).status_code == 401
    assert client.delete("/api/campaigns/1").status_code == 401

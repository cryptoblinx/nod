from datetime import UTC, datetime, timedelta

import pytest

from nod.domain import audit, heartbeat


def test_everything_requires_sign_in(client) -> None:
    assert client.get("/api/control").status_code == 401
    assert client.post("/api/control/pause", json={}).status_code == 401
    assert client.get("/api/gate").status_code == 401
    assert client.get("/api/system/status").status_code == 401


def test_starts_unpaused(signed_in) -> None:
    assert signed_in.get("/api/control").json() == {
        "global_pause": False,
        "global_pause_reason": None,
    }


def test_pause_and_resume_are_audited_once(signed_in, db) -> None:
    first = signed_in.post("/api/control/pause", json={"reason": "checking bounces"})
    assert first.json() == {"global_pause": True, "global_pause_reason": "checking bounces"}
    signed_in.post("/api/control/pause", json={})
    assert audit.list_events(db, action="control.global_pause").total == 1
    resumed = signed_in.post("/api/control/resume")
    assert resumed.json() == {"global_pause": False, "global_pause_reason": None}
    [event] = audit.list_events(db, action="control.global_resume").items
    assert event.actor == "user:admin"


def test_pause_without_a_body_works(signed_in) -> None:
    assert signed_in.post("/api/control/pause").json()["global_pause"] is True


def test_pause_needs_the_csrf_token(signed_in) -> None:
    response = signed_in.post("/api/control/pause", json={}, headers={"X-CSRF-Token": "nope"})
    assert response.status_code == 403
    assert signed_in.get("/api/control").json()["global_pause"] is False


def test_gate_lists_six_items_in_order(signed_in) -> None:
    body = signed_in.get("/api/gate").json()
    assert [item["code"] for item in body["items"]] == ["G1", "G2", "G3", "G4", "G5", "G6"]
    assert body["complete"] is False
    assert body["items"][0]["label"].startswith("Provider usage policies read")


@pytest.mark.parametrize("note", [None, "", "   "])
def test_ticking_without_a_note_is_refused(signed_in, note) -> None:
    response = signed_in.put("/api/gate/G4", json={"done": True, "note": note})
    assert response.status_code == 422
    assert response.json()["detail"] == "Add a note saying how this was confirmed."


def test_tick_and_untick(frozen_clock, signed_in, db) -> None:
    ticked = signed_in.put("/api/gate/G4", json={"done": True, "note": "  dig: all pass  "}).json()
    assert ticked["done"] is True
    assert ticked["note"] == "dig: all pass"
    assert datetime.fromisoformat(ticked["done_at"]) == frozen_clock.now()
    [event] = audit.list_events(db, action="gate.checked").items
    assert event.details == {"note": "dig: all pass"}
    unticked = signed_in.put("/api/gate/G4", json={"done": False}).json()
    assert (unticked["done"], unticked["done_at"], unticked["note"]) == (False, None, None)


def test_unknown_gate_item_is_404(signed_in) -> None:
    assert signed_in.put("/api/gate/G9", json={"done": True, "note": "x"}).status_code == 404


def test_gate_is_complete_when_all_six_are_done(signed_in) -> None:
    for code in ["G1", "G2", "G3", "G4", "G5", "G6"]:
        signed_in.put(f"/api/gate/{code}", json={"done": True, "note": "confirmed"})
    assert signed_in.get("/api/gate").json()["complete"] is True


def test_status_reports_a_missing_worker_as_stale(signed_in) -> None:
    assert signed_in.get("/api/system/status").json()["worker"] == {
        "last_tick_at": None,
        "stale": True,
    }


def test_status_staleness_boundary(frozen_clock, signed_in, db) -> None:
    heartbeat.beat(db, "0.1.0")
    db.commit()
    assert signed_in.get("/api/system/status").json()["worker"]["stale"] is False
    frozen_clock.advance(timedelta(minutes=5))
    assert signed_in.get("/api/system/status").json()["worker"]["stale"] is False
    frozen_clock.advance(timedelta(seconds=1))
    body = signed_in.get("/api/system/status").json()
    assert body["worker"]["stale"] is True
    assert body["global_pause"] is False


G3_BLOCKED = (
    "G3 stays closed until NOD_POSTAL_ADDRESS holds the real street and ZIP,"
    " without <placeholders>."
)


def test_g3_cannot_be_ticked_while_the_postal_address_is_a_placeholder_and_can_with_a_real_one(
    signed_in, db
) -> None:
    """The address in the footer is the legal one; G3 stays closed until it is real."""
    body = {"done": True, "note": "address checked"}
    for bad in (None, "", "<street>, Miami, FL <zip>", "[street]"):
        signed_in.app.state.settings = signed_in.app.state.settings.model_copy(
            update={"postal_address": bad}
        )

        refused = signed_in.put("/api/gate/G3", json=body)

        assert refused.status_code == 409
        assert refused.json() == {"detail": G3_BLOCKED}
        items = {item["code"]: item for item in signed_in.get("/api/gate").json()["items"]}
        assert items["G3"]["done"] is False
        assert items["G3"]["note"] is None
    assert audit.list_events(db, action="gate.checked").total == 0
    # The other items are not tied to the address, and unticking G3 is never blocked.
    assert signed_in.put("/api/gate/G4", json=body).status_code == 200

    signed_in.app.state.settings = signed_in.app.state.settings.model_copy(
        update={"postal_address": "100 Main Street, Miami, FL 33101"}
    )
    assert signed_in.put("/api/gate/G3", json=body).status_code == 200
    items = {item["code"]: item for item in signed_in.get("/api/gate").json()["items"]}
    assert items["G3"]["done"] is True
    signed_in.app.state.settings = signed_in.app.state.settings.model_copy(
        update={"postal_address": "<street>"}
    )
    assert signed_in.put("/api/gate/G3", json={"done": False}).status_code == 200


def test_system_jobs_needs_sign_in(client) -> None:
    assert client.get("/api/system/jobs").status_code == 401


def test_system_jobs_lists_every_job_in_order_with_its_last_run(signed_in, db) -> None:
    from nod.db.models.jobs import JobRun
    from nod.worker.jobs import JOB_NAMES

    body = signed_in.get("/api/system/jobs").json()
    assert [row["name"] for row in body] == list(JOB_NAMES)
    assert all(
        row[key] is None
        for row in body
        for key in ("last_started_at", "last_finished_at", "last_ok", "last_error")
    )

    start = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)
    db.add(JobRun(name="inbox", last_started_at=start, last_finished_at=start, last_ok=True))
    db.add(
        JobRun(
            name="send",
            last_started_at=start,
            last_finished_at=start,
            last_ok=False,
            last_error="smtp_down",
        )
    )
    db.commit()
    rows = {row["name"]: row for row in signed_in.get("/api/system/jobs").json()}
    assert rows["inbox"]["last_ok"] is True
    assert rows["inbox"]["last_error"] is None
    assert rows["send"]["last_ok"] is False
    assert rows["send"]["last_error"] == "smtp_down"
    assert rows["take_leads"]["last_ok"] is None

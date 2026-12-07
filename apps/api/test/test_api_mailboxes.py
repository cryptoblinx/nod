from datetime import timedelta
from uuid import uuid4

import pytest
from fixtures.outreach_world import NOW
from fixtures.pipeline import make_mailbox, make_message
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from nod.db.models import AuditEvent, Footer, Mailbox, Reply, SendCounter
from nod.domain import autonomy, control
from nod.domain.legal.footer import render_footer

NEW_MAILBOX = {
    "address": "  Sam@Send.Example.com ",
    "display_name": "Sam Sender",
    "provider": "smtp-test",
}
LOCKED = (
    "Live sending stays locked until G1-G6 are done, or until NOD_TEST_RECIPIENTS names the test"
    " addresses."
)
NO_SENDER = "No live sender is configured yet."
NOT_PUBLIC = (
    "Live sending needs the unsubscribe address (NOD_UNSUBSCRIBE_BASE_URL) on the public host"
    " (NOD_PUBLIC_HOST)."
)
POSTAL_PLACEHOLDER = (
    "Live sending needs the real postal address in NOD_POSTAL_ADDRESS (no <placeholders>)."
)
NO_ASSISTANT_NAME = (
    "Live sending needs your name in NOD_OWNER_NAME and an assistant name for this mailbox in"
    " NOD_ASSISTANT_NAME."
)
PLACEHOLDER_ADDRESS = "<street>, Miami, FL <zip>"
REAL_ADDRESS = "100 Main Street, Miami, FL 33101"
FOOTER = {
    "company": "Example Sender LLC",
    "postal_address": "100 Main Street, Austin, TX 78701",
    "body": "From {company}, {postal_address}. Stop these emails: {unsubscribe_url}",
}


def _audit_count(db, action: str) -> int:
    db.rollback()
    return db.scalar(select(func.count(AuditEvent.id)).where(AuditEvent.action == action))


def _open_the_gate(db) -> None:
    for item in control.list_gate_items(db):
        control.set_gate_item(db, item.code, done=True, note="checked", actor="test")
    db.commit()


def test_live_is_refused_over_a_loopback_unsubscribe_base_even_with_the_gate_open(
    api_world, signed_in, db
) -> None:
    _open_the_gate(db)
    signed_in.app.state.settings = signed_in.app.state.settings.model_copy(
        update={"unsubscribe_base_url": "http://127.0.0.1:8400"}
    )

    response = signed_in.patch(f"/api/mailboxes/{api_world.mailbox.id}", json={"send_mode": "live"})

    assert response.status_code == 409
    assert "unsubscribe address" in response.json()["detail"]
    db.rollback()
    assert db.get(Mailbox, api_world.mailbox.id).send_mode == "dry_run"


def _with(signed_in, settings, **changes) -> None:
    signed_in.app.state.settings = settings.model_copy(update=changes)


def test_live_with_the_gate_open_needs_the_test_list(
    api_world, signed_in, db, settings_microsoft
) -> None:
    """Before G1-G6, live is allowed only to send to the owner's own NOD_TEST_RECIPIENTS."""
    path = f"/api/mailboxes/{api_world.mailbox.id}"
    _with(signed_in, settings_microsoft, test_recipients=())

    empty = signed_in.patch(path, json={"send_mode": "live"})

    assert empty.status_code == 409
    assert empty.json() == {"detail": LOCKED}
    db.rollback()
    assert db.get(Mailbox, api_world.mailbox.id).send_mode == "dry_run"

    _with(signed_in, settings_microsoft, test_recipients=("owner@test.example.com",))
    listed = signed_in.patch(path, json={"send_mode": "live"})

    assert listed.status_code == 200
    assert listed.json()["send_mode"] == "live"


def test_the_test_list_does_not_stand_in_for_a_provider(api_world, signed_in, db) -> None:
    path = f"/api/mailboxes/{api_world.mailbox.id}"
    _with(signed_in, signed_in.app.state.settings, test_recipients=("owner@test.example.com",))

    response = signed_in.patch(path, json={"send_mode": "live"})

    assert response.status_code == 409
    assert response.json() == {"detail": NO_SENDER}


@pytest.mark.parametrize(
    "base",
    [
        "https://panel.example.com",  # the panel's address: the likeliest paste mistake
        "https://other.example.com",
        "https://203.0.113.7",
    ],
)
def test_live_needs_the_unsubscribe_base_on_the_public_host(
    api_world, signed_in, db, settings_microsoft, base
) -> None:
    """A footer link the public cannot open is an illegal mail, so live refuses it."""
    _open_the_gate(db)
    _with(
        signed_in, settings_microsoft, public_host="outreach.example.com", unsubscribe_base_url=base
    )

    response = signed_in.patch(f"/api/mailboxes/{api_world.mailbox.id}", json={"send_mode": "live"})

    assert response.status_code == 409
    assert response.json() == {"detail": NOT_PUBLIC}
    db.rollback()
    assert db.get(Mailbox, api_world.mailbox.id).send_mode == "dry_run"


@pytest.mark.parametrize(
    "base", ["https://outreach.example.com", "https://Outreach.Example.com.:443/"]
)
def test_live_accepts_a_base_on_the_public_host_in_any_spelling(
    api_world, signed_in, db, settings_microsoft, base
) -> None:
    _open_the_gate(db)
    _with(
        signed_in, settings_microsoft, public_host="outreach.example.com", unsubscribe_base_url=base
    )

    response = signed_in.patch(f"/api/mailboxes/{api_world.mailbox.id}", json={"send_mode": "live"})

    assert response.status_code == 200


@pytest.mark.parametrize("address", [None, "", "  ", PLACEHOLDER_ADDRESS, "[street]"])
def test_live_is_refused_with_a_placeholder_postal_address(
    api_world, signed_in, db, settings_microsoft, address
) -> None:
    """No mailbox goes live while the legal address is missing or a marker."""
    _open_the_gate(db)
    _with(signed_in, settings_microsoft, postal_address=address)

    response = signed_in.patch(f"/api/mailboxes/{api_world.mailbox.id}", json={"send_mode": "live"})

    assert response.status_code == 409
    assert response.json() == {"detail": POSTAL_PLACEHOLDER}
    db.rollback()
    assert db.get(Mailbox, api_world.mailbox.id).send_mode == "dry_run"
    assert _audit_count(db, "mailbox.send_mode") == 0

    _with(signed_in, settings_microsoft, postal_address=REAL_ADDRESS)
    assert (
        signed_in.patch(
            f"/api/mailboxes/{api_world.mailbox.id}", json={"send_mode": "live"}
        ).status_code
        == 200
    )


def test_live_is_refused_for_a_mailbox_without_an_assistant_name(
    api_world, signed_in, db, settings_microsoft
) -> None:
    """The name is per mailbox and there is none in code; a pairs-only list leaves the
    unlisted mailbox nameless, and the listed sibling still passes."""
    _open_the_gate(db)
    sibling = make_mailbox(db)
    db.commit()
    _with(signed_in, settings_microsoft, assistant_name=f"{sibling.address}=Sam Reply")

    nameless = signed_in.patch(f"/api/mailboxes/{api_world.mailbox.id}", json={"send_mode": "live"})
    listed = signed_in.patch(f"/api/mailboxes/{sibling.id}", json={"send_mode": "live"})

    assert nameless.status_code == 409
    assert nameless.json() == {"detail": NO_ASSISTANT_NAME}
    assert "Sam Reply" not in nameless.text
    assert listed.status_code == 200
    db.rollback()
    modes = dict(db.execute(select(Mailbox.id, Mailbox.send_mode)).all())
    assert modes == {api_world.mailbox.id: "dry_run", sibling.id: "live"}

    _with(signed_in, settings_microsoft, assistant_name=None)
    assert (
        signed_in.patch(
            f"/api/mailboxes/{api_world.mailbox.id}", json={"send_mode": "live"}
        ).status_code
        == 409
    )


def test_a_placeholder_setting_blocks_live_but_not_an_existing_real_footer(
    api_world, signed_in, db, settings_microsoft
) -> None:
    """The setting only guards what is created or switched from now on; footer version 1 keeps its
    real address and still renders."""
    _open_the_gate(db)
    _with(signed_in, settings_microsoft, postal_address=PLACEHOLDER_ADDRESS)

    live = signed_in.patch(f"/api/mailboxes/{api_world.mailbox.id}", json={"send_mode": "live"})
    db.rollback()
    footer = db.scalars(select(Footer).where(Footer.version == 1)).one()
    text = render_footer(footer, unsubscribe_url="https://outreach.example.com/u/t")
    explicit = signed_in.post("/api/footers", json=FOOTER)

    assert live.status_code == 409
    assert "100 Main Street" in text
    assert explicit.status_code == 201
    assert explicit.json()["postal_address"] == FOOTER["postal_address"]


def test_a_footer_without_an_address_in_the_body_takes_the_configured_one_and_a_placeholder_is_422(
    signed_in, db
) -> None:
    without_address = {key: value for key, value in FOOTER.items() if key != "postal_address"}
    settings = signed_in.app.state.settings

    signed_in.app.state.settings = settings.model_copy(update={"postal_address": REAL_ADDRESS})
    configured = signed_in.post("/api/footers", json=without_address)
    marker_in_body = signed_in.post(
        "/api/footers", json={**FOOTER, "postal_address": PLACEHOLDER_ADDRESS}
    )
    empty_in_body = signed_in.post("/api/footers", json={**FOOTER, "postal_address": ""})
    body_wins = signed_in.post("/api/footers", json=FOOTER)
    for bad in (None, PLACEHOLDER_ADDRESS, "[street]", "  "):
        signed_in.app.state.settings = settings.model_copy(update={"postal_address": bad})
        assert signed_in.post("/api/footers", json=without_address).status_code == 422

    assert configured.status_code == 201
    assert configured.json()["postal_address"] == REAL_ADDRESS
    assert marker_in_body.status_code == 422
    assert empty_in_body.status_code == 422
    assert body_wins.status_code == 201
    assert body_wins.json()["postal_address"] == FOOTER["postal_address"]
    db.rollback()
    assert db.scalar(select(func.count(Footer.id))) == 2


def test_mailboxes_need_sign_in_and_csrf(client, admin_user, api_world) -> None:
    for path in ("/api/mailboxes", "/api/footers"):
        assert client.get(path).status_code == 401
    assert client.post("/api/mailboxes", json=NEW_MAILBOX).status_code == 401
    assert client.patch("/api/mailboxes/1", json={}).status_code == 401
    assert client.post("/api/footers", json=FOOTER).status_code == 401
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"}
    )
    assert login.status_code == 200  # signed in, but no X-CSRF-Token header
    assert client.post("/api/mailboxes", json=NEW_MAILBOX).status_code == 403
    assert client.patch("/api/mailboxes/1", json={"daily_limit": 5}).status_code == 403
    assert client.post("/api/footers", json=FOOTER).status_code == 403
    assert client.get("/api/mailboxes").status_code == 200


def test_live_send_mode_cannot_be_set_through_the_api(api_world, signed_in, db) -> None:
    path = f"/api/mailboxes/{api_world.mailbox.id}"

    closed = signed_in.patch(path, json={"send_mode": "live"})
    _open_the_gate(db)
    open_gate = signed_in.patch(path, json={"send_mode": "live"})

    assert closed.status_code == 409
    assert closed.json() == {"detail": LOCKED}
    assert open_gate.status_code == 409
    assert open_gate.json() == {"detail": NO_SENDER}
    db.rollback()
    assert db.get(Mailbox, api_world.mailbox.id).send_mode == "dry_run"
    assert _audit_count(db, "mailbox.send_mode") == 0
    # A live mailbox can never be created either, and a made-up mode is refused outright.
    created = signed_in.post("/api/mailboxes", json={**NEW_MAILBOX, "send_mode": "live"})
    assert created.status_code == 422
    assert signed_in.patch(path, json={"send_mode": "turbo"}).status_code == 422


def test_send_mode_moves_between_disabled_and_dry_run(api_world, signed_in, db) -> None:
    path = f"/api/mailboxes/{api_world.mailbox.id}"

    off = signed_in.patch(path, json={"send_mode": "disabled"})
    on = signed_in.patch(path, json={"send_mode": "dry_run"})
    same = signed_in.patch(path, json={"send_mode": "dry_run"})

    assert [r.json()["send_mode"] for r in (off, on, same)] == ["disabled", "dry_run", "dry_run"]
    assert _audit_count(db, "mailbox.send_mode") == 2


def test_a_new_mailbox_starts_disabled_or_dry_run_only(signed_in, db) -> None:
    default = signed_in.post("/api/mailboxes", json=NEW_MAILBOX)
    dry = signed_in.post(
        "/api/mailboxes",
        json={**NEW_MAILBOX, "address": "b@other.example.com", "send_mode": "dry_run"},
    )
    live = signed_in.post(
        "/api/mailboxes",
        json={**NEW_MAILBOX, "address": "c@other.example.com", "send_mode": "live"},
    )

    assert default.status_code == dry.status_code == 201
    assert live.status_code == 422
    body = default.json()
    assert (body["address"], body["domain"], body["send_mode"]) == (
        "sam@send.example.com",
        "send.example.com",
        "disabled",
    )
    assert dry.json()["send_mode"] == "dry_run"
    assert (body["daily_limit"], body["spacing_minutes"]) == (30, 5)
    assert body["status"]["cap_today"] == 20  # a mailbox with no ramp start is still ramping
    db.rollback()
    assert db.scalar(select(func.count(Mailbox.id))) == 2
    events = db.scalars(select(AuditEvent).where(AuditEvent.action == "mailbox.created")).all()
    assert len(events) == 2
    assert all("@" not in str(event.details) for event in events)


@pytest.mark.parametrize(
    "changes",
    [
        {"address": "no-at-sign"},
        {"address": "a\x00b@send.example.com"},
        {"address": "sam,ops@send.example.com"},
        {"address": "sam@send.example.com."},
        {"display_name": "Sam\r\nBcc: x@other.example.com"},
        {"display_name": ""},
        {"provider": ""},
        {"timezone": "Mars/Base"},
        {"timezone": ""},
        {"daily_limit": 0},
        {"daily_limit": 100_001},
        {"daily_limit": 31},
        {"spacing_minutes": -1},
        {"send_mode": "a\x00b"},
    ],
)
def test_bad_mailbox_bodies_are_422(signed_in, db, changes) -> None:
    response = signed_in.post("/api/mailboxes", json={**NEW_MAILBOX, **changes})

    assert response.status_code == 422
    db.rollback()
    assert db.scalar(select(func.count(Mailbox.id))) == 0


def test_a_mailbox_address_can_only_be_used_once(api_world, signed_in) -> None:
    response = signed_in.post(
        "/api/mailboxes", json={**NEW_MAILBOX, "address": api_world.mailbox.address.upper()}
    )
    assert response.status_code == 409


def test_patch_changes_only_what_is_sent(api_world, signed_in, db) -> None:
    mailbox = api_world.mailbox
    path = f"/api/mailboxes/{mailbox.id}"

    response = signed_in.patch(
        path, json={"display_name": "Renamed", "daily_limit": 12, "spacing_minutes": 9}
    )

    assert response.status_code == 200
    body = response.json()
    assert (body["display_name"], body["daily_limit"], body["spacing_minutes"]) == (
        "Renamed",
        12,
        9,
    )
    assert (body["address"], body["send_mode"], body["provider"]) == (
        mailbox.address,
        "dry_run",
        "smtp-test",
    )
    db.rollback()
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "mailbox.updated")).one()
    assert event.details == {
        "mailbox_id": mailbox.id,
        "changed": ["daily_limit", "display_name", "spacing_minutes"],
    }
    assert signed_in.patch("/api/mailboxes/999", json={"daily_limit": 5}).status_code == 404
    assert signed_in.patch("/api/mailboxes/999", json={"send_mode": "live"}).status_code == 404
    assert signed_in.patch(path, json={"daily_limit": 0}).status_code == 422
    assert signed_in.patch(path, json={"address": "other@x.example.com"}).status_code == 422
    assert signed_in.patch(path, json={"display_name": "a\x00b"}).status_code == 422


def test_resume_audit_carries_the_previous_reason(api_world, signed_in, db) -> None:
    mailbox = api_world.mailbox
    mailbox.send_status = "paused"
    mailbox.pause_reason = "bounces; send_errors"
    db.commit()

    response = signed_in.patch(f"/api/mailboxes/{mailbox.id}", json={"send_status": "ok"})

    assert response.status_code == 200
    db.rollback()
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "mailbox.resumed")).one()
    assert event.details == {"mailbox_id": mailbox.id, "was": "bounces; send_errors"}
    row = db.scalars(select(Mailbox).where(Mailbox.id == mailbox.id)).one()
    db.refresh(row)
    assert (row.send_status, row.pause_reason, row.resumed_at) == ("ok", None, NOW)


def test_mailbox_status_shows_todays_count_and_the_ramp(api_world, signed_in, frozen_clock) -> None:
    frozen_clock.set(NOW)  # 12:00 in Chicago on 2026-11-03
    ramping = api_world.mailbox
    ramping.ramp_start = NOW.date() - timedelta(days=5)
    ramping.send_status = "paused"
    ramping.pause_reason = "bounce_rate"
    ramped = Mailbox(
        address="old@send.example.com",
        display_name="Old",
        domain="send.example.com",
        provider="smtp-test",
        daily_limit=25,
        ramp_start=NOW.date() - timedelta(days=60),
        send_mode="disabled",
    )
    api_world.db.add(ramped)
    api_world.db.flush()
    yesterday = NOW.date() - timedelta(days=1)
    api_world.db.add_all(
        [
            SendCounter(mailbox_id=ramping.id, local_date=NOW.date(), sent=7),
            SendCounter(mailbox_id=ramping.id, local_date=yesterday, sent=19),
            SendCounter(mailbox_id=ramped.id, local_date=NOW.date(), sent=3),
        ]
    )
    api_world.db.commit()

    body = signed_in.get("/api/mailboxes").json()

    by_id = {row["id"]: row for row in body}
    assert [row["id"] for row in body] == [ramping.id, ramped.id]
    assert by_id[ramping.id]["status"] == {
        "sent_today": 7,
        "cap_today": 20,
        "ramping": True,
        "send_status": "paused",
        "read_status": "ok",
        "pause_reason": "bounce_rate",
        "send_mode": "dry_run",
    }
    assert by_id[ramped.id]["status"] == {
        "sent_today": 3,
        "cap_today": 25,
        "ramping": False,
        "send_status": "ok",
        "read_status": "not_connected",
        "pause_reason": None,
        "send_mode": "disabled",
    }


def test_the_mailbox_day_turns_over_at_its_own_midnight(api_world, signed_in, frozen_clock) -> None:
    # 04:30 UTC on Nov 4 is still Nov 3 in Chicago: yesterday's counter is today's.
    frozen_clock.set(NOW.replace(day=4, hour=4, minute=30))
    api_world.db.add(SendCounter(mailbox_id=api_world.mailbox.id, local_date=NOW.date(), sent=11))
    api_world.db.commit()

    body = signed_in.get("/api/mailboxes").json()

    assert body[0]["status"]["sent_today"] == 11


def test_footers_are_versioned_never_edited(signed_in, db) -> None:
    first = signed_in.post("/api/footers", json=FOOTER)
    second = signed_in.post("/api/footers", json={**FOOTER, "company": "Renamed LLC"})

    assert (first.status_code, second.status_code) == (201, 201)
    assert (first.json()["version"], second.json()["version"]) == (1, 2)
    listed = signed_in.get("/api/footers").json()
    assert [(f["version"], f["company"]) for f in listed] == [
        (2, "Renamed LLC"),
        (1, FOOTER["company"]),
    ]
    assert set(listed[0]) == {
        "version",
        "company",
        "postal_address",
        "body",
        "effective_from",
        "created_at",
    }
    assert listed[1]["body"] == FOOTER["body"]  # version 1 is untouched by version 2
    for method in ("put", "patch", "delete"):
        assert getattr(signed_in, method)("/api/footers/1").status_code in (404, 405)
        assert getattr(signed_in, method)("/api/footers").status_code == 405
    db.rollback()
    assert db.scalar(select(func.count(Footer.id))) == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"body": "From {company}, {postal_address}."},
        {"body": "From {company}. Stop: {unsubscribe_url}"},
        {"body": "{postal_address} Stop: {unsubscribe_url}"},
        {"postal_address": "   "},
        {"company": ""},
        {"body": "x{company}{postal_address}{unsubscribe_url}\x00"},
    ],
)
def test_a_footer_needs_its_placeholders_and_an_address(signed_in, db, changes) -> None:
    response = signed_in.post("/api/footers", json={**FOOTER, **changes})

    assert response.status_code == 422
    db.rollback()
    assert db.scalar(select(func.count(Footer.id))) == 0


def test_a_new_footer_applies_from_now(api_world, signed_in, db, frozen_clock) -> None:
    frozen_clock.set(NOW + timedelta(hours=1))

    response = signed_in.post("/api/footers", json=FOOTER)

    assert response.json()["version"] == 2  # the world already has version 1
    db.rollback()
    stored = db.scalars(select(Footer).where(Footer.version == 2)).one()
    assert stored.effective_from == NOW + timedelta(hours=1)


def test_the_daily_limit_is_at_most_30(api_world, signed_in, db) -> None:
    path = f"/api/mailboxes/{api_world.mailbox.id}"

    assert signed_in.patch(path, json={"daily_limit": 31}).status_code == 422
    assert signed_in.patch(path, json={"daily_limit": 30}).json()["daily_limit"] == 30
    created = signed_in.post(
        "/api/mailboxes",
        json={**NEW_MAILBOX, "address": "max@send.example.com", "daily_limit": 30},
    )
    assert created.status_code == 201


def test_the_database_refuses_a_limit_over_30(api_world, db) -> None:

    with pytest.raises(IntegrityError):
        db.execute(
            text("UPDATE outreach.mailboxes SET daily_limit = 31 WHERE id = :id"),
            {"id": api_world.mailbox.id},
        )
    db.rollback()


def _pause(api_world, reason: str = "send_errors") -> Mailbox:
    mailbox = api_world.mailbox
    mailbox.send_status = "paused"
    mailbox.pause_reason = reason
    mailbox.consecutive_send_errors = 3
    api_world.db.commit()
    return mailbox


def test_a_paused_mailbox_is_resumed_by_setting_it_back_to_ok(api_world, signed_in, db) -> None:
    mailbox = _pause(api_world)
    autonomy.demote(
        db,
        autonomy.SEND_ACTION,
        autonomy.DemotionCause.REPEATED_SEND_ERRORS,
        actor="system",
        now=NOW,
    )
    db.commit()
    level_before = autonomy.current(db, autonomy.SEND_ACTION).level

    response = signed_in.patch(f"/api/mailboxes/{mailbox.id}", json={"send_status": "ok"})

    assert response.status_code == 200
    status = response.json()["status"]
    assert (status["send_status"], status["pause_reason"]) == ("ok", None)
    db.rollback()
    stored = db.get(Mailbox, mailbox.id)
    db.refresh(stored)
    assert stored.consecutive_send_errors == 0
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "mailbox.resumed")).one()
    assert (event.actor, event.details) == (
        "user:admin",
        {"mailbox_id": mailbox.id, "was": "send_errors"},
    )
    assert autonomy.current(db, autonomy.SEND_ACTION).level == level_before  # not re-promoted


def test_resuming_a_mailbox_that_is_ok_changes_nothing(api_world, signed_in, db) -> None:
    path = f"/api/mailboxes/{api_world.mailbox.id}"

    assert signed_in.patch(path, json={"send_status": "ok"}).status_code == 200
    assert _audit_count(db, "mailbox.resumed") == 0


@pytest.mark.parametrize("status", ["paused", "error", "", "OK"])
def test_the_api_never_pauses_a_mailbox(api_world, signed_in, db, status) -> None:
    mailbox = _pause(api_world)
    path = f"/api/mailboxes/{mailbox.id}"

    assert signed_in.patch(path, json={"send_status": status}).status_code == 422
    db.rollback()
    assert db.get(Mailbox, mailbox.id).send_status == "paused"


def test_resuming_needs_csrf(client, admin_user, api_world) -> None:
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"}
    )
    assert login.status_code == 200
    response = client.patch(f"/api/mailboxes/{api_world.mailbox.id}", json={"send_status": "ok"})
    assert response.status_code == 403


def _uncertain(api_world, **fields):
    fields.setdefault("updated_at", NOW - timedelta(minutes=3))
    return api_world.message(status="uncertain", approved_by="owner", **fields)


def _lead_state(api_world, message) -> str:
    api_world.db.rollback()
    return api_world.db.execute(
        text("SELECT status FROM outreach.leads WHERE id = :id"),
        {"id": api_world.contact_of(message).lead_id},
    ).scalar_one()


def test_confirm_sent_and_not_sent_are_audited_and_exclusive(api_world, signed_in, db) -> None:
    confirmed = _uncertain(api_world)
    refused = _uncertain(api_world)
    assert _lead_state(api_world, confirmed) == "qualified"

    first = signed_in.post(f"/api/messages/{confirmed.id}/confirm-sent")

    assert first.status_code == 200
    assert (first.json()["status"], first.json()["kind"]) == ("sent", "cold")
    stored = api_world.stored(confirmed)
    assert (stored.status, stored.sent_at) == ("sent", NOW)
    assert _lead_state(api_world, confirmed) == "contacted"
    db.rollback()
    event = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "message.confirmed_sent")
    ).one()
    assert (event.actor, event.details) == ("user:admin", {"message_id": confirmed.id})
    # Exclusive: a settled message cannot be settled again, either way.
    assert signed_in.post(f"/api/messages/{confirmed.id}/confirm-sent").status_code == 409
    assert signed_in.post(f"/api/messages/{confirmed.id}/not-sent").status_code == 409

    second = signed_in.post(f"/api/messages/{refused.id}/not-sent")

    assert second.status_code == 200
    stored = api_world.stored(refused)
    assert (stored.status, stored.approved_by, stored.approved_at, stored.approved_hash) == (
        "in_review",
        None,
        None,
        None,
    )
    assert (stored.message_id_smtp, stored.scheduled_for, stored.sent_at) == (None, None, None)
    assert _lead_state(api_world, refused) == "qualified"
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "message.not_sent")).one()
    assert (event.actor, event.details) == ("user:admin", {"message_id": refused.id})
    assert signed_in.post(f"/api/messages/{refused.id}/confirm-sent").status_code == 409
    assert signed_in.post(f"/api/messages/{refused.id}/not-sent").status_code == 409
    assert _audit_count(db, "message.confirmed_sent") == 1
    assert _audit_count(db, "message.not_sent") == 1


def test_a_message_that_is_not_uncertain_is_409_and_unchanged(api_world, signed_in, db) -> None:
    waiting = api_world.message(status="scheduled", approved_by="owner")

    assert signed_in.post(f"/api/messages/{waiting.id}/confirm-sent").status_code == 409
    assert signed_in.post(f"/api/messages/{waiting.id}/not-sent").status_code == 409
    assert api_world.stored(waiting).status == "scheduled"
    assert _audit_count(db, "message.confirmed_sent") + _audit_count(db, "message.not_sent") == 0


def test_not_sent_refunds_the_day_counter(api_world, signed_in, db) -> None:
    other_day = NOW.date() - timedelta(days=1)
    db.add_all(
        [
            SendCounter(mailbox_id=api_world.mailbox.id, local_date=NOW.date(), sent=5),
            SendCounter(mailbox_id=api_world.mailbox.id, local_date=other_day, sent=9),
        ]
    )
    db.commit()
    message = _uncertain(api_world)

    assert signed_in.post(f"/api/messages/{message.id}/not-sent").status_code == 200

    db.rollback()
    counts = dict(db.execute(select(SendCounter.local_date, SendCounter.sent)).all())
    assert counts == {NOW.date(): 4, other_day: 9}


def test_not_sent_refunds_the_mailbox_local_day_not_the_utc_day(api_world, signed_in, db) -> None:
    # 02:00 UTC on Nov 4 is still Nov 3 in Chicago: the day the claim counted on.
    late = NOW.replace(day=4, hour=2)
    db.add(SendCounter(mailbox_id=api_world.mailbox.id, local_date=NOW.date(), sent=2))
    db.commit()
    message = _uncertain(api_world, updated_at=late)

    assert signed_in.post(f"/api/messages/{message.id}/not-sent").status_code == 200

    db.rollback()
    assert db.scalar(select(SendCounter.sent)) == 1


def _answer(api_world, status: str = "uncertain"):
    """An agent answer (`reply`) to a reply, and that reply."""
    cold = api_world.message(status="sent", approved_by="owner")
    contact = api_world.contact_of(cold)
    reply = Reply(
        message_id=cold.id,
        contact_id=contact.id,
        message_id_smtp=f"<{uuid4().hex}@brandco.example.com>",
        received_at=NOW - timedelta(hours=1),
        classification="interested",
        body="Tell me more.",
    )
    api_world.db.add(reply)
    api_world.db.flush()
    answer = make_message(
        api_world.db,
        contact=contact,
        kind="reply",
        status="in_review",
        footer=api_world.footer,
        approved_by="owner",
    )
    answer.status = status
    answer.in_reply_to = reply.message_id_smtp
    answer.updated_at = NOW - timedelta(minutes=3)
    api_world.db.commit()
    return answer, reply


def test_confirming_an_answer_marks_its_reply_attended_by_the_agent(
    api_world, signed_in, db
) -> None:
    answer, reply = _answer(api_world)
    lead_before = _lead_state(api_world, answer)

    assert signed_in.post(f"/api/messages/{answer.id}/confirm-sent").status_code == 200

    db.rollback()
    stored = db.get(Reply, reply.id)
    db.refresh(stored)
    assert (stored.handled_by, stored.handled_at) == ("agent", NOW)
    assert _lead_state(api_world, answer) == lead_before  # an answer never moves the lead


def test_an_answer_that_was_not_sent_gives_no_counter_back(api_world, signed_in, db) -> None:
    answer, _reply = _answer(api_world)
    db.add(SendCounter(mailbox_id=api_world.mailbox.id, local_date=NOW.date(), sent=5))
    db.commit()

    assert signed_in.post(f"/api/messages/{answer.id}/not-sent").status_code == 200

    db.rollback()
    assert db.scalar(select(SendCounter.sent)) == 5
    assert api_world.stored(answer).status == "in_review"


def test_settling_needs_sign_in_and_csrf(client, admin_user, api_world) -> None:
    message = _uncertain(api_world)
    for verb in ("confirm-sent", "not-sent"):
        assert client.post(f"/api/messages/{message.id}/{verb}").status_code == 401
    assert client.get(f"/api/mailboxes/{api_world.mailbox.id}/uncertain").status_code == 401
    client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"})
    for verb in ("confirm-sent", "not-sent"):
        assert client.post(f"/api/messages/{message.id}/{verb}").status_code == 403
    assert api_world.stored(message).status == "uncertain"
    assert client.get(f"/api/mailboxes/{api_world.mailbox.id}/uncertain").status_code == 200


@pytest.mark.parametrize("verb", ["confirm-sent", "not-sent"])
def test_settling_an_unknown_or_bad_id(signed_in, verb) -> None:
    assert signed_in.post(f"/api/messages/999999/{verb}").status_code == 404
    assert signed_in.post(f"/api/messages/0/{verb}").status_code == 422
    assert signed_in.post(f"/api/messages/abc/{verb}").status_code == 422


def test_the_uncertain_list_shows_this_mailbox_without_bodies_or_addresses(
    api_world, signed_in, db
) -> None:
    mine = _uncertain(api_world)
    answer, _reply = _answer(api_world)
    api_world.message(status="scheduled", approved_by="owner")
    elsewhere = Mailbox(
        address="other@send.example.com",
        display_name="Other",
        domain="send.example.com",
        provider="smtp-test",
        send_mode="dry_run",
    )
    db.add(elsewhere)
    db.flush()
    foreign = _uncertain(api_world)
    foreign.mailbox_id = elsewhere.id
    db.commit()

    response = signed_in.get(f"/api/mailboxes/{api_world.mailbox.id}/uncertain")

    assert response.status_code == 200
    body = response.json()
    assert [row["id"] for row in body] == [mine.id, answer.id]
    row = body[0]
    assert set(row) == {
        "id",
        "contact_name",
        "company",
        "subject",
        "scheduled_for",
        "updated_at",
        "kind",
    }
    assert (row["kind"], row["subject"]) == ("cold", mine.subject)
    assert row["company"].startswith("Brandco")
    assert body[1]["kind"] == "reply"
    assert "owner" not in response.text  # the contacts' addresses are owner<n>@...
    assert [r["id"] for r in signed_in.get(f"/api/mailboxes/{elsewhere.id}/uncertain").json()] == [
        foreign.id
    ]
    assert signed_in.get("/api/mailboxes/999999/uncertain").status_code == 404


def test_the_mailbox_shows_its_provider_and_reader_progress_without_cursors(
    api_world, signed_in, db
) -> None:
    [before] = signed_in.get("/api/mailboxes").json()
    assert (before["last_read_at"], before["reads_sent_folder"]) == (None, False)

    api_world.mailbox.read_cursor = "secret-cursor-value"
    api_world.mailbox.read_cursor_at = NOW
    api_world.mailbox.sent_cursor = "secret-sent-cursor"
    db.commit()
    response = signed_in.get("/api/mailboxes")

    [after] = response.json()
    assert after["provider"] == api_world.mailbox.provider
    assert (after["last_read_at"], after["reads_sent_folder"]) == (
        NOW.isoformat().replace("+00:00", "Z"),
        True,
    )
    assert "secret" not in response.text


def test_the_resume_route_resumes_a_paused_mailbox_and_audits_it(api_world, signed_in, db) -> None:
    mailbox = _pause(api_world)

    response = signed_in.post(f"/api/mailboxes/{mailbox.id}/resume")

    assert response.status_code == 200
    assert response.json()["status"]["send_status"] == "ok"
    db.rollback()
    stored = db.get(Mailbox, mailbox.id)
    db.refresh(stored)
    assert (stored.send_status, stored.pause_reason, stored.consecutive_send_errors) == (
        "ok",
        None,
        0,
    )
    event = db.scalars(select(AuditEvent).where(AuditEvent.action == "mailbox.resumed")).one()
    assert (event.actor, event.details) == (
        "user:admin",
        {"mailbox_id": mailbox.id, "was": "send_errors"},
    )


def test_resuming_a_mailbox_that_is_ok_with_the_route_audits_nothing(
    api_world, signed_in, db
) -> None:
    assert signed_in.post(f"/api/mailboxes/{api_world.mailbox.id}/resume").status_code == 200
    assert _audit_count(db, "mailbox.resumed") == 0


def test_the_resume_route_404s_on_an_unknown_mailbox(signed_in) -> None:
    assert signed_in.post("/api/mailboxes/99999/resume").status_code == 404


def test_the_resume_route_needs_sign_in_and_csrf(client, admin_user, api_world) -> None:
    path = f"/api/mailboxes/{api_world.mailbox.id}/resume"
    assert client.post(path).status_code == 401
    client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-battery"})
    assert client.post(path).status_code == 403


def test_live_is_refused_while_the_owner_has_no_name(
    api_world, signed_in, db, settings_microsoft
) -> None:
    """The reply agent presents itself with the owner's name: without one no mailbox goes live."""
    _open_the_gate(db)
    db.commit()
    _with(signed_in, settings_microsoft, owner_name=None)

    refused = signed_in.patch(f"/api/mailboxes/{api_world.mailbox.id}", json={"send_mode": "live"})

    assert refused.status_code == 409
    assert refused.json() == {"detail": NO_ASSISTANT_NAME}
    db.rollback()
    assert db.get(Mailbox, api_world.mailbox.id).send_mode == "dry_run"

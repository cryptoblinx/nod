from datetime import UTC, datetime, timedelta

import pytest

from nod.domain import audit


def test_record_then_list_newest_first(db, frozen_clock) -> None:
    audit.record(db, actor="cli", action="admin.created", entity="user", entity_id=1)
    frozen_clock.advance(timedelta(minutes=1))
    audit.record(db, actor="user:admin", action="auth.login", details={"via": "password"})
    db.commit()
    page = audit.list_events(db)
    assert page.total == 2
    assert [e.action for e in page.items] == ["auth.login", "admin.created"]
    assert page.items[0].at == datetime(2026, 10, 9, 12, 1, tzinfo=UTC)
    assert page.items[0].details == {"via": "password"}
    assert page.items[1].entity_id == "1"


def test_record_does_not_commit(db) -> None:
    audit.record(db, actor="cli", action="admin.created")
    db.rollback()
    assert audit.list_events(db).total == 0


def test_filter_by_action_and_actor(db) -> None:
    audit.record(db, actor="user:admin", action="auth.login")
    audit.record(db, actor="anonymous", action="auth.login_failed")
    db.commit()
    assert [e.actor for e in audit.list_events(db, action="auth.login_failed").items] == [
        "anonymous"
    ]
    assert audit.list_events(db, actor="user:admin").total == 1


def test_limit_is_clamped(db) -> None:
    for _ in range(3):
        audit.record(db, actor="cli", action="probe")
    db.commit()
    assert audit.list_events(db, limit=0).limit == 1
    assert len(audit.list_events(db, limit=0).items) == 1
    assert audit.list_events(db, limit=10_000).limit == audit.MAX_PAGE_SIZE
    assert audit.list_events(db, offset=-5).offset == 0


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "Token",
        "body",
        "csrf_token",
        "SECRET",
        "new_password",
        "password_hash",
        "reset_token",
        "access_token",
        "api_key",
        "Authorization",
        "cookie",
        "email_body",
        "passwd",
        "db_pwd",
        "apikey",
    ],
)
def test_secret_shaped_detail_keys_are_refused(db, key: str) -> None:
    with pytest.raises(ValueError, match="must not contain"):
        audit.record(db, actor="cli", action="probe", details={key: "x"})


@pytest.mark.parametrize(
    "details",
    [{"meta": {"password": "x"}}, {"items": [{"token": "x"}]}],
    ids=["nested-dict", "list-of-dicts"],
)
def test_secret_shaped_keys_are_refused_at_any_depth(db, details: dict) -> None:
    with pytest.raises(ValueError, match="must not contain"):
        audit.record(db, actor="cli", action="probe", details=details)


def test_refusal_names_the_keys_but_never_their_values(db) -> None:
    with pytest.raises(ValueError, match="must not contain") as raised:
        audit.record(
            db, actor="cli", action="probe", details={"meta": {"password": "hunter2-value"}}
        )
    assert "password" in str(raised.value)
    assert "hunter2-value" not in str(raised.value)


def test_ordinary_detail_keys_are_accepted(db) -> None:
    details = {
        "reason": "ok",
        "count": 3,
        "note": "dig: all pass",
        "via": "password",
        "batch": [{"reason": "ok"}],
    }
    event = audit.record(db, actor="cli", action="probe", details=details)
    assert event.details == details


@pytest.mark.parametrize("key", ["body", "subject", "body", "email_contacto"])
def test_audit_refuses_lead_shaped_keys(db, key: str) -> None:
    with pytest.raises(ValueError, match=key):
        audit.record(db, actor="test", action="probe", details={key: "x"})

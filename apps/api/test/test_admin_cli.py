from datetime import timedelta

from sqlalchemy import func, select

from nod.cli import main
from nod.db.models.auth import User, UserSession
from nod.domain import audit
from nod.domain.auth import users
from nod.domain.auth.passwords import verify_password

PASSWORD = "correct-horse-battery"


def _create(monkeypatch, *extra: str, password: str = PASSWORD) -> int:
    monkeypatch.setenv("NOD_TEST_ADMIN_PASSWORD", password)
    return main(["create-admin", "--password-env", "NOD_TEST_ADMIN_PASSWORD", *extra])


def test_create_admin(cli_env, monkeypatch, db) -> None:
    assert _create(monkeypatch) == 0
    user = db.scalar(select(User))
    assert user.username == "admin"
    assert verify_password(user.password_hash, PASSWORD)
    [event] = audit.list_events(db, action="admin.created").items
    assert event.actor == "cli"


def test_second_admin_is_refused(cli_env, monkeypatch, db) -> None:
    assert _create(monkeypatch) == 0
    assert _create(monkeypatch, "--username", "other") == 1
    assert db.scalar(select(func.count()).select_from(User)) == 1


def test_short_password_is_refused(cli_env, monkeypatch, db) -> None:
    assert _create(monkeypatch, password="short") == 1
    assert db.scalar(select(func.count()).select_from(User)) == 0


def test_invalid_username_is_refused(cli_env, monkeypatch, db) -> None:
    assert _create(monkeypatch, "--username", "Bad Name!") == 1


def test_reset_changes_password_and_ends_sessions(cli_env, monkeypatch, db, frozen_clock) -> None:
    assert _create(monkeypatch) == 0
    user = db.scalar(select(User))
    now = frozen_clock.now()
    db.add(
        UserSession(
            user_id=user.id,
            token_hash="a" * 64,
            csrf_token="c" * 43,
            created_at=now,
            last_seen_at=now + timedelta(seconds=1),
        )
    )
    db.commit()
    assert _create(monkeypatch, "--reset", password="a-brand-new-password") == 0
    db.expire_all()
    user = db.scalar(select(User))
    assert verify_password(user.password_hash, "a-brand-new-password")
    assert not verify_password(user.password_hash, PASSWORD)
    assert db.scalar(select(func.count()).select_from(UserSession)) == 0
    assert audit.list_events(db, action="admin.password_reset").total == 1


def test_reset_creates_the_admin_when_missing(cli_env, monkeypatch, db) -> None:
    assert _create(monkeypatch, "--reset") == 0
    assert db.scalar(select(func.count()).select_from(User)) == 1


def test_admin_exists_exit_codes(cli_env, monkeypatch) -> None:
    assert main(["admin-exists"]) == 3
    assert _create(monkeypatch) == 0
    assert main(["admin-exists"]) == 0


def test_conflicting_insert_is_reported_without_details(cli_env, monkeypatch, capsys) -> None:
    assert _create(monkeypatch) == 0
    # Simulates a race the count check missed: the unique username still refuses the insert.
    monkeypatch.setattr(users, "admin_exists", lambda _db: False)
    assert _create(monkeypatch) == 1
    err = capsys.readouterr().err
    assert err == (
        "error: Could not create the admin account: it conflicts with an existing account.\n"
    )
    assert PASSWORD not in err

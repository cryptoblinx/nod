from datetime import timedelta

from fixtures.auth import ADMIN_PASSWORD

from nod.domain import audit

RIGHT = {"username": "admin", "password": ADMIN_PASSWORD}
WRONG = {"username": "admin", "password": "not-the-password"}


def test_login_sets_a_strict_httponly_secure_cookie(client, admin_user, db) -> None:
    response = client.post("/api/auth/login", json=RIGHT)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith("nod_session=")
    for flag in ("httponly", "secure", "samesite=strict", "path=/"):
        assert flag in cookie
    body = response.json()
    assert body["username"] == "admin"
    assert len(body["csrf_token"]) >= 32
    assert audit.list_events(db, action="auth.login").total == 1


def test_wrong_password_is_401_and_audited_without_the_typed_username(client, admin_user, db):
    response = client.post("/api/auth/login", json=WRONG)
    assert response.status_code == 401
    assert response.json()["detail"] == "Wrong username or password."
    [event] = audit.list_events(db, action="auth.login_failed").items
    assert "username" not in event.details
    assert event.actor == "anonymous"


def test_unknown_user_gets_the_same_answer(client, admin_user) -> None:
    response = client.post(
        "/api/auth/login", json={"username": "ghost", "password": "whatever-1234"}
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "Wrong username or password."


def test_sixth_attempt_in_a_minute_is_refused_even_with_the_right_password(
    client, admin_user, frozen_clock
) -> None:
    for _ in range(5):
        client.post("/api/auth/login", json=WRONG)
    blocked = client.post("/api/auth/login", json=RIGHT)
    assert blocked.status_code == 429
    assert "Wait a minute" in blocked.json()["detail"]
    frozen_clock.advance(timedelta(seconds=60))
    assert client.post("/api/auth/login", json=RIGHT).status_code == 200


def test_me_requires_a_session(client) -> None:
    assert client.get("/api/auth/me").status_code == 401


def test_me_returns_user_and_csrf(signed_in) -> None:
    body = signed_in.get("/api/auth/me").json()
    assert body["username"] == "admin"
    assert body["csrf_token"] == signed_in.headers["X-CSRF-Token"]


def test_logout_requires_the_csrf_token(signed_in) -> None:
    response = signed_in.post("/api/auth/logout", headers={"X-CSRF-Token": "wrong"})
    assert response.status_code == 403
    assert signed_in.get("/api/auth/me").status_code == 200


def test_logout_revokes_the_session_server_side(signed_in, db) -> None:
    token = signed_in.cookies.get("nod_session")
    assert signed_in.post("/api/auth/logout").status_code == 204
    replay = signed_in.get("/api/auth/me", headers={"Cookie": f"nod_session={token}"})
    assert replay.status_code == 401
    assert audit.list_events(db, action="auth.logout").total == 1


def test_idle_session_expires_after_12_hours(frozen_clock, signed_in) -> None:
    # frozen_clock is requested first so the sign-in is stamped with frozen time, not real time.
    frozen_clock.advance(timedelta(hours=11, minutes=59))
    assert signed_in.get("/api/auth/me").status_code == 200  # this touch restarts the idle window
    frozen_clock.advance(timedelta(hours=11, minutes=59))
    # Alive 23:58 after sign-in only if the previous touch was committed.
    assert signed_in.get("/api/auth/me").status_code == 200
    frozen_clock.advance(timedelta(hours=12, minutes=1))
    assert signed_in.get("/api/auth/me").status_code == 401


def test_health_needs_no_login(client) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"

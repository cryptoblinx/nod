import pytest
from fastapi.testclient import TestClient
from fixtures.outreach_world import NOW
from sqlalchemy import event, func, select

from nod.api.app import create_app
from nod.api.public_host import host_of
from nod.db.engine import make_session_factory
from nod.db.models import AuditEvent, Outcome, Suppression
from nod.domain.sending.send import send_due

VALID_PAGE = "You have been unsubscribed. You will not receive more emails from us."
INVALID_PAGE = "This link is not valid."


def _rows(db) -> dict[str, int]:
    db.rollback()
    return {
        "suppression": db.scalar(select(func.count(Suppression.id))),
        "outcome": db.scalar(select(func.count(Outcome.id))),
        "audit": db.scalar(select(func.count(AuditEvent.id))),
    }


def test_unsubscribe_one_click_suppresses_and_confirms(client, api_world, db) -> None:
    message = api_world.message(status="sent", approved_by="owner")
    contact = api_world.contact_of(message)

    response = client.post(f"/u/{contact.unsubscribe_token}")

    assert response.status_code == 200
    assert VALID_PAGE in response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("text/html")
    for secret in (contact.email, contact.name, contact.unsubscribe_token):
        assert secret not in response.text
    db.rollback()
    suppressed = {(row.kind, row.value) for row in db.scalars(select(Suppression))}
    assert suppressed == {
        ("email", contact.email),
        ("domain", contact.email.rpartition("@")[2]),
    }
    db.refresh(contact)
    assert (contact.sequence_stopped_at, contact.stop_reason) == (NOW, "unsubscribed")
    [outcome] = db.scalars(select(Outcome)).all()
    assert (outcome.message_id, outcome.kind, outcome.actor) == (
        message.id,
        "unsubscribe",
        "unsubscribe",
    )
    [event_row] = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "contact.unsubscribed")
    ).all()
    assert event_row.details == {"contact_id": contact.id}
    assert event_row.entity_id == str(contact.id)


def test_unsubscribe_twice_is_idempotent_and_a_bad_token_reveals_nothing(
    client, api_world, db
) -> None:
    message = api_world.message(status="sent", approved_by="owner")
    token = api_world.contact_of(message).unsubscribe_token

    assert client.post(f"/u/{token}").status_code == 200
    first = _rows(db)
    assert client.post(f"/u/{token}").status_code == 200
    assert client.post(f"/u/{token}", data={"List-Unsubscribe": "One-Click"}).status_code == 200
    assert _rows(db) == first

    altered = token[:-1] + ("A" if token[-1] != "A" else "B")
    unknown = client.get(f"/u/{altered}")
    assert unknown.status_code == 404
    assert INVALID_PAGE in unknown.text
    assert unknown.headers["cache-control"] == "no-store"
    assert token not in unknown.text
    assert _rows(db) == first


@pytest.mark.parametrize("token", ["x", "A" * 42, "A" * 44, "A" * 42 + "!", "..%2Fx", "%00" * 20])
def test_a_token_of_the_wrong_shape_never_reaches_the_database(client, token) -> None:
    queries: list[str] = []
    bind = client.app.state.session_factory.kw["bind"]

    def record(conn, cursor, statement, *_args) -> None:
        queries.append(statement)

    event.listen(bind, "before_cursor_execute", record)
    try:
        for send in (client.get, client.post):
            response = send(f"/u/{token}")
            assert response.status_code != 200
    finally:
        event.remove(bind, "before_cursor_execute", record)
    assert queries == []


def test_a_path_that_climbs_out_never_unsubscribes_anyone(client, api_world, db) -> None:
    api_world.message(status="sent", approved_by="owner")
    before = _rows(db)

    response = client.get("/u/../x")

    assert response.status_code != 200
    assert _rows(db) == before


def test_wrong_shape_page_is_the_invalid_page(client) -> None:
    response = client.get("/u/not-a-token")
    assert response.status_code == 404
    assert INVALID_PAGE in response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("text/html")


def test_post_one_click_unsubscribe_works_without_csrf(client, api_world, db) -> None:
    message = api_world.message(status="sent", approved_by="owner")
    contact = api_world.contact_of(message)
    assert "X-CSRF-Token" not in client.headers

    response = client.post(
        f"/u/{contact.unsubscribe_token}", data={"List-Unsubscribe": "One-Click"}
    )

    assert response.status_code == 200
    assert VALID_PAGE in response.text
    db.rollback()
    assert db.scalar(select(func.count(Suppression.id))) == 2


def test_the_unsubscribe_pages_are_not_cached_or_leaky(client, api_world) -> None:
    message = api_world.message(status="sent", approved_by="owner")
    token = api_world.contact_of(message).unsubscribe_token
    page = client.get(f"/u/{token}")
    assert "nod_session" not in page.headers.get("set-cookie", "")
    assert page.headers["x-content-type-options"] == "nosniff"


def test_an_unsubscribed_contact_with_nothing_sent_still_stops(client, api_world, db) -> None:
    message = api_world.message(status="scheduled", approved_by="owner")
    contact = api_world.contact_of(message)

    assert client.post(f"/u/{contact.unsubscribe_token}").status_code == 200

    db.rollback()
    assert db.scalar(select(func.count(Outcome.id))) == 0  # nothing was sent yet
    db.refresh(contact)
    assert contact.stop_reason == "unsubscribed"


def _unsubscribe_and_tick(client, api_world, engine, app_settings, tmp_path, *, resume: bool):
    message = api_world.message(status="scheduled", approved_by="owner")
    contact = api_world.contact_of(message)
    assert client.post(f"/u/{contact.unsubscribe_token}").status_code == 200
    if resume:  # undo the sequence stop: only the suppression list stands in the way now
        api_world.db.rollback()
        contact.sequence_stopped_at = None
        contact.stop_reason = None
        api_world.db.commit()
    settings = app_settings.model_copy(update={"dryrun_outbox": tmp_path / "outbox"})
    counts = send_due(make_session_factory(engine), settings=settings)
    return api_world.stored(message), counts


def test_an_unsubscribed_contact_is_refused_at_the_next_send(
    client, api_world, engine, app_settings, tmp_path
) -> None:
    row, counts = _unsubscribe_and_tick(
        client, api_world, engine, app_settings, tmp_path, resume=False
    )

    assert row.status == "discarded"
    assert counts["sent"] == 0
    assert counts["discarded"] == 1
    assert list((tmp_path / "outbox").glob("*.eml")) == []


def test_the_suppression_alone_refuses_the_next_send(
    client, api_world, engine, app_settings, tmp_path
) -> None:
    row, counts = _unsubscribe_and_tick(
        client, api_world, engine, app_settings, tmp_path, resume=True
    )

    assert (row.status, row.reason) == ("discarded", "suppressed")
    assert counts["sent"] == 0
    assert list((tmp_path / "outbox").glob("*.eml")) == []


# --- A GET changes nothing, the POST unsubscribes -----------------------------------

CONFIRM_SENTENCE = "Confirm that you no longer want to receive emails from us."
ONE_CLICK = {"data": {"List-Unsubscribe": "One-Click"}}
FORM_POST = {"data": {}}
EMPTY_POST: dict = {}


def _sent_contact(api_world):
    return api_world.contact_of(api_world.message(status="sent", approved_by="owner"))


def test_get_shows_a_confirm_button_and_changes_nothing(client, api_world, db) -> None:
    contact = _sent_contact(api_world)
    before = _rows(db)

    response = client.get(f"/u/{contact.unsubscribe_token}")

    assert response.status_code == 200
    assert CONFIRM_SENTENCE in response.text
    assert VALID_PAGE not in response.text
    assert f'<form method="post" action="/u/{contact.unsubscribe_token}">' in response.text
    assert response.text.count("<button") == 1
    assert ">Unsubscribe</button>" in response.text
    assert response.headers["cache-control"] == "no-store"
    assert 'name="robots" content="noindex"' in response.text
    assert "form-action 'self'" in response.headers["content-security-policy"]
    for secret in (contact.email, contact.name):
        assert secret not in response.text
    assert _rows(db) == before
    assert (before["suppression"], before["outcome"]) == (0, 0)
    db.refresh(contact)
    assert (contact.sequence_stopped_at, contact.stop_reason) == (None, None)


def test_get_repeated_by_a_scanner_unsubscribes_nobody(client, api_world, db) -> None:
    contact = _sent_contact(api_world)
    before = _rows(db)

    for _ in range(5):  # a mail scanner prefetches the link, often several times
        assert client.get(f"/u/{contact.unsubscribe_token}").status_code == 200
        assert client.head(f"/u/{contact.unsubscribe_token}").status_code == 405

    assert _rows(db) == before
    db.refresh(contact)
    assert contact.stop_reason is None
    assert (
        db.scalar(
            select(func.count(AuditEvent.id)).where(AuditEvent.action == "contact.unsubscribed")
        )
        == 0
    )


@pytest.mark.parametrize(
    "body", [EMPTY_POST, FORM_POST, ONE_CLICK], ids=["empty", "form", "rfc8058"]
)
def test_post_from_the_page_and_one_click_post_both_unsubscribe_once(
    client, api_world, db, body
) -> None:
    contact = _sent_contact(api_world)
    path = f"/u/{contact.unsubscribe_token}"

    first = client.post(path, **body)
    after_first = _rows(db)
    again = client.post(path, **ONE_CLICK)
    third = client.post(path)

    for response in (first, again, third):
        assert response.status_code == 200
        assert VALID_PAGE in response.text
        assert response.headers["cache-control"] == "no-store"
    assert after_first["suppression"] == 2
    assert after_first["outcome"] == 1
    assert _rows(db) == after_first
    db.refresh(contact)
    assert (contact.sequence_stopped_at, contact.stop_reason) == (NOW, "unsubscribed")
    assert (
        db.scalar(
            select(func.count(AuditEvent.id)).where(AuditEvent.action == "contact.unsubscribed")
        )
        == 1
    )


def test_the_button_of_the_page_posts_to_the_same_path(client, api_world, db) -> None:
    contact = _sent_contact(api_world)
    page = client.get(f"/u/{contact.unsubscribe_token}").text
    action = page.split('action="')[1].split('"')[0]

    assert client.post(action).status_code == 200

    assert _rows(db)["suppression"] == 2


def test_bad_token_is_404_with_the_neutral_page_on_get_and_post(client, api_world) -> None:
    token = _sent_contact(api_world).unsubscribe_token
    altered = token[:-1] + ("A" if token[-1] != "A" else "B")

    for path in (f"/u/{altered}", "/u/not-a-token", f"/u/{'A' * 43}"):
        for send in (client.get, client.post):
            response = send(path)
            assert response.status_code == 404
            assert INVALID_PAGE in response.text
            assert "<form" not in response.text
            assert response.headers["cache-control"] == "no-store"
            assert token not in response.text


# --- The public host answers /u/ and nothing else ------------------------------------

PUBLIC_HOST = "unsub.example.com"
PANEL_URL = "https://panel.example.com"


def _client_for(app_settings, host: str, **update) -> TestClient:
    settings = app_settings.model_copy(
        update={"public_host": PUBLIC_HOST, "public_panel_url": PANEL_URL, **update}
    )
    return TestClient(create_app(settings), base_url=f"https://{host}")


@pytest.fixture
def app_with_public_host(engine, app_settings) -> TestClient:
    with _client_for(app_settings, PUBLIC_HOST) as public:
        yield public


def test_on_the_public_host_only_u_answers(app_with_public_host, api_world) -> None:
    public = app_with_public_host
    token = _sent_contact(api_world).unsubscribe_token

    assert public.get(f"/u/{token}").status_code == 200
    assert public.post(f"/u/{token}").status_code == 200
    for path in (
        "/api/health",
        "/",
        "/api/auth/login",
        "/index.html",
        "/u/",
        f"/u/{token}/x",
        "/u",
    ):
        for method in (public.get, public.post):
            response = method(path)
            assert response.status_code == 404, path
            assert response.content == b""
            assert response.headers["cache-control"] == "no-store"
            assert "content-security-policy" in response.headers


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "panel.example.com"])
def test_u_answers_on_the_panel_and_loopback_hosts(engine, app_settings, api_world, host) -> None:
    token = _sent_contact(api_world).unsubscribe_token
    with _client_for(app_settings, host) as client:
        assert client.get(f"/u/{token}").status_code == 200
        assert client.get("/api/health").status_code == 200  # the panel keeps working there


def test_u_on_another_host_than_the_public_or_private_host_is_404(
    engine, app_settings, api_world
) -> None:
    token = _sent_contact(api_world).unsubscribe_token
    with _client_for(app_settings, "evil.example.org") as client:
        assert client.get(f"/u/{token}").status_code == 404
        assert client.post(f"/u/{token}").status_code == 404
        assert client.get("/api/health").status_code == 404
        assert client.get("/").status_code == 404
    assert _rows(api_world.db)["suppression"] == 0


@pytest.mark.parametrize(
    "spelling", ["unsub.example.com.", "UNSUB.EXAMPLE.COM:443", "Unsub.Example.Com.:8443"]
)
def test_the_public_host_is_recognised_in_every_spelling(
    app_with_public_host, api_world, spelling
) -> None:
    token = _sent_contact(api_world).unsubscribe_token
    headers = {"Host": spelling}

    assert app_with_public_host.get("/api/health", headers=headers).status_code == 404
    assert app_with_public_host.get("/", headers=headers).status_code == 404
    assert app_with_public_host.get(f"/u/{token}", headers=headers).status_code == 200


@pytest.mark.parametrize("spelling", ["evil.example.org.", "EVIL.example.org:443", "[::2]:80"])
def test_an_unknown_host_gets_404_on_the_api_and_on_u(
    app_with_public_host, api_world, spelling
) -> None:
    token = _sent_contact(api_world).unsubscribe_token
    headers = {"Host": spelling}

    assert app_with_public_host.get("/api/health", headers=headers).status_code == 404
    assert app_with_public_host.get(f"/u/{token}", headers=headers).status_code == 404
    assert app_with_public_host.post(f"/u/{token}", headers=headers).status_code == 404


@pytest.mark.parametrize("spelling", ["PANEL.example.com.", "127.0.0.1:8400", "[::1]:8400"])
def test_a_panel_host_in_any_spelling_gets_the_panel_and_u(
    app_with_public_host, api_world, spelling
) -> None:
    token = _sent_contact(api_world).unsubscribe_token
    headers = {"Host": spelling}

    assert app_with_public_host.get("/api/health", headers=headers).status_code == 200
    assert app_with_public_host.get(f"/u/{token}", headers=headers).status_code == 200


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("[::1]:8400", "::1"),
        ("[::1]", "::1"),
        ("UNSUB.Example.COM", "unsub.example.com"),
        ("unsub.example.com.", "unsub.example.com"),
        ("unsub.example.com.:443", "unsub.example.com"),
        (" 127.0.0.1:8400 ", "127.0.0.1"),
        ("", ""),
        (None, ""),
    ],
)
def test_host_of_gives_the_normal_form(header, expected) -> None:
    assert host_of(header) == expected


def test_without_a_public_host_u_answers_on_any_host(engine, app_settings, api_world) -> None:
    token = _sent_contact(api_world).unsubscribe_token
    with TestClient(create_app(app_settings), base_url="https://anything.example.org") as client:
        assert client.get(f"/u/{token}").status_code == 200
        assert client.get("/api/health").status_code == 200

"""The client-credentials token source: cached until nearly spent, silent about its secrets."""

import logging
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from fixtures.gmail import (
    CLIENT_EMAIL,
    KEY_MARKER,
    TOKEN_URI,
    key_body,
    private_key,
    write_service_account,
)

from nod.adapters.oauth import ClientCredentials, OAuthError, ServiceAccountJwt

URL = "https://login.example.com/00000000-0000-0000-0000-000000000000/oauth2/v2.0/token"
SECRET = "client-secret-value-xyz"  # noqa: S105
SCOPE = "https://graph.example.com/.default"


class Ticking:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def credentials(handler, clock=None) -> tuple[ClientCredentials, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    http = httpx.Client(transport=httpx.MockTransport(record))
    kwargs = {} if clock is None else {"clock": clock}
    return ClientCredentials(http, URL, "client-1", SECRET, SCOPE, **kwargs), seen


def test_the_token_is_asked_for_with_the_client_credentials_form() -> None:
    oauth, seen = credentials(
        lambda request: httpx.Response(200, json={"access_token": "t1", "expires_in": 3600})
    )

    assert oauth.token() == "t1"

    [request] = seen
    assert request.method == "POST"
    assert str(request.url) == URL
    assert parse_qs(request.content.decode()) == {
        "grant_type": ["client_credentials"],
        "client_id": ["client-1"],
        "client_secret": [SECRET],
        "scope": [SCOPE],
    }


def test_the_token_is_cached_until_sixty_seconds_before_it_expires() -> None:
    clock = Ticking()
    counter = iter(range(1, 10))
    oauth, seen = credentials(
        lambda request: httpx.Response(
            200, json={"access_token": f"t{next(counter)}", "expires_in": 3600}
        ),
        clock,
    )

    assert oauth.token() == "t1"
    clock.now += 3600 - 61
    assert oauth.token() == "t1"
    assert len(seen) == 1
    clock.now += 2  # now 59 seconds from the end: renewed
    assert oauth.token() == "t2"
    assert len(seen) == 2


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(401, json={"error": "invalid_client", "error_description": SECRET}),
        httpx.Response(500, text=SECRET),
        httpx.Response(200, text="not json " + SECRET),
        httpx.Response(200, json={"expires_in": 3600}),
        httpx.Response(200, json={"access_token": "t", "expires_in": "soon"}),
        httpx.Response(200, json={"access_token": "", "expires_in": 3600}),
        httpx.Response(200, json=[1, 2]),
    ],
)
def test_any_failure_is_a_constant_error_that_names_no_secret(
    reply: httpx.Response, caplog: pytest.LogCaptureFixture
) -> None:
    oauth, _ = credentials(lambda request: reply)

    with caplog.at_level(logging.DEBUG), pytest.raises(OAuthError) as failure:
        oauth.token()

    assert SECRET not in str(failure.value) and SECRET not in repr(failure.value)
    assert SECRET not in caplog.text and "invalid_client" not in caplog.text
    assert failure.value.__cause__ is None


def test_a_network_failure_is_an_oauth_error_and_is_retried_next_time() -> None:
    replies = iter(["down", "up"])

    def handler(request: httpx.Request) -> httpx.Response:
        if next(replies) == "down":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"access_token": "t1", "expires_in": 3600})

    oauth, _ = credentials(handler)

    with pytest.raises(OAuthError):
        oauth.token()
    assert oauth.token() == "t1"


def test_repr_shows_no_secret() -> None:
    oauth, _ = credentials(lambda request: httpx.Response(500))

    assert SECRET not in repr(oauth)


# --- the Google service account: a signed JWT assertion ------------------------------------------

SUBJECT = "sender1@send.example.com"
SCOPES = (
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
)


def service_account(tmp_path, handler, clock=None, **overrides):
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    http = httpx.Client(transport=httpx.MockTransport(record))
    path = write_service_account(tmp_path / "sa.json", **overrides)
    kwargs = {} if clock is None else {"clock": clock, "now": lambda: 1_800_000_000.0}
    return ServiceAccountJwt(http, path, SUBJECT, SCOPES, **kwargs), seen


def ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"access_token": "g1", "expires_in": 3600})


def test_the_assertion_is_signed_with_the_key_and_posted_as_a_jwt_bearer_grant(tmp_path) -> None:
    oauth, seen = service_account(tmp_path, ok, Ticking())

    assert oauth.token() == "g1"

    [request] = seen
    assert request.method == "POST" and str(request.url) == TOKEN_URI
    form = parse_qs(request.content.decode())
    assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
    [assertion] = form["assertion"]
    header = jwt.get_unverified_header(assertion)
    assert header["alg"] == "RS256"
    claims = jwt.decode(
        assertion,
        private_key()[0].public_key(),
        algorithms=["RS256"],
        audience=TOKEN_URI,
        options={"verify_exp": False, "verify_iat": False},
    )
    assert claims == {
        "iss": CLIENT_EMAIL,
        "sub": SUBJECT,
        "scope": " ".join(SCOPES),
        "aud": TOKEN_URI,
        "iat": 1_800_000_000,
        "exp": 1_800_003_600,
    }


def test_the_google_token_is_cached_until_sixty_seconds_before_it_expires_and_can_be_dropped(
    tmp_path,
) -> None:
    clock = Ticking()
    counter = iter(range(1, 10))
    oauth, seen = service_account(
        tmp_path,
        lambda request: httpx.Response(
            200, json={"access_token": f"g{next(counter)}", "expires_in": 3600}
        ),
        clock,
    )

    assert oauth.token() == "g1"
    clock.now += 3600 - 61
    assert oauth.token() == "g1" and len(seen) == 1
    clock.now += 2
    assert oauth.token() == "g2" and len(seen) == 2
    oauth.invalidate()
    assert oauth.token() == "g3" and len(seen) == 3


def test_the_key_file_is_read_once(tmp_path) -> None:
    oauth, seen = service_account(tmp_path, ok, Ticking())
    oauth.token()
    (tmp_path / "sa.json").unlink()
    oauth.invalidate()

    assert oauth.token() == "g1"  # the file is gone, the key was kept
    assert len(seen) == 2


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(400, json={"error": "invalid_grant", "error_description": "Invalid email"}),
        httpx.Response(500, text="boom"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"expires_in": 3600}),
        httpx.Response(200, json={"access_token": "t", "expires_in": "soon"}),
    ],
)
def test_any_google_failure_is_a_constant_error_that_names_no_key(
    reply: httpx.Response, tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    oauth, _ = service_account(tmp_path, lambda request: reply)

    with caplog.at_level(logging.DEBUG), pytest.raises(OAuthError) as failure:
        oauth.token()

    leaked = (KEY_MARKER, key_body(), "invalid_grant", "Invalid email", "assertion")
    for text in (str(failure.value), repr(failure.value), caplog.text):
        assert not any(secret in text for secret in leaked)
    assert failure.value.__cause__ is None


def test_a_google_network_failure_is_an_oauth_error_and_is_retried_next_time(tmp_path) -> None:
    replies = iter(["down", "up"])

    def handler(request: httpx.Request) -> httpx.Response:
        if next(replies) == "down":
            raise httpx.ConnectError("refused", request=request)
        return ok(request)

    oauth, _ = service_account(tmp_path, handler)

    with pytest.raises(OAuthError):
        oauth.token()
    assert oauth.token() == "g1"


@pytest.mark.parametrize(
    "overrides",
    [
        {"private_key": "-----BEGIN PRIVATE KEY-----\nnot a key\n-----END PRIVATE KEY-----\n"},
        {"private_key": 12},
        {"client_email": ""},
        {"token_uri": "http://oauth2.googleapis.com/token"},
        {"token_uri": "https://evil.example.com/token"},
        {"token_uri": "https://oauth2.googleapis.com.evil.example.com/token"},
        {"token_uri": "https://[bad"},
        {"token_uri": "https://[::1/token"},
    ],
)
def test_a_key_file_that_cannot_be_used_is_an_oauth_error_and_posts_nothing(
    tmp_path, overrides, caplog: pytest.LogCaptureFixture
) -> None:
    oauth, seen = service_account(tmp_path, ok, **overrides)

    with caplog.at_level(logging.DEBUG), pytest.raises(OAuthError) as failure:
        oauth.token()

    assert seen == []
    assert "not a key" not in caplog.text + str(failure.value)
    assert key_body() not in caplog.text + str(failure.value)


@pytest.mark.parametrize("content", [None, "not json", "[1, 2]", '{"client_email": "x"}'])
def test_a_missing_or_malformed_key_file_is_an_oauth_error(tmp_path, content) -> None:
    http = httpx.Client(transport=httpx.MockTransport(ok))
    path = tmp_path / "sa.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")

    with pytest.raises(OAuthError):
        ServiceAccountJwt(http, path, SUBJECT, SCOPES).token()


def test_the_service_account_repr_shows_no_key(tmp_path) -> None:
    oauth, _ = service_account(tmp_path, ok)
    oauth.token()

    assert KEY_MARKER not in repr(oauth) and key_body() not in repr(oauth)
    assert SUBJECT not in repr(oauth)

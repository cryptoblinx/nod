"""OAuth 2.0 token sources: one token per app or per mailbox, kept in memory until nearly spent.

Two flows: client credentials (Microsoft) and a Google service account signing a JWT assertion
(domain-wide delegation). The client secret, the private key and the tokens never reach a
log, an exception message or a repr. A failure raises `OAuthError` with a constant message; the log
line carries the HTTP status or the exception type only.
"""

import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import jwt

from nod.adapters.http import silence_http_logs

log = logging.getLogger("nod.oauth")
silence_http_logs()

# The token is renewed this many seconds before the provider says it expires.
EXPIRY_MARGIN_SECONDS = 60
MAX_LIFETIME_SECONDS = 24 * 3600  # a reply claiming more is not believed
MICROSOFT_TOKEN_URL = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"  # noqa: S105
MICROSOFT_SCOPE = "https://graph.microsoft.com/.default"
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
JWT_BEARER_GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
ASSERTION_LIFETIME_SECONDS = 3600
# The assertion is posted to the `token_uri` of the key file: only Google's own hosts get it.
GOOGLE_TOKEN_HOSTS = (".googleapis.com", ".google.com")


class OAuthError(RuntimeError):
    """A token could not be had. The message is constant: no body, no secret, no URL."""


def _is_google_https(uri: str) -> bool:
    """Whether `uri` is an https address on one of Google's own hosts; a malformed one is not."""
    try:
        target = urlsplit(uri)
        return target.scheme == "https" and (target.hostname or "").endswith(GOOGLE_TOKEN_HOSTS)
    except ValueError:
        return False


class _TokenSource:
    """`token()` returns a valid access token, asking the provider only when the cached one ends.

    Expiry is measured with `time.monotonic` (injectable as `clock`): a wall-clock change, or a
    frozen test clock, cannot make a spent token look fresh. Safe to call from several threads.
    """

    def __init__(self, http: httpx.Client, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._http = http
        self._clock = clock
        self._lock = threading.Lock()
        self._token: str | None = None
        self._valid_until = 0.0

    def token(self) -> str:
        with self._lock:
            if self._token is not None and self._clock() < self._valid_until:
                return self._token
            token, lifetime = self._request()
            self._token = token
            self._valid_until = self._clock() + max(
                min(lifetime, MAX_LIFETIME_SECONDS) - EXPIRY_MARGIN_SECONDS, 0
            )
            return token

    def invalidate(self) -> None:
        """Forget the cached token: the provider refused it (401), so the next call asks anew."""
        with self._lock:
            self._token = None
            self._valid_until = 0.0

    def _request(self) -> tuple[str, float]:
        raise NotImplementedError

    def _post(self, url: str, form: dict[str, str]) -> tuple[str, float]:
        """The token endpoint's answer to `form`: the token and its lifetime, or an OAuthError."""
        try:
            response = self._http.post(url, data=form)
        except httpx.HTTPError as exc:
            log.warning("oauth token request failed type=%s", type(exc).__name__)
            raise OAuthError("the token request failed") from None
        if not response.is_success:
            log.warning("oauth token request failed status=%d", response.status_code)
            raise OAuthError("the token request failed")
        try:
            body = response.json()
            token = body["access_token"]
            lifetime = float(body["expires_in"])
        except (ValueError, KeyError, TypeError):
            log.warning("oauth token reply malformed status=%d", response.status_code)
            raise OAuthError("the token reply is malformed") from None
        if not isinstance(token, str) or not token or lifetime != lifetime:  # NaN
            log.warning("oauth token reply malformed status=%d", response.status_code)
            raise OAuthError("the token reply is malformed")
        return token, lifetime


class ClientCredentials(_TokenSource):
    """The client-credentials flow: the app's own id and secret for a token."""

    def __init__(
        self,
        http: httpx.Client,
        token_url: str,
        client_id: str,
        client_secret: str,
        scope: str,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(http, clock=clock)
        self._token_url = token_url
        self._client_id = client_id
        self._client_secret = client_secret
        self._scope = scope

    def __repr__(self) -> str:
        return "ClientCredentials()"

    def _request(self) -> tuple[str, float]:
        return self._post(
            self._token_url,
            {
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "scope": self._scope,
            },
        )


class ServiceAccountJwt(_TokenSource):
    """A Google service account acting as `subject` (domain-wide delegation).

    The key file is read on the first token and kept: `client_email`, `private_key` and
    `token_uri`. Each token request signs a short RS256 assertion and posts it to `token_uri`. The
    private key is held in this object only: it is in no log, no error and no repr.
    """

    def __init__(
        self,
        http: httpx.Client,
        json_path: Path,
        subject: str,
        scopes: tuple[str, ...],
        *,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(http, clock=clock)
        self._path = json_path
        self._subject = subject
        self._scopes = " ".join(scopes)
        self._now = now
        self._key: tuple[str, str, str] | None = None  # client_email, private_key, token_uri

    def __repr__(self) -> str:
        return "ServiceAccountJwt()"

    def _load(self) -> tuple[str, str, str]:
        if self._key is None:
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
                email, key, uri = data["client_email"], data["private_key"], data["token_uri"]
            except (OSError, ValueError, KeyError, TypeError):
                log.warning("oauth service account file unreadable")
                raise OAuthError("the service account file is unusable") from None
            if not all(isinstance(value, str) and value for value in (email, key, uri)):
                log.warning("oauth service account file incomplete")
                raise OAuthError("the service account file is unusable")
            if not _is_google_https(uri):
                log.warning("oauth service account token uri refused")
                raise OAuthError("the service account file is unusable")
            self._key = (email, key, uri)
        return self._key

    def _assertion(self) -> tuple[str, str]:
        email, key, uri = self._load()
        issued = int(self._now())
        claims = {
            "iss": email,
            "sub": self._subject,
            "scope": self._scopes,
            "aud": uri,
            "iat": issued,
            "exp": issued + ASSERTION_LIFETIME_SECONDS,
        }
        try:
            return jwt.encode(claims, key, algorithm="RS256"), uri
        except Exception as exc:  # a bad key: the library's message may quote its input
            log.warning("oauth service account signing failed type=%s", type(exc).__name__)
            raise OAuthError("the service account key is unusable") from None

    def _request(self) -> tuple[str, float]:
        assertion, uri = self._assertion()
        return self._post(uri, {"grant_type": JWT_BEARER_GRANT, "assertion": assertion})

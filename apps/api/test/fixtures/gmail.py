"""The fakes the Gmail tests share: an invented service account, a mock transport, small builders.

The RSA key is made here, at test time, and written to a temporary file: no key is ever committed.
"""

import base64
import json
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from fixtures.pipeline import (
    BASE_URL,
    SETTINGS_ASSISTANT_NAME,
    SETTINGS_OWNER_NAME,
    SETTINGS_POSTAL_ADDRESS,
)
from nod.adapters.mail_google import GmailSender
from nod.config import Settings

USER = "sender1@send.example.com"
CLIENT_EMAIL = "outreach@invented-project.iam.example.com"
TOKEN_URI = "https://oauth2.googleapis.com/token"  # noqa: S105
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
TOKEN = "gmail-access-token-abc"  # noqa: S105
KEY_MARKER = "PRIVATE KEY"


@lru_cache(maxsize=1)
def private_key() -> tuple[rsa.RSAPrivateKey, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    return key, pem


def key_body() -> str:
    """A run of the key's base64 body: it must appear in no log, error or repr."""
    return private_key()[1].splitlines()[2]


def write_service_account(path: Path, **overrides: object) -> Path:
    data = {
        "type": "service_account",
        "client_email": CLIENT_EMAIL,
        "private_key": private_key()[1],
        "token_uri": TOKEN_URI,
        **overrides,
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class FakeGmail:
    """An httpx transport: answers the token endpoint itself, hands the rest to `route`."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.route: Callable[[httpx.Request], httpx.Response] = self._unexpected
        self.client = httpx.Client(transport=httpx.MockTransport(self._handle))

    @staticmethod
    def _unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 3599})
        return self.route(request)

    def calls(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host != "oauth2.googleapis.com"]

    def token_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == "oauth2.googleapis.com"]


@pytest.fixture
def gmail() -> FakeGmail:
    return FakeGmail()


@pytest.fixture
def service_account_file(tmp_path: Path) -> Path:
    return write_service_account(tmp_path / "service-account.json")


@pytest.fixture
def settings_google(app_settings: Settings, service_account_file: Path) -> Settings:
    return Settings(
        database_url=app_settings.database_url,
        unsubscribe_base_url=BASE_URL,
        postal_address=SETTINGS_POSTAL_ADDRESS,
        assistant_name=SETTINGS_ASSISTANT_NAME,
        owner_name=SETTINGS_OWNER_NAME,
        mail_provider="google",
        mail_user=USER,
        mail_service_account_json=service_account_file,
        _env_file=None,
    )


def sender_of(fake: FakeGmail) -> GmailSender:
    return GmailSender(fake.client, lambda: TOKEN)


def gmail_error(
    status: int, reason: str = "backendError", domain: str = "global", **headers: str
) -> httpx.Response:
    body = {
        "error": {
            "code": status,
            "message": "failed for ana@brandco.example.com",
            "errors": [
                {
                    "message": "failed for ana@brandco.example.com",
                    "domain": domain,
                    "reason": reason,
                }
            ],
        }
    }
    return httpx.Response(status, json=body, headers=headers)


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def listing(*ids: str, **extra: object) -> dict:
    """A `messages.list` answer: no `messages` key at all when there is nothing."""
    return {"messages": [{"id": i, "threadId": i} for i in ids], **extra} if ids else dict(extra)


def metadata(
    message_id: str,
    smtp_id: str | None,
    to: str,
    internal_date_ms: int,
    subject: str = "Hello",
    in_reply_to: str | None = None,
) -> dict:
    headers = [
        {"name": "To", "value": f"Ana <{to}>"},
        {"name": "Subject", "value": subject},
        {"name": "Date", "value": "Tue, 03 Nov 2026 10:00:00 +0000"},
    ]
    if smtp_id is not None:
        headers.append({"name": "Message-ID", "value": smtp_id})
    if in_reply_to is not None:
        headers.append({"name": "In-Reply-To", "value": in_reply_to})
    return {
        "id": message_id,
        "internalDate": str(internal_date_ms),
        "payload": {"headers": headers},
    }

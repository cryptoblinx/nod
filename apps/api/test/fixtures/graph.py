"""The fakes the Microsoft Graph tests share: constants, a mock transport and small builders."""

from collections.abc import Callable
from datetime import datetime
from email.message import EmailMessage

import httpx
import pytest
from pydantic import SecretStr

from fixtures.pipeline import (
    BASE_URL,
    SETTINGS_ASSISTANT_NAME,
    SETTINGS_OWNER_NAME,
    SETTINGS_POSTAL_ADDRESS,
)
from fixtures.send_world import World
from nod.adapters.mail_microsoft import GraphSender
from nod.config import Settings
from nod.db.models import Message
from nod.domain.legal.footer import footer_for_contact
from nod.domain.sending.mime import build_email

TENANT = "00000000-0000-0000-0000-000000000000"
CLIENT_ID = "11111111-1111-1111-1111-111111111111"
SECRET = "client-secret-value-xyz"  # noqa: S105
USER = "sender1@send.example.com"
GRAPH = "https://graph.microsoft.com/v1.0"
USER_URL = f"{GRAPH}/users/{USER}"
DELTA = f"{USER_URL}/mailFolders/inbox/messages/delta"
SENT = f"{USER_URL}/mailFolders/sentitems/messages"
TOKEN = "access-token-value-abc"  # noqa: S105


class FakeGraph:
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
        if request.url.host == "login.microsoftonline.com":
            return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 3599})
        return self.route(request)

    def calls(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host != "login.microsoftonline.com"]


@pytest.fixture
def transport() -> FakeGraph:
    return FakeGraph()


@pytest.fixture
def settings_microsoft(app_settings: Settings) -> Settings:
    return Settings(
        database_url=app_settings.database_url,
        unsubscribe_base_url=BASE_URL,
        postal_address=SETTINGS_POSTAL_ADDRESS,
        assistant_name=SETTINGS_ASSISTANT_NAME,
        owner_name=SETTINGS_OWNER_NAME,
        mail_provider="microsoft",
        mail_tenant=TENANT,
        mail_client_id=CLIENT_ID,
        mail_client_secret=SecretStr(SECRET),
        mail_user=USER,
        _env_file=None,
    )


def sender_of(transport: FakeGraph) -> GraphSender:
    return GraphSender(transport.client, lambda: TOKEN, USER)


def email_for(world: World) -> tuple[Message, EmailMessage]:
    message = world.message()
    contact = world.contact_of(message)
    token = contact.unsubscribe_token
    email = build_email(
        message=message,
        contact=contact,
        mailbox=world.mailbox,
        footer_text=footer_for_contact(world.footer, token=token, base_url=BASE_URL),
        unsubscribe_url=f"{BASE_URL}/u/{token}",
    )
    return message, email


def plain_email() -> EmailMessage:
    email = EmailMessage()
    email["Message-ID"] = "<abc@send.example.com>"
    email["To"] = "ana@brandco.example.com"
    email["Subject"] = "Hello"
    email.set_content("Body")
    return email


def graph_error(status: int, code: str = "ErrorGeneric", **headers: str) -> httpx.Response:
    body = {"error": {"code": code, "message": "failed for ana@brandco.example.com"}}
    return httpx.Response(status, json=body, headers=headers)


def sent_item(
    message_id: str,
    to: str,
    sent: str = "2026-11-03T17:55:00Z",
    item_id: str = "S1",
    subject: str = "Hello",
):
    return {
        "id": item_id,
        "internetMessageId": message_id,
        "toRecipients": [{"emailAddress": {"address": to}}],
        "sentDateTime": sent,
        "subject": subject,
    }


class MemoryCursor:
    def __init__(self, value: str | None = None, written_at: datetime | None = None) -> None:
        self.value, self.writes, self.at = value, 0, written_at

    def get(self) -> str | None:
        return self.value

    def written_at(self) -> datetime | None:
        return self.at

    def set(self, value: str) -> None:
        self.value, self.writes = value, self.writes + 1

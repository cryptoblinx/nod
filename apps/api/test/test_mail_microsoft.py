"""The Microsoft Graph sender and reader, against httpx.MockTransport (no network)."""

import base64
import logging

import httpx
import pytest
from fixtures.graph import (
    CLIENT_ID,
    SECRET,
    SENT,
    TENANT,
    TOKEN,
    USER,
    USER_URL,
    FakeGraph,
    MemoryCursor,
    email_for,
    graph_error,
    plain_email,
    sender_of,
    sent_item,
)
from fixtures.pipeline import BASE_URL
from fixtures.send_world import NOW, World
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select

from nod.adapters.mail_microsoft import (
    GraphMailReader,
    GraphSender,
    microsoft_reader,
)
from nod.adapters.mail_reader import build_mail_reader
from nod.adapters.oauth import OAuthError
from nod.adapters.sender import (
    Accepted,
    LiveSenderUnavailable,
    Rejected,
    SentProbe,
    Uncertain,
    sender_for,
)
from nod.config import Settings
from nod.db.models import Message, Reply, Suppression
from nod.domain.inbox import handle_incoming
from nod.domain.sending.mode import set_send_mode
from nod.domain.sending.send import resolve_uncertain

# --- sending ---------------------------------------------------------------------------------


def test_send_posts_raw_mime_with_our_headers_intact(world: World, transport: FakeGraph) -> None:
    message, email = email_for(world)
    transport.route = lambda request: httpx.Response(202)

    result = sender_of(transport).send(email)

    assert result == Accepted(provider_id=None)
    [request] = transport.calls()
    assert request.method == "POST"
    assert str(request.url) == f"{USER_URL}/sendMail"
    assert request.headers["Content-Type"] == "text/plain"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    mime = base64.b64decode(request.content, validate=True)
    assert mime == email.as_bytes()
    assert f"Message-ID: {message.message_id_smtp}".encode() in mime
    assert b"List-Unsubscribe:" in mime
    assert b"List-Unsubscribe-Post: List-Unsubscribe=One-Click" in mime


def test_202_is_accepted_and_429_is_a_soft_rejection(transport: FakeGraph) -> None:
    sender = sender_of(transport)
    transport.route = lambda request: httpx.Response(202)
    assert sender.send(plain_email()) == Accepted(provider_id=None)

    transport.route = lambda request: graph_error(
        429, "ApplicationThrottled", **{"Retry-After": "7"}
    )
    assert sender.send(plain_email()) == Rejected(code=429, permanent=False)


@pytest.mark.parametrize(
    ("status", "code", "permanent"),
    [
        (400, "ErrorInvalidRecipients", True),
        (400, "ErrorRecipientsNotAllowed", True),
        (400, "ErrorGeneric", False),
        (403, "ErrorSendAsDenied", False),
        (404, "ErrorItemNotFound", False),
        (413, "ErrorMessageSizeExceeded", False),
        (422, "ErrorSendAsDenied", False),
        (401, "InvalidAuthenticationToken", False),
        (409, "ErrorGeneric", False),
        (408, "ErrorGeneric", False),
        (429, "ApplicationThrottled", False),
        (500, "ErrorInternalServerError", False),
        (503, "ErrorServerBusy", False),
    ],
)
def test_the_status_decides_whether_a_rejection_is_permanent(
    transport: FakeGraph, status: int, code: str, permanent: bool
) -> None:
    transport.route = lambda request: graph_error(status, code)

    result = sender_of(transport).send(plain_email())

    assert result == Rejected(code=status, permanent=permanent)


def test_a_reply_that_is_not_a_plain_accept_is_uncertain(transport: FakeGraph) -> None:
    transport.route = lambda request: httpx.Response(200, json={})

    assert sender_of(transport).send(plain_email()) == Uncertain("status")


def test_timeout_is_uncertain_and_find_sent_confirms_it(world: World, transport: FakeGraph) -> None:
    message, email = email_for(world)
    sender = sender_of(transport)

    def timing_out(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    transport.route = timing_out
    assert sender.send(email) == Uncertain("transport")

    transport.route = lambda request: httpx.Response(
        200, json={"value": [sent_item(message.message_id_smtp, "x@y.example.com")]}
    )
    assert sender.find_sent(SentProbe(message.message_id_smtp)) is True
    lookup = transport.calls()[-1]
    assert lookup.url.path.endswith("/mailFolders/sentitems/messages")
    assert lookup.url.params["$filter"] == f"internetMessageId eq '{message.message_id_smtp}'"
    assert lookup.url.params["$top"] == "1"


def test_a_connection_error_is_uncertain_too(transport: FakeGraph) -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    transport.route = refused

    assert sender_of(transport).send(plain_email()) == Uncertain("transport")


def test_a_token_that_cannot_be_had_is_a_soft_rejection_and_nothing_is_posted(
    transport: FakeGraph,
) -> None:
    def no_token() -> str:
        raise OAuthError("the token request failed")

    sender = GraphSender(transport.client, no_token, USER)

    assert sender.send(plain_email()) == Rejected(code=401, permanent=False)
    assert transport.requests == []


def test_find_sent_says_false_when_nothing_is_there_and_none_when_it_cannot_tell(
    transport: FakeGraph,
) -> None:
    sender = sender_of(transport)
    probe = SentProbe("<it's@send.example.com>")

    transport.route = lambda request: httpx.Response(200, json={"value": []})
    assert sender.find_sent(probe) is False
    assert transport.calls()[-1].url.params["$filter"] == (
        "internetMessageId eq '<it''s@send.example.com>'"  # a quote in the id is doubled
    )

    transport.route = lambda request: graph_error(503, "ErrorServerBusy")
    assert sender.find_sent(probe) is None
    transport.route = lambda request: httpx.Response(200, text="not json")
    assert sender.find_sent(probe) is None
    transport.route = lambda request: httpx.Response(200, json={"unexpected": 1})
    assert sender.find_sent(probe) is None


def test_a_provider_error_logs_type_and_code_never_the_address(
    caplog: pytest.LogCaptureFixture, transport: FakeGraph
) -> None:
    transport.route = lambda request: graph_error(400, "ErrorInvalidRecipients")
    sender = sender_of(transport)

    with caplog.at_level(logging.DEBUG):
        sender.send(plain_email())
        transport.route = lambda request: graph_error(503)
        sender.find_sent(SentProbe("<abc@send.example.com>"))

    assert "status=400" in caplog.text
    assert "status=503" in caplog.text
    for secret in ("ana@", "brandco", TOKEN, SECRET, "failed for"):
        assert secret not in caplog.text


# --- the provider rewrote our Message-ID ---------------------------------------


REWRITTEN = "<rewritten-1@outlook.example.com>"


def live_factory(provider: Settings, transport: FakeGraph):
    def factory(mode, *, gate_complete, outbox, settings=None, mailbox=None):
        # `settings` is the send path's; the provider's are used instead.
        return sender_for(
            mode,
            gate_complete=gate_complete,
            outbox=outbox,
            settings=provider,
            http=transport.client,
            mailbox=mailbox,
        )

    return factory


def make_uncertain(world: World) -> Message:
    message = world.message(status="uncertain", sent_at=None)
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")
    world.open_gate()
    return message


def test_a_rewritten_message_id_still_pairs_the_reply_and_resolves_uncertain(
    world: World, transport: FakeGraph, settings_microsoft: Settings
) -> None:
    message = make_uncertain(world)
    address = world.contact_of(message).email

    def route(request: httpx.Request) -> httpx.Response:
        if "internetMessageId eq" in request.url.params.get("$filter", ""):
            return httpx.Response(200, json={"value": []})  # not under our id: Graph rewrote it
        return httpx.Response(
            200, json={"value": [sent_item(REWRITTEN, address.upper(), subject=message.subject)]}
        )

    transport.route = route

    counts = resolve_uncertain(
        world.factory,
        settings=settings_microsoft,
        sender_factory=live_factory(settings_microsoft, transport),
    )

    assert counts == {"resolved": 1, "unresolved": 0}
    stored = world.stored(message)
    assert stored.status == "sent"
    assert stored.provider_id == REWRITTEN
    window = transport.calls()[-1].url.params["$filter"]
    assert window.startswith("sentDateTime ge ") and " and sentDateTime le " in window

    from nod.adapters.mail_reader import IncomingMail

    reply = IncomingMail(
        message_id_smtp="<reply-1@client.example.com>",
        in_reply_to=REWRITTEN,
        from_address="somebody.else@client.example.com",  # only the thread can pair this one
        subject="Re: hello",
        text="Tell me more.",
        received=NOW,
        ack_token="r1",
    )
    with world.factory() as db:
        handle_incoming(db, reply, "interested", NOW)
        db.commit()
    with world.factory() as db:
        [stored_reply] = db.scalars(select(Reply)).all()
    assert stored_reply.message_id == message.id
    assert stored_reply.contact_id == message.contact_id


def test_a_mail_found_under_our_own_id_stores_no_provider_id(
    world: World, transport: FakeGraph, settings_microsoft: Settings
) -> None:
    message = make_uncertain(world)
    transport.route = lambda request: httpx.Response(
        200, json={"value": [sent_item(message.message_id_smtp, "x@y.example.com")]}
    )

    resolve_uncertain(
        world.factory,
        settings=settings_microsoft,
        sender_factory=live_factory(settings_microsoft, transport),
    )

    assert world.stored(message).status == "sent"
    assert world.stored(message).provider_id is None
    assert len(transport.calls()) == 1  # no fallback search


def test_two_candidates_in_the_window_cannot_be_told_apart(
    transport: FakeGraph,
) -> None:
    both = [sent_item("<a@x.example.com>", "ana@b.example.com", item_id="1")] * 2
    transport.route = lambda request: httpx.Response(
        200, json={"value": [] if "internetMessageId" in request.url.params["$filter"] else both}
    )
    probe = SentProbe("<ours@send.example.com>", "ana@b.example.com", NOW, "Hello")
    sender = sender_of(transport)

    assert sender.find_sent(probe) is None
    assert sender.provider_id_of(probe) is None


def test_nothing_in_the_window_for_that_recipient_is_not_sent(transport: FakeGraph) -> None:
    other = [sent_item("<a@x.example.com>", "someone.else@b.example.com")]
    transport.route = lambda request: httpx.Response(
        200, json={"value": [] if "internetMessageId" in request.url.params["$filter"] else other}
    )
    sender = sender_of(transport)

    probe = SentProbe("<o@send.example.com>", "ana@b.example.com", NOW, "Hello")
    assert sender.find_sent(probe) is False
    assert sender.find_sent(SentProbe("<o@send.example.com>")) is False  # no recipient to search by


def fallback_route(found: list[dict], **page: object):
    """Nothing under our id; `found` (and any page extras) for the recipient-and-time search."""

    def route(request: httpx.Request) -> httpx.Response:
        if "internetMessageId eq" in request.url.params["$filter"]:
            return httpx.Response(200, json={"value": []})
        return httpx.Response(200, json={"value": found, **page})

    return route


def test_the_same_recipient_with_another_subject_is_not_recognised_as_ours(
    transport: FakeGraph,
) -> None:
    transport.route = fallback_route(
        [sent_item("<a@x.example.com>", "ana@b.example.com", subject="Other")]
    )
    sender = sender_of(transport)
    probe = SentProbe("<ours@send.example.com>", "ana@b.example.com", NOW, "Hello")

    assert sender.find_sent(probe) is None
    assert sender.provider_id_of(probe) is None
    assert "subject" in transport.calls()[-1].url.params["$select"]


def test_the_same_recipient_and_subject_with_one_match_is_ours_and_keeps_its_id(
    transport: FakeGraph,
) -> None:
    found = [sent_item("<kept@outlook.example.com>", "Ana@B.example.com", subject="RE:  hello ")]
    transport.route = fallback_route(found)
    sender = sender_of(transport)
    probe = SentProbe("<ours@send.example.com>", "ana@b.example.com", NOW, "Hello")

    assert sender.find_sent(probe) is True
    assert sender.provider_id_of(probe) == "<kept@outlook.example.com>"
    assert sender.provider_id_of(probe) is None  # handed over once


def test_one_match_with_more_pages_behind_it_cannot_be_told(transport: FakeGraph) -> None:
    found = [sent_item("<kept@outlook.example.com>", "ana@b.example.com")]
    transport.route = fallback_route(found, **{"@odata.nextLink": f"{SENT}?$skiptoken=2"})
    sender = sender_of(transport)
    probe = SentProbe("<ours@send.example.com>", "ana@b.example.com", NOW, "Hello")

    assert sender.find_sent(probe) is None
    assert sender.provider_id_of(probe) is None


def test_a_probe_without_a_subject_does_not_search_by_recipient(transport: FakeGraph) -> None:
    transport.route = fallback_route([sent_item("<a@x.example.com>", "ana@b.example.com")])

    probe = SentProbe("<ours@send.example.com>", "ana@b.example.com", NOW)

    assert sender_of(transport).find_sent(probe) is False


# --- a 401 drops the cached token --------------------------------------------------------------


def live_sender(settings: Settings, transport: FakeGraph, tmp_path):
    return sender_for(
        "live", gate_complete=True, outbox=tmp_path, settings=settings, http=transport.client
    )


def test_a_401_drops_the_cached_token_and_the_send_is_tried_once_more(
    transport: FakeGraph, settings_microsoft: Settings, tmp_path
) -> None:
    answers = iter([401, 202])
    transport.route = lambda request: httpx.Response(next(answers))

    result = live_sender(settings_microsoft, transport, tmp_path).send(plain_email())

    assert result == Accepted(provider_id=None)
    assert len(transport.calls()) == 2
    assert len([r for r in transport.requests if r.url.host == "login.microsoftonline.com"]) == 2


def test_a_second_401_is_a_soft_rejection_and_nothing_is_posted_a_third_time(
    transport: FakeGraph, settings_microsoft: Settings, tmp_path
) -> None:
    transport.route = lambda request: graph_error(401, "InvalidAuthenticationToken")

    result = live_sender(settings_microsoft, transport, tmp_path).send(plain_email())

    assert result == Rejected(code=401, permanent=False)
    assert len(transport.calls()) == 2


# --- wiring and secrets -------------------------------------------------------------------------


def test_live_with_gate_complete_returns_the_provider_sender(
    world: World, settings_microsoft: Settings, tmp_path
) -> None:
    world.open_gate()

    sender = sender_for(
        "live",
        gate_complete=True,
        outbox=tmp_path,
        settings=settings_microsoft,
        http=httpx.Client(),
    )

    assert isinstance(sender, GraphSender)
    mailbox = set_send_mode(
        world.db,
        world.mailbox.id,
        "live",
        actor="owner",
        unsubscribe_base_url=BASE_URL,
        settings=settings_microsoft,
    )
    assert mailbox.send_mode == "live"


def test_live_without_a_provider_has_no_sender(
    world: World, settings_microsoft: Settings, tmp_path
) -> None:
    none = settings_microsoft.model_copy(update={"mail_provider": "none"})

    for settings in (None, none):
        with pytest.raises(LiveSenderUnavailable):
            sender_for("live", gate_complete=True, outbox=tmp_path, settings=settings)


def test_the_mail_reader_comes_from_the_provider(settings_microsoft: Settings) -> None:
    settings = settings_microsoft.model_copy(update={"mail_reader": "provider"})

    reader = build_mail_reader(settings, MemoryCursor(), http=httpx.Client())

    assert isinstance(reader, GraphMailReader)
    with pytest.raises(ValueError, match="cursor store"):
        build_mail_reader(settings)
    none = settings.model_copy(update={"mail_provider": "none"})
    with pytest.raises(ValueError, match="no mail reader"):
        build_mail_reader(none, MemoryCursor())
    assert isinstance(microsoft_reader(settings, httpx.Client(), MemoryCursor()), GraphMailReader)


def test_the_sender_gets_its_token_once_for_many_calls(
    transport: FakeGraph, settings_microsoft: Settings, tmp_path
) -> None:
    transport.route = lambda request: httpx.Response(202)
    sender = sender_for(
        "live",
        gate_complete=True,
        outbox=tmp_path,
        settings=settings_microsoft,
        http=transport.client,
    )

    for _ in range(3):
        sender.send(plain_email())

    tokens = [r for r in transport.requests if r.url.host == "login.microsoftonline.com"]
    assert len(tokens) == 1
    assert str(tokens[0].url) == f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token"
    assert all(r.headers["Authorization"] == f"Bearer {TOKEN}" for r in transport.calls())


def test_secrets_are_absent_from_settings_repr_and_validation_errors() -> None:
    url = "postgresql+psycopg://u:p@127.0.0.1:5432/db"
    settings = Settings(
        database_url=url,
        mail_provider="microsoft",
        mail_tenant=TENANT,
        mail_client_id=CLIENT_ID,
        mail_client_secret=SecretStr(SECRET),
        mail_user=USER,
        _env_file=None,
    )
    assert SECRET not in repr(settings)
    assert SECRET not in str(settings)
    assert settings.mail_client_secret.get_secret_value() == SECRET

    with pytest.raises(ValidationError) as missing:
        Settings(
            database_url=url,
            mail_provider="microsoft",
            mail_client_secret=SecretStr(SECRET),
            _env_file=None,
        )
    with pytest.raises(ValidationError) as bad_tenant:
        Settings(
            database_url=url,
            mail_tenant="a/../b",
            mail_client_secret=SecretStr(SECRET),
            _env_file=None,
        )
    for failure in (missing, bad_tenant):
        assert SECRET not in str(failure.value)
        assert SECRET not in repr(failure.value)
    assert "NOD_MAIL_USER" in str(missing.value)


def test_a_failed_token_request_leaks_neither_secret_nor_reply(
    caplog: pytest.LogCaptureFixture, settings_microsoft: Settings, tmp_path
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid_client", "error_description": SECRET})

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    sender = sender_for(
        "live", gate_complete=True, outbox=tmp_path, settings=settings_microsoft, http=client
    )

    with caplog.at_level(logging.DEBUG):
        result = sender.send(plain_email())

    assert result == Rejected(code=401, permanent=False)
    assert "status=401" in caplog.text
    assert SECRET not in caplog.text
    assert "invalid_client" not in caplog.text


def test_the_worker_builds_the_provider_reader_with_the_mailbox_cursor(
    world: World, settings_microsoft: Settings
) -> None:
    from nod.worker.jobs import build_jobs

    settings = settings_microsoft.model_copy(update={"mail_reader": "provider"})

    names = [job.name for job in build_jobs(settings, world.factory)]

    assert "inbox" in names and "read_sent" in names


def test_send_as_denied_three_times_pauses_the_mailbox_and_discards_no_lead(
    world: World, transport: FakeGraph, settings_microsoft: Settings
) -> None:
    messages = [world.message() for _ in range(3)]
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")
    world.open_gate()
    transport.route = lambda request: graph_error(403, "ErrorSendAsDenied")

    counts = world.tick(sender_factory=live_factory(settings_microsoft, transport))

    assert counts["rejected"] == 3
    assert world.mailbox_row().send_status == "paused"
    assert world.mailbox_row().consecutive_send_errors == 3
    for message in messages:
        assert world.stored(message).status == "scheduled"  # retried later, not bounced
    with world.factory() as db:
        assert db.scalar(select(func.count(Suppression.id))) == 0
    assert "message.bounced" not in world.audit_actions()


def test_an_invalid_recipient_is_a_hard_bounce_that_suppresses_the_address(
    world: World, transport: FakeGraph, settings_microsoft: Settings
) -> None:
    message = world.message()
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")
    world.open_gate()
    transport.route = lambda request: graph_error(400, "ErrorInvalidRecipients")

    world.tick(sender_factory=live_factory(settings_microsoft, transport))

    assert world.stored(message).status == "bounced"
    with world.factory() as db:
        assert db.scalar(select(func.count(Suppression.id))) == 1
    assert world.mailbox_row().consecutive_send_errors == 0

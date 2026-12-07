"""The Gmail sender, against httpx.MockTransport (no network)."""

import base64
import json
import logging
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fixtures.gmail import (
    GMAIL,
    KEY_MARKER,
    TOKEN,
    USER,
    FakeGmail,
    gmail_error,
    key_body,
    listing,
    metadata,
    sender_of,
)
from fixtures.graph import MemoryCursor, email_for, plain_email
from fixtures.pipeline import BASE_URL
from fixtures.send_world import NOW, World
from pydantic import ValidationError
from sqlalchemy import func, select

from nod.adapters.mail_google import GmailMailReader, GmailSender
from nod.adapters.mail_reader import IncomingMail, build_mail_reader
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


def test_send_posts_raw_base64url_with_our_headers_intact(world: World, gmail: FakeGmail) -> None:
    message, email = email_for(world)
    gmail.route = lambda request: httpx.Response(200, json={"id": "18c0ffee", "threadId": "t1"})

    result = sender_of(gmail).send(email)

    assert result == Accepted(provider_id="18c0ffee")
    [request] = gmail.calls()
    assert request.method == "POST"
    assert str(request.url) == f"{GMAIL}/messages/send"
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    body = json.loads(request.content)
    assert set(body) == {"raw"}
    assert "=" not in body["raw"] and "+" not in body["raw"] and "/" not in body["raw"]
    mime = base64.urlsafe_b64decode(body["raw"] + "=" * (-len(body["raw"]) % 4))
    assert mime == email.as_bytes()
    assert f"Message-ID: {message.message_id_smtp}".encode() in mime
    assert b"List-Unsubscribe:" in mime
    assert b"List-Unsubscribe-Post: List-Unsubscribe=One-Click" in mime


def test_200_is_accepted_with_the_provider_id_and_429_is_a_soft_rejection(
    gmail: FakeGmail,
) -> None:
    sender = sender_of(gmail)
    gmail.route = lambda request: httpx.Response(200, json={"id": "abc123"})
    assert sender.send(plain_email()) == Accepted(provider_id="abc123")

    gmail.route = lambda request: httpx.Response(200, json={"threadId": "no-id"})
    assert sender.send(plain_email()) == Accepted(provider_id=None)

    gmail.route = lambda request: gmail_error(429, "rateLimitExceeded", **{"Retry-After": "7"})
    assert sender.send(plain_email()) == Rejected(code=429, permanent=False)


@pytest.mark.parametrize(
    ("status", "reason", "domain", "permanent"),
    [
        (400, "invalidArgument", "global", True),
        (400, "invalidArgument", "gmail", False),
        (400, "failedPrecondition", "global", False),
        (400, "badRequest", "global", False),
        (403, "insufficientPermissions", "global", False),
        (403, "dailyLimitExceeded", "usageLimits", False),
        (403, "invalidArgument", "global", False),
        (404, "notFound", "global", False),
        (401, "authError", "global", False),
        (413, "invalidArgument", "global", False),
        (408, "backendError", "global", False),
        (429, "rateLimitExceeded", "usageLimits", False),
        (429, "userRateLimitExceeded", "usageLimits", False),
        (500, "backendError", "global", False),
        (503, "backendError", "global", False),
    ],
)
def test_the_status_and_reason_decide_whether_a_rejection_is_permanent(
    gmail: FakeGmail, status: int, reason: str, domain: str, permanent: bool
) -> None:
    gmail.route = lambda request: gmail_error(status, reason, domain)

    result = sender_of(gmail).send(plain_email())

    assert result == Rejected(code=status, permanent=permanent)


def test_an_error_body_that_is_not_json_is_a_soft_rejection(gmail: FakeGmail) -> None:
    gmail.route = lambda request: httpx.Response(400, text="invalidArgument")

    assert sender_of(gmail).send(plain_email()) == Rejected(code=400, permanent=False)


def test_the_message_text_never_decides(gmail: FakeGmail) -> None:
    body = {"error": {"code": 400, "message": "invalidArgument Invalid To header", "errors": []}}
    gmail.route = lambda request: httpx.Response(400, json=body)

    assert sender_of(gmail).send(plain_email()) == Rejected(code=400, permanent=False)


def test_a_reply_that_is_not_a_plain_accept_is_uncertain(gmail: FakeGmail) -> None:
    gmail.route = lambda request: httpx.Response(202, json={})

    assert sender_of(gmail).send(plain_email()) == Uncertain("status")


def test_timeout_is_uncertain_and_find_sent_confirms_it(world: World, gmail: FakeGmail) -> None:
    message, email = email_for(world)
    sender = sender_of(gmail)

    def timing_out(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    gmail.route = timing_out
    assert sender.send(email) == Uncertain("transport")

    gmail.route = lambda request: httpx.Response(200, json=listing("m1"))
    assert sender.find_sent(SentProbe(message.message_id_smtp)) is True
    lookup = gmail.calls()[-1]
    assert lookup.url.path == "/gmail/v1/users/me/messages"
    bare = message.message_id_smtp.strip("<>")
    assert lookup.url.params["q"] == f"in:sent rfc822msgid:{bare}"
    assert lookup.url.params["maxResults"] == "2"


def test_a_connection_error_is_uncertain_too(gmail: FakeGmail) -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    gmail.route = refused

    assert sender_of(gmail).send(plain_email()) == Uncertain("transport")


def test_a_token_that_cannot_be_had_is_a_soft_rejection_and_nothing_is_posted(
    gmail: FakeGmail,
) -> None:
    def no_token() -> str:
        raise OAuthError("the token request failed")

    sender = GmailSender(gmail.client, no_token)

    assert sender.send(plain_email()) == Rejected(code=401, permanent=False)
    assert gmail.requests == []


def test_find_sent_says_false_when_nothing_is_there_and_none_when_it_cannot_tell(
    gmail: FakeGmail,
) -> None:
    sender = sender_of(gmail)
    probe = SentProbe("<abc@send.example.com>")

    gmail.route = lambda request: httpx.Response(200, json=listing())
    assert sender.find_sent(probe) is False

    gmail.route = lambda request: httpx.Response(200, json=listing("a", "b"))
    assert sender.find_sent(probe) is None  # two copies under one id: which is ours?
    gmail.route = lambda request: gmail_error(503)
    assert sender.find_sent(probe) is None
    gmail.route = lambda request: httpx.Response(200, text="not json")
    assert sender.find_sent(probe) is None
    gmail.route = lambda request: httpx.Response(200, json={"messages": "unexpected"})
    assert sender.find_sent(probe) is None


def test_an_id_that_cannot_go_in_a_query_is_not_looked_for(gmail: FakeGmail) -> None:
    gmail.route = lambda request: httpx.Response(200, json=listing())

    assert sender_of(gmail).find_sent(SentProbe("<a b@x.example.com> OR in:inbox")) is None
    assert gmail.calls() == []


def test_a_provider_error_logs_type_and_status_never_the_address_or_the_query(
    caplog: pytest.LogCaptureFixture, gmail: FakeGmail
) -> None:
    gmail.route = lambda request: gmail_error(400, "invalidArgument")
    sender = sender_of(gmail)

    with caplog.at_level(logging.DEBUG):
        sender.send(plain_email())
        gmail.route = lambda request: gmail_error(503)
        sender.find_sent(
            SentProbe("<abc@send.example.com>", "ana@brandco.example.com", NOW, "Quarterly")
        )

    assert "status=400" in caplog.text
    assert "status=503" in caplog.text
    for secret in ("ana@", "brandco", TOKEN, "failed for", "rfc822msgid", "abc@send", "Quarterly"):
        assert secret not in caplog.text


def test_the_http_client_does_not_log_the_request_urls(
    caplog: pytest.LogCaptureFixture, gmail: FakeGmail
) -> None:
    gmail.route = lambda request: httpx.Response(200, json=listing())

    with caplog.at_level(logging.DEBUG):
        sender_of(gmail).find_sent(SentProbe("<abc@send.example.com>"))

    assert "rfc822msgid" not in caplog.text and "gmail.googleapis.com" not in caplog.text


# --- the provider rewrote our Message-ID ---------------------------------------


REWRITTEN = "<rewritten-1@mail.gmail.example.com>"
WINDOW_MS = 1_793_000_000_000


def live_factory(provider: Settings, gmail: FakeGmail):
    def factory(mode, *, gate_complete, outbox, settings=None, mailbox=None):
        # `settings` is the send path's; the provider's are used instead.
        return sender_for(
            mode,
            gate_complete=gate_complete,
            outbox=outbox,
            settings=provider,
            http=gmail.client,
            mailbox=mailbox,
        )

    return factory


def make_uncertain(world: World) -> Message:
    message = world.message(status="uncertain", sent_at=None)
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")
    world.open_gate()
    return message


def test_a_rewritten_message_id_still_pairs_the_reply_and_resolves_uncertain(
    world: World, gmail: FakeGmail, settings_google: Settings
) -> None:
    message = make_uncertain(world)
    address = world.contact_of(message).email

    def route(request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("q", "")
        if "rfc822msgid:" in query:
            return httpx.Response(200, json=listing())  # not under our id: Gmail rewrote it
        if request.url.path.endswith("/messages"):
            return httpx.Response(200, json=listing("found-1"))
        assert request.url.params["format"] == "metadata"
        return httpx.Response(
            200,
            json=metadata("found-1", REWRITTEN, address.upper(), WINDOW_MS, message.subject),
        )

    gmail.route = route

    counts = resolve_uncertain(
        world.factory,
        settings=settings_google,
        sender_factory=live_factory(settings_google, gmail),
    )

    assert counts == {"resolved": 1, "unresolved": 0}
    stored = world.stored(message)
    assert stored.status == "sent"
    assert stored.provider_id == REWRITTEN
    search = next(r for r in gmail.calls() if "subject:" in r.url.params.get("q", ""))
    query = search.url.params["q"]
    assert query.startswith(f"in:sent to:{address} subject:") and " after:" in query
    assert " before:" in query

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
    world: World, gmail: FakeGmail, settings_google: Settings
) -> None:
    message = make_uncertain(world)
    gmail.route = lambda request: httpx.Response(200, json=listing("m1"))

    resolve_uncertain(
        world.factory,
        settings=settings_google,
        sender_factory=live_factory(settings_google, gmail),
    )

    assert world.stored(message).status == "sent"
    assert world.stored(message).provider_id is None
    assert len(gmail.calls()) == 1  # no fallback search


PROBE = SentProbe("<ours@send.example.com>", "ana@b.example.com", NOW, "Hello")


def fallback_route(found: dict, item: dict | None = None):
    """Nothing under our id; `found` for the recipient-and-time search, `item` as its metadata."""

    def route(request: httpx.Request) -> httpx.Response:
        if "rfc822msgid:" in request.url.params.get("q", ""):
            return httpx.Response(200, json=listing())
        if request.url.path.endswith("/messages"):
            return httpx.Response(200, json=found)
        assert item is not None
        return httpx.Response(200, json=item)

    return route


def test_two_candidates_in_the_window_cannot_be_told_apart(gmail: FakeGmail) -> None:
    gmail.route = fallback_route(listing("a", "b"))
    sender = sender_of(gmail)

    assert sender.find_sent(PROBE) is None
    assert sender.provider_id_of(PROBE) is None


def test_nothing_in_the_window_for_that_recipient_is_not_sent(gmail: FakeGmail) -> None:
    gmail.route = fallback_route(listing())
    sender = sender_of(gmail)

    assert sender.find_sent(PROBE) is False
    assert sender.find_sent(SentProbe("<o@send.example.com>")) is False  # no recipient to search by


def test_the_same_recipient_with_another_subject_is_not_recognised_as_ours(
    gmail: FakeGmail,
) -> None:
    other = metadata("x", "<a@x.example.com>", "ana@b.example.com", WINDOW_MS, "Other")
    gmail.route = fallback_route(listing("x"), other)
    sender = sender_of(gmail)

    assert sender.find_sent(PROBE) is None
    assert sender.provider_id_of(PROBE) is None


def test_a_loose_hit_for_another_recipient_is_not_recognised_as_ours(gmail: FakeGmail) -> None:
    other = metadata("x", "<a@x.example.com>", "someone.else@b.example.com", WINDOW_MS)
    gmail.route = fallback_route(listing("x"), other)

    assert sender_of(gmail).find_sent(PROBE) is None


def test_the_same_recipient_and_subject_with_one_match_is_ours_and_keeps_its_id(
    gmail: FakeGmail,
) -> None:
    mine = metadata("x", "<kept@gmail.example.com>", "Ana@B.example.com", WINDOW_MS, "RE:  hello ")
    gmail.route = fallback_route(listing("x"), mine)
    sender = sender_of(gmail)

    assert sender.find_sent(PROBE) is True
    assert sender.provider_id_of(PROBE) == "<kept@gmail.example.com>"
    assert sender.provider_id_of(PROBE) is None  # handed over once
    query = gmail.calls()[1].url.params["q"]
    assert 'subject:"Hello"' in query and "to:ana@b.example.com" in query
    assert gmail.calls()[1].url.params["maxResults"] == "2"


def test_the_search_window_is_the_attempt_minus_thirty_and_plus_ten_minutes(
    gmail: FakeGmail,
) -> None:
    gmail.route = fallback_route(listing())

    sender_of(gmail).find_sent(PROBE)

    query = gmail.calls()[1].url.params["q"]
    stamp = int(NOW.timestamp())
    assert f"after:{stamp - 30 * 60}" in query and f"before:{stamp + 10 * 60}" in query


def test_one_match_with_more_pages_behind_it_cannot_be_told(gmail: FakeGmail) -> None:
    gmail.route = fallback_route(listing("x", nextPageToken="more"))

    assert sender_of(gmail).find_sent(PROBE) is None
    gmail.route = fallback_route(listing(nextPageToken="more"))
    assert sender_of(gmail).find_sent(PROBE) is None


def test_a_probe_without_a_subject_does_not_search_by_recipient(gmail: FakeGmail) -> None:
    gmail.route = fallback_route(listing("x"))

    probe = SentProbe("<ours@send.example.com>", "ana@b.example.com", NOW)

    assert sender_of(gmail).find_sent(probe) is False
    assert len(gmail.calls()) == 1


def test_a_quote_in_the_subject_or_an_operator_in_the_address_stays_out_of_the_query(
    gmail: FakeGmail,
) -> None:
    gmail.route = fallback_route(listing())
    sender = sender_of(gmail)

    sender.find_sent(SentProbe("<o@send.example.com>", "ana@b.example.com", NOW, 'Say "hi" now'))
    assert 'subject:"Say hi now"' in gmail.calls()[1].url.params["q"]

    before = len(gmail.calls())
    odd = SentProbe("<o@send.example.com>", "ana@b.example.com OR in:inbox", NOW, "Hello")
    assert sender.find_sent(odd) is None
    assert len(gmail.calls()) == before + 1  # only the lookup by id went out


# --- a 401 drops the cached token --------------------------------------------------------------


def live_sender(settings: Settings, gmail: FakeGmail, tmp_path):
    return sender_for(
        "live", gate_complete=True, outbox=tmp_path, settings=settings, http=gmail.client
    )


def test_a_401_drops_the_cached_token_and_the_send_is_tried_once_more(
    gmail: FakeGmail, settings_google: Settings, tmp_path
) -> None:
    answers = iter([401, 200])
    gmail.route = lambda request: httpx.Response(next(answers), json={"id": "g1"})

    result = live_sender(settings_google, gmail, tmp_path).send(plain_email())

    assert result == Accepted(provider_id="g1")
    assert len(gmail.calls()) == 2
    assert len(gmail.token_requests()) == 2


def test_a_second_401_is_a_soft_rejection_and_nothing_is_posted_a_third_time(
    gmail: FakeGmail, settings_google: Settings, tmp_path
) -> None:
    gmail.route = lambda request: gmail_error(401, "authError")

    result = live_sender(settings_google, gmail, tmp_path).send(plain_email())

    assert result == Rejected(code=401, permanent=False)
    assert len(gmail.calls()) == 2


# --- wiring and secrets -------------------------------------------------------------------------


def test_live_with_gate_complete_returns_the_provider_sender(
    world: World, settings_google: Settings, tmp_path
) -> None:
    world.open_gate()

    sender = sender_for(
        "live",
        gate_complete=True,
        outbox=tmp_path,
        settings=settings_google,
        http=httpx.Client(),
    )

    assert isinstance(sender, GmailSender)
    mailbox = set_send_mode(
        world.db,
        world.mailbox.id,
        "live",
        actor="owner",
        unsubscribe_base_url=BASE_URL,
        settings=settings_google,
    )
    assert mailbox.send_mode == "live"


def test_live_without_a_service_account_has_no_sender(settings_google: Settings, tmp_path) -> None:
    broken = settings_google.model_copy(update={"mail_service_account_json": None})

    with pytest.raises(ValueError, match="no service account"):
        sender_for("live", gate_complete=True, outbox=tmp_path, settings=broken)
    with pytest.raises(LiveSenderUnavailable):
        sender_for("live", gate_complete=True, outbox=tmp_path, settings=None)


def test_the_mail_reader_comes_from_the_provider(settings_google: Settings) -> None:
    settings = settings_google.model_copy(update={"mail_reader": "provider"})

    reader = build_mail_reader(settings, MemoryCursor(), http=httpx.Client())

    assert isinstance(reader, GmailMailReader)
    with pytest.raises(ValueError, match="cursor store"):
        build_mail_reader(settings)


def test_the_sender_gets_its_token_once_for_many_calls(
    gmail: FakeGmail, settings_google: Settings, tmp_path
) -> None:
    gmail.route = lambda request: httpx.Response(200, json={"id": "g1"})
    sender = live_sender(settings_google, gmail, tmp_path)

    for _ in range(3):
        sender.send(plain_email())

    [token_request] = gmail.token_requests()
    assert str(token_request.url) == "https://oauth2.googleapis.com/token"
    form = parse_qs(token_request.content.decode())
    assert form["grant_type"] == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]
    assert urlsplit(str(token_request.url)).hostname == "oauth2.googleapis.com"
    assert all(r.headers["Authorization"] == f"Bearer {TOKEN}" for r in gmail.calls())


def test_the_key_and_the_token_are_absent_from_settings_repr_and_validation_errors(
    settings_google: Settings,
) -> None:
    assert KEY_MARKER not in repr(settings_google) and key_body() not in repr(settings_google)
    assert KEY_MARKER not in str(settings_google)

    with pytest.raises(ValidationError) as missing:
        Settings(
            database_url="postgresql+psycopg://u:p@127.0.0.1:5432/db",
            mail_provider="google",
            mail_user=USER,
            _env_file=None,
        )
    assert "NOD_MAIL_SERVICE_ACCOUNT_JSON" in str(missing.value)
    assert KEY_MARKER not in str(missing.value) and key_body() not in repr(missing.value)


def test_a_failed_token_request_leaks_neither_key_nor_reply(
    caplog: pytest.LogCaptureFixture, settings_google: Settings, tmp_path
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"error": "invalid_grant", "error_description": "Invalid email or User ID"}
        )

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    sender = sender_for(
        "live", gate_complete=True, outbox=tmp_path, settings=settings_google, http=client
    )

    with caplog.at_level(logging.DEBUG):
        result = sender.send(plain_email())

    assert result == Rejected(code=401, permanent=False)
    assert "status=400" in caplog.text
    for secret in ("invalid_grant", "Invalid email", KEY_MARKER, key_body(), "assertion"):
        assert secret not in caplog.text


def test_the_worker_builds_the_provider_reader_with_the_mailbox_cursor(
    world: World, settings_google: Settings
) -> None:
    from nod.worker.jobs import build_jobs

    settings = settings_google.model_copy(update={"mail_reader": "provider"})

    names = [job.name for job in build_jobs(settings, world.factory)]

    assert "inbox" in names and "read_sent" in names


def test_a_wrong_mailbox_three_times_pauses_the_mailbox_and_discards_no_lead(
    world: World, gmail: FakeGmail, settings_google: Settings
) -> None:
    messages = [world.message() for _ in range(3)]
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")
    world.open_gate()
    gmail.route = lambda request: gmail_error(403, "insufficientPermissions")

    counts = world.tick(sender_factory=live_factory(settings_google, gmail))

    assert counts["rejected"] == 3
    assert world.mailbox_row().send_status == "paused"
    assert world.mailbox_row().consecutive_send_errors == 3
    for message in messages:
        assert world.stored(message).status == "scheduled"  # retried later, not bounced
    with world.factory() as db:
        assert db.scalar(select(func.count(Suppression.id))) == 0
    assert "message.bounced" not in world.audit_actions()


def test_an_invalid_recipient_is_a_hard_bounce_that_suppresses_the_address(
    world: World, gmail: FakeGmail, settings_google: Settings
) -> None:
    message = world.message()
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")
    world.open_gate()
    gmail.route = lambda request: gmail_error(400, "invalidArgument")

    world.tick(sender_factory=live_factory(settings_google, gmail))

    assert world.stored(message).status == "bounced"
    with world.factory() as db:
        assert db.scalar(select(func.count(Suppression.id))) == 1
    assert world.mailbox_row().consecutive_send_errors == 0

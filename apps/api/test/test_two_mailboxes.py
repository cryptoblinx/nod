"""Two mailboxes in one engine: each mail leaves from, and is looked for in, its own mailbox, and
every mailbox that is not disabled is read with its own cursors.

Nothing here reaches a provider: Graph and Gmail are httpx mock transports.
"""

import logging
from datetime import timedelta
from email.message import EmailMessage
from urllib.parse import parse_qs, unquote

import httpx
import jwt
import pytest
from fixtures import gmail as gmail_fixtures
from fixtures.graph import GRAPH, USER, FakeGraph, graph_error, plain_email, sent_item
from fixtures.pipeline import make_campaign, make_mailbox
from fixtures.send_world import NOW, RAMP_START, World
from sqlalchemy import select

from nod.adapters import http as http_module
from nod.adapters.sender import Accepted, sender_for
from nod.config import Settings
from nod.db.models import Mailbox, Message, Reply
from nod.domain.sending.send import resolve_uncertain
from nod.worker.cursors import MailboxCursorStore
from nod.worker.jobs import build_jobs
from nod.worker.scheduler import JobIncomplete

SECOND = "sender2@send.example.com"
THIRD = "sender3@send.example.com"


def second_world(world: World, *, send_mode: str = "dry_run", campaign: str = "us-b") -> World:
    """A second mailbox with its own campaign, in the same database as `world`."""
    mailbox = make_mailbox(world.db, ramp_start=RAMP_START, send_mode=send_mode)
    campaign = make_campaign(world.db, mailbox=mailbox, name=campaign)
    world.db.commit()
    other = World(world.db, world.engine, mailbox, campaign, world.footer, world.settings)
    # Contacts of the worlds never share an address, and every message stays due (World.message
    # schedules it `100 - count` minutes ago).
    other.count = 30 * (mailbox.id - 1)
    return other


def user_of(request: httpx.Request) -> str:
    return unquote(request.url.path).split("/users/", 1)[1].split("/", 1)[0]


def users_asked(transport: FakeGraph, part: str = "") -> list[str]:
    return [user_of(r) for r in transport.calls() if part in unquote(str(r.url))]


def live_factory(provider: Settings, transport: FakeGraph):
    def factory(mode, *, gate_complete, outbox, settings=None, mailbox=None):
        return sender_for(
            mode,
            gate_complete=gate_complete,
            outbox=outbox,
            settings=provider,
            http=transport.client,
            mailbox=mailbox,
        )

    return factory


# --- sending ---------------------------------------------------------------------------------


def test_the_microsoft_sender_acts_as_the_mailbox_it_is_given(
    transport: FakeGraph, settings_microsoft: Settings, tmp_path
) -> None:
    transport.route = lambda request: httpx.Response(202)
    sender = sender_for(
        "live",
        gate_complete=True,
        outbox=tmp_path,
        settings=settings_microsoft,
        http=transport.client,
        mailbox=SECOND,
    )

    assert sender.send(plain_email()) == Accepted(provider_id=None)

    [request] = transport.calls()
    assert str(request.url) == f"{GRAPH}/users/{SECOND}/sendMail"


def test_without_a_mailbox_the_sender_is_the_configured_one(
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

    sender.send(plain_email())

    assert users_asked(transport) == [USER]


def test_the_google_sender_asks_its_token_for_the_mailbox_it_is_given(
    gmail: gmail_fixtures.FakeGmail, settings_google: Settings, tmp_path
) -> None:
    gmail.route = lambda request: httpx.Response(200, json={"id": "g1"})
    for mailbox in (None, SECOND):
        sender = sender_for(
            "live",
            gate_complete=True,
            outbox=tmp_path,
            settings=settings_google,
            http=gmail.client,
            mailbox=mailbox,
        )
        sender.send(plain_email())

    subjects = []
    for request in gmail.token_requests():
        [assertion] = parse_qs(request.content.decode())["assertion"]
        subjects.append(jwt.decode(assertion, options={"verify_signature": False})["sub"])
    # One token per mailbox: a token of the first is never used to send as the second.
    assert subjects == [gmail_fixtures.USER, SECOND]


def test_each_message_leaves_from_its_own_mailbox(
    world: World, transport: FakeGraph, settings_microsoft: Settings
) -> None:
    other = second_world(world)
    first, second = world.message(), other.message()
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")
    world.open_gate()
    sent_as: dict[str, str] = {}

    def route(request: httpx.Request) -> httpx.Response:
        import base64
        from email import message_from_bytes

        mime = message_from_bytes(base64.b64decode(request.content))
        sent_as[str(mime["Message-ID"])] = user_of(request)
        return httpx.Response(202)

    transport.route = route

    counts = world.tick(sender_factory=live_factory(settings_microsoft, transport))

    assert counts["sent"] == 2
    assert sent_as == {
        first.message_id_smtp: world.mailbox.address,
        second.message_id_smtp: other.mailbox.address,
    }
    assert other.mailbox.address == SECOND


def test_a_dry_run_mailbox_sends_nothing_while_the_other_is_live(
    world: World, transport: FakeGraph, settings_microsoft: Settings
) -> None:
    other = second_world(world)
    live, dry = world.message(), other.message()
    world.sql(
        "UPDATE outreach.mailboxes SET send_mode = 'live' WHERE id = :id", id=world.mailbox.id
    )
    world.open_gate()
    transport.route = lambda request: httpx.Response(202)

    world.tick(sender_factory=live_factory(settings_microsoft, transport))

    assert users_asked(transport) == [world.mailbox.address]  # nothing left as the second
    assert world.stored(live).status == world.stored(dry).status == "sent"
    assert len(world.emls()) == 1  # the dry-run one is a file in the outbox


def test_an_uncertain_message_is_looked_for_in_its_own_mailbox(
    world: World, transport: FakeGraph, settings_microsoft: Settings
) -> None:
    other = second_world(world)
    message = other.message(status="uncertain", sent_at=None)
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")
    world.open_gate()
    transport.route = lambda request: httpx.Response(
        200, json={"value": [sent_item(message.message_id_smtp, "x@y.example.com")]}
    )

    counts = resolve_uncertain(
        world.factory,
        settings=settings_microsoft,
        sender_factory=live_factory(settings_microsoft, transport),
    )

    assert counts == {"resolved": 1, "unresolved": 0}
    assert users_asked(transport) == [SECOND]


def test_a_single_mailbox_sends_as_its_own_address_whatever_the_default_is(
    world: World, transport: FakeGraph, settings_microsoft: Settings
) -> None:
    """NOD_MAIL_USER is only the default: the row's address decides, with one mailbox too."""
    provider = settings_microsoft.model_copy(update={"mail_user": "default@send.example.com"})
    world.message()
    world.sql("UPDATE outreach.mailboxes SET send_mode = 'live'")
    world.open_gate()
    transport.route = lambda request: httpx.Response(202)

    world.tick(sender_factory=live_factory(provider, transport))

    assert users_asked(transport) == [world.mailbox.address]


# --- reading: cursors ------------------------------------------------------------------------


def test_each_mailbox_keeps_its_own_inbox_cursor(world: World) -> None:
    other = second_world(world)
    first = MailboxCursorStore(world.factory, world.mailbox.id)
    second = MailboxCursorStore(world.factory, other.mailbox.id)

    second.set("cursor-of-the-second")

    assert first.get() is None and first.written_at() is None
    assert second.get() == "cursor-of-the-second" and second.written_at() is not None
    first.set("cursor-of-the-first")
    assert second.get() == "cursor-of-the-second"
    # With no mailbox named, the store is the reading mailbox's, as the dry-run reader needs.
    assert MailboxCursorStore(world.factory).get() == "cursor-of-the-first"


def test_a_cursor_store_of_a_mailbox_that_is_gone_reads_nothing_and_writes_nothing(
    world: World,
) -> None:
    store = MailboxCursorStore(world.factory, 9_999)
    store.set("x")
    assert store.get() is None and store.written_at() is None


# --- reading: the jobs -----------------------------------------------------------------------


def reply_to(message: Message, address: str, name: str) -> bytes:
    mail = EmailMessage()
    mail["Message-ID"] = f"<{name}@client.example.com>"
    mail["In-Reply-To"] = message.message_id_smtp
    mail["From"] = address
    mail["Subject"] = "Re: your opening"
    mail.set_content("Tell me more.")
    return mail.as_bytes()


class TwoInboxes:
    """Graph for several mailboxes: an inbox per user, each with its own delta link."""

    def __init__(self) -> None:
        self.inbox: dict[str, dict[str, bytes]] = {}  # user -> item id -> the mail
        self.sent: dict[str, list[dict]] = {}
        self.failing: set[str] = set()

    def link(self, user: str) -> str:
        return f"{GRAPH}/users/{user}/mailFolders/inbox/messages/delta?$deltatoken={user}"

    def route(self, request: httpx.Request) -> httpx.Response:
        user, url = user_of(request), unquote(str(request.url))
        if user in self.failing:
            return graph_error(403, "ErrorAccessDenied")
        if url.endswith("/$value"):
            item_id = url.rsplit("/messages/", 1)[1].removesuffix("/$value")
            return httpx.Response(200, content=self.inbox[user][item_id])
        if "/mailFolders/inbox/messages/delta" in url:
            items = [
                {
                    "id": item_id,
                    "internetMessageId": f"<{item_id}@client.example.com>",
                    "receivedDateTime": "2026-11-03T17:00:00Z",
                }
                for item_id in self.inbox.get(user, {})
                if "$deltatoken" not in url  # after the link there is nothing new
            ]
            return httpx.Response(200, json={"value": items, "@odata.deltaLink": self.link(user)})
        if "/mailFolders/junkemail/messages" in url:
            return httpx.Response(200, json={"value": []})
        if "/mailFolders/sentitems/messages" in url:
            return httpx.Response(200, json={"value": self.sent.get(user, [])})
        if "internetMessageHeaders" in url:
            return httpx.Response(200, json={"internetMessageHeaders": []})
        raise AssertionError(f"unexpected {url}")


@pytest.fixture
def graph(transport: FakeGraph, monkeypatch) -> TwoInboxes:
    """The worker's readers talk to the fake: the shared client is the mock transport's."""
    inboxes = TwoInboxes()
    transport.route = inboxes.route
    monkeypatch.setattr(http_module, "shared_http_client", lambda: transport.client)
    return inboxes


def reader_jobs(world: World, settings_microsoft: Settings) -> dict:
    settings = settings_microsoft.model_copy(update={"mail_reader": "provider"})
    return {job.name: job for job in build_jobs(settings, world.factory)}


def sent(world: World) -> Message:
    return world.message(status="sent", sent_at=NOW - timedelta(hours=1))


def cursor_of(world: World) -> str | None:
    with world.factory() as db:
        return db.get(Mailbox, world.mailbox.id).read_cursor


def replies(world: World) -> list[Reply]:
    with world.factory() as db:
        return list(db.scalars(select(Reply).order_by(Reply.id)))


def test_the_inbox_job_reads_every_mailbox_that_is_not_disabled(
    world: World, transport: FakeGraph, graph: TwoInboxes, settings_microsoft: Settings
) -> None:
    other = second_world(world)
    off = second_world(world, send_mode="disabled", campaign="us-c")
    one, two = sent(world), sent(other)
    graph.inbox = {
        world.mailbox.address: {"r1": reply_to(one, world.contact_of(one).email, "r1")},
        other.mailbox.address: {"r2": reply_to(two, other.contact_of(two).email, "r2")},
    }

    counts = reader_jobs(world, settings_microsoft)["inbox"].run(world.factory, NOW)

    assert counts == {"received": 2, "stored": 2, "failed": 0, "deferred": 0}
    assert {r.message_id for r in replies(world)} == {one.id, two.id}
    assert set(users_asked(transport)) == {world.mailbox.address, SECOND}
    assert off.mailbox.address == THIRD  # the disabled one was never asked
    # Each mailbox keeps its own place.
    assert cursor_of(world) == graph.link(world.mailbox.address)
    assert cursor_of(other) == graph.link(SECOND)
    assert cursor_of(off) is None


def test_a_mailbox_that_cannot_be_read_does_not_stop_the_other(
    world: World, transport: FakeGraph, graph: TwoInboxes, settings_microsoft: Settings, caplog
) -> None:
    other = second_world(world)
    two = sent(other)
    graph.failing = {world.mailbox.address}
    graph.inbox = {SECOND: {"r2": reply_to(two, other.contact_of(two).email, "r2")}}
    job = reader_jobs(world, settings_microsoft)["inbox"]

    with caplog.at_level(logging.WARNING), pytest.raises(JobIncomplete) as caught:
        job.run(world.factory, NOW)

    # The run is reported as failed, with what it did do.
    assert caught.value.reason == "mailbox_failed"
    assert caught.value.counts == {
        "received": 1,
        "stored": 1,
        "failed": 0,
        "deferred": 0,
        "mailboxes_failed": 1,
    }
    assert [r.message_id for r in replies(world)] == [two.id]
    assert cursor_of(world) is None and cursor_of(other) == graph.link(SECOND)
    # The log names the mailbox by id and the error by type; never an address.
    assert f"mailbox_id={world.mailbox.id}" in caplog.text
    assert "send.example.com" not in caplog.text


def test_one_mailbox_alone_that_cannot_be_read_fails_the_job_as_before(
    world: World, graph: TwoInboxes, settings_microsoft: Settings
) -> None:
    graph.failing = {world.mailbox.address}
    job = reader_jobs(world, settings_microsoft)["inbox"]

    with pytest.raises(Exception) as caught:  # noqa: PT011
        job.run(world.factory, NOW)

    assert not isinstance(caught.value, JobIncomplete)
    assert type(caught.value).__name__ == "GraphError"


def test_a_mailbox_added_while_the_worker_runs_is_read_on_the_next_run(
    world: World, transport: FakeGraph, graph: TwoInboxes, settings_microsoft: Settings
) -> None:
    job = reader_jobs(world, settings_microsoft)["inbox"]
    job.run(world.factory, NOW)
    assert set(users_asked(transport)) == {world.mailbox.address}

    other = second_world(world)
    two = sent(other)
    graph.inbox = {SECOND: {"r2": reply_to(two, other.contact_of(two).email, "r2")}}
    counts = job.run(world.factory, NOW)

    assert counts["stored"] == 1
    assert SECOND in users_asked(transport)


def test_a_mailbox_switched_off_is_no_longer_read(
    world: World, transport: FakeGraph, graph: TwoInboxes, settings_microsoft: Settings
) -> None:
    other = second_world(world)
    job = reader_jobs(world, settings_microsoft)["inbox"]
    job.run(world.factory, NOW)
    world.sql(
        "UPDATE outreach.mailboxes SET send_mode = 'disabled' WHERE id = :id", id=other.mailbox.id
    )
    before = len(transport.calls())

    job.run(world.factory, NOW)

    assert set(users_asked(transport)[before:]) == {world.mailbox.address}


def test_the_sent_job_keeps_a_cursor_per_mailbox(
    world: World, transport: FakeGraph, graph: TwoInboxes, settings_microsoft: Settings
) -> None:
    second_world(world)
    graph.sent = {
        world.mailbox.address: [
            sent_item("<a@send.example.com>", "ana@b.example.com", "2026-11-03T10:00:00Z", "A")
        ],
        SECOND: [
            sent_item("<b@send.example.com>", "bob@b.example.com", "2026-11-03T11:30:00Z", "B")
        ],
    }

    counts = reader_jobs(world, settings_microsoft)["read_sent"].run(world.factory, NOW)

    assert counts == {"received": 2, "attended": 0, "failed": 0}
    with world.factory() as db:
        cursors = {row.address: row.sent_cursor for row in db.scalars(select(Mailbox)).all()}
    assert cursors == {
        world.mailbox.address: "2026-11-03T10:00:00Z",
        SECOND: "2026-11-03T11:30:00Z",
    }
    assert set(users_asked(transport, "sentitems")) == {world.mailbox.address, SECOND}


def test_the_sent_job_goes_on_when_one_mailbox_cannot_be_read(
    world: World, graph: TwoInboxes, settings_microsoft: Settings
) -> None:
    other = second_world(world)
    graph.failing = {world.mailbox.address}
    graph.sent = {
        SECOND: [sent_item("<b@send.example.com>", "bob@b.example.com", "2026-11-03T11:30:00Z")]
    }
    job = reader_jobs(world, settings_microsoft)["read_sent"]

    with pytest.raises(JobIncomplete) as caught:
        job.run(world.factory, NOW)

    assert caught.value.reason == "mailbox_failed"
    assert caught.value.counts["received"] == 1
    with world.factory() as db:
        assert db.get(Mailbox, other.mailbox.id).sent_cursor == "2026-11-03T11:30:00Z"
        assert db.get(Mailbox, world.mailbox.id).sent_cursor is None

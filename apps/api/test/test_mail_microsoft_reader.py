"""The Microsoft Graph reader (inbox delta, sent folder), against httpx.MockTransport."""

import hashlib
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from email.message import EmailMessage
from urllib.parse import unquote

import httpx
import pytest
from fixtures.graph import (
    DELTA,
    SENT,
    TOKEN,
    USER,
    FakeGraph,
    MemoryCursor,
    graph_error,
    sent_item,
)
from fixtures.send_world import NOW, World

from nod.adapters import mail_microsoft
from nod.adapters.mail_microsoft import GraphMailReader
from nod.worker.cursors import MailboxCursorStore
from nod.worker.jobs import _inbox

# --- reading: the inbox delta -----------------------------------------------------------------


def inbound(message_id: str, text: str = "Tell me more.") -> bytes:
    mail = EmailMessage()
    mail["Message-ID"] = message_id
    mail["In-Reply-To"] = "<ours@send.example.com>"
    mail["From"] = "ana@brandco.example.com"
    mail["Subject"] = "Re: hello"
    mail.set_content(text)
    return mail.as_bytes()


def item(item_id: str, received: str = "2026-11-03T17:00:00Z") -> dict:
    return {
        "id": item_id,
        "internetMessageId": f"<{item_id}@c.example.com>",
        "receivedDateTime": received,
    }


def reader_of(transport: FakeGraph, cursor: MemoryCursor | MailboxCursorStore) -> GraphMailReader:
    return GraphMailReader(transport.client, lambda: TOKEN, USER, cursor)


def inbox_route(pages: dict[str, dict], mail: Callable[[str], httpx.Response] | None = None):
    """Delta pages by URL prefix, and `/messages/<id>/$value` from `mail`."""

    def route(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/$value"):
            item_id = unquote(url.rsplit("/messages/", 1)[1].removesuffix("/$value"))
            return (
                mail(item_id)
                if mail
                else httpx.Response(200, content=inbound(f"<{item_id}@c.example.com>"))
            )
        for prefix, page in pages.items():
            if url.startswith(prefix):
                return httpx.Response(200, json=page)
        if "/mailFolders/junkemail/messages" in url:  # no bounce filed as junk
            return httpx.Response(200, json={"value": []})
        raise AssertionError(f"unexpected {url}")

    return route


LINK_1 = f"{DELTA}?$deltatoken=ONE"
LINK_2 = f"{DELTA}?$deltatoken=TWO"
NEXT = f"{DELTA}?$skiptoken=PAGE2"


def test_delta_cursor_is_opaque_and_stored_after_the_batch(
    world: World, transport: FakeGraph, frozen_clock
) -> None:
    store = MailboxCursorStore(world.factory)
    reader = reader_of(transport, store)
    transport.route = inbox_route(
        {
            f"{DELTA}?$skiptoken=PAGE2": {"value": [item("m3")], "@odata.deltaLink": LINK_1},
            f"{DELTA}?$select": {"value": [item("m1"), item("m2")], "@odata.nextLink": NEXT},
        }
    )

    mails = reader.fetch_new()

    assert [m.ack_token for m in mails] == ["m1", "m2", "m3"]
    assert mails[0].message_id_smtp == "<m1@c.example.com>"
    first = transport.calls()[0]
    assert first.url.params["$select"] == "id,internetMessageId,receivedDateTime"
    assert first.url.params["$filter"] == "receivedDateTime ge 2026-11-01T18:00:00Z"
    assert first.headers["Prefer"].startswith("odata.maxpagesize=")
    assert world.mailbox_row().read_cursor is None  # nothing is confirmed yet

    reader.ack("m1")
    reader.reject("m2")  # a parked mail is passed over like an acked one
    assert world.mailbox_row().read_cursor is None  # one is still open
    reader.ack("m3")
    assert world.mailbox_row().read_cursor == LINK_1  # stored as Graph gave it

    transport.route = inbox_route({LINK_1: {"value": [], "@odata.deltaLink": LINK_2}})
    assert reader.fetch_new() == []
    assert str(transport.calls()[-1].url) == LINK_1  # the next read starts from the stored link
    assert world.mailbox_row().read_cursor == LINK_2  # an empty batch moves the cursor at once


def test_a_mail_left_unconfirmed_keeps_the_old_cursor_and_is_read_again(
    transport: FakeGraph,
) -> None:
    cursor = MemoryCursor(LINK_1)
    reader = reader_of(transport, cursor)
    transport.route = inbox_route(
        {LINK_1: {"value": [item("m1"), item("m2")], "@odata.deltaLink": LINK_2}}
    )

    assert len(reader.fetch_new()) == 2
    reader.ack("m1")  # m2 was deferred by the worker: never acked
    assert cursor.value == LINK_1
    assert [m.ack_token for m in reader.fetch_new()] == ["m2"]  # what was acked is not returned
    reader.ack("m2")
    assert cursor.value == LINK_2
    reader.ack("m2")  # a repeated ack changes nothing
    assert cursor.writes == 1
    mails_fetched = [r for r in transport.calls() if str(r.url).endswith("/$value")]
    assert [r.url.path.rsplit("/", 2)[-2] for r in mails_fetched] == ["m1", "m2", "m2"]


def test_a_reread_after_a_partial_ack_does_not_classify_the_acked_mail_again(
    world: World, transport: FakeGraph
) -> None:
    class Counting:
        def __init__(self) -> None:
            self.seen: list[str] = []

        def classify(self, mail) -> str:
            self.seen.append(mail.ack_token)
            return "interested"

    cursor = MemoryCursor(LINK_1)
    reader = reader_of(transport, cursor)
    classifier = Counting()
    transport.route = inbox_route(
        {LINK_1: {"value": [item("m1"), item("m2")], "@odata.deltaLink": LINK_2}}
    )
    first = reader.fetch_new()
    reader.ack(first[0].ack_token)  # m1 handled, the process went on without acking m2

    result = _inbox(world.factory, NOW, reader, classifier)

    assert classifier.seen == ["m2"]
    assert result["received"] == 1 and result["stored"] == 1
    assert cursor.value == LINK_2


def test_one_unreadable_item_does_not_wedge_the_read(
    transport: FakeGraph, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cursor = MemoryCursor(LINK_1)
    reader = reader_of(transport, cursor)
    page = {
        "value": [item("good1"), item("corrupt"), item("broken-500"), item("good2")],
        "@odata.deltaLink": LINK_2,
    }
    transport.route = inbox_route(
        {LINK_1: page},
        mail=lambda item_id: (
            graph_error(500, "ErrorInternalServerError")
            if item_id == "broken-500"
            else httpx.Response(200, content=inbound(f"<{item_id}@c.example.com>"))
        ),
    )
    real = mail_microsoft.parse_mail

    def parse(raw: bytes, received, ack_token: str):
        if ack_token == "corrupt":
            raise ValueError("cannot parse ana@brandco.example.com")
        return real(raw, received, ack_token=ack_token)

    monkeypatch.setattr(mail_microsoft, "parse_mail", parse)

    with caplog.at_level(logging.DEBUG):
        mails = reader.fetch_new()

    assert [m.ack_token for m in mails] == ["good1", "good2"]
    assert reader.skipped_last_fetch == 2
    assert "ana@" not in caplog.text and "corrupt" not in caplog.text
    assert "broken-500" not in caplog.text
    assert hashlib.sha256(b"corrupt").hexdigest()[:16] in caplog.text
    assert cursor.value == LINK_1  # the two good ones are still open
    reader.ack("good1")
    reader.reject("good2")
    assert cursor.value == LINK_2  # the skipped items do not hold the cursor back

    transport.route = inbox_route({LINK_2: {"value": [], "@odata.deltaLink": LINK_1}})
    assert reader.fetch_new() == [] and reader.skipped_last_fetch == 0
    assert str(transport.calls()[-1].url) == LINK_2


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_a_refusal_or_a_busy_graph_stops_the_read_and_skips_nothing(
    transport: FakeGraph, status: int
) -> None:
    cursor = MemoryCursor(LINK_1)
    transport.route = inbox_route(
        {LINK_1: {"value": [item("m1")], "@odata.deltaLink": LINK_2}},
        mail=lambda item_id: graph_error(status),
    )

    with pytest.raises(Exception, match="graph request failed"):
        reader_of(transport, cursor).fetch_new()

    assert cursor.value == LINK_1


def test_a_page_where_every_item_fails_aborts_with_the_cursor_unchanged(
    transport: FakeGraph,
) -> None:
    cursor = MemoryCursor(LINK_1)
    reader = reader_of(transport, cursor)
    transport.route = inbox_route(
        {LINK_1: {"value": [item("m1"), item("m2")], "@odata.deltaLink": LINK_2}},
        mail=lambda item_id: graph_error(500, "ErrorInternalServerError"),
    )

    with pytest.raises(Exception, match="graph request failed"):
        reader.fetch_new()

    assert cursor.value == LINK_1 and cursor.writes == 0
    assert reader.skipped_last_fetch == 0


def test_one_failing_item_among_good_ones_is_still_skipped(transport: FakeGraph) -> None:
    cursor = MemoryCursor(LINK_1)
    reader = reader_of(transport, cursor)
    transport.route = inbox_route(
        {LINK_1: {"value": [item("m1"), item("bad")], "@odata.deltaLink": LINK_2}},
        mail=lambda item_id: (
            graph_error(500) if item_id == "bad" else httpx.Response(200, content=inbound("<a@b>"))
        ),
    )

    assert [m.ack_token for m in reader.fetch_new()] == ["m1"]
    assert reader.skipped_last_fetch == 1


def test_a_bad_item_left_after_the_others_were_acked_does_not_wedge_the_read(
    transport: FakeGraph,
) -> None:
    cursor = MemoryCursor(LINK_1)
    reader = reader_of(transport, cursor)
    transport.route = inbox_route(
        {LINK_1: {"value": [item("m1"), item("bad")], "@odata.deltaLink": LINK_2}},
        mail=lambda item_id: (
            graph_error(500) if item_id == "bad" else httpx.Response(200, content=inbound("<a@b>"))
        ),
    )
    reader.fetch_new()
    reader.ack("m1")  # the skipped item is not waited for, so this ack completes the batch
    assert cursor.value == LINK_2

    transport.route = inbox_route({LINK_2: {"value": [], "@odata.deltaLink": LINK_1}})
    assert reader.fetch_new() == []


def test_a_stored_link_that_does_not_point_at_graph_is_not_followed(transport: FakeGraph) -> None:
    cursor = MemoryCursor("https://evil.example.com/steal?token=1")
    transport.route = inbox_route({DELTA: {"value": [], "@odata.deltaLink": LINK_1}})

    assert reader_of(transport, cursor).fetch_new() == []

    assert all(r.url.host == "graph.microsoft.com" for r in transport.calls())
    assert cursor.value == LINK_1


def test_an_expired_delta_state_starts_again(transport: FakeGraph) -> None:
    cursor = MemoryCursor(LINK_1)

    def route(request: httpx.Request) -> httpx.Response:
        if str(request.url) == LINK_1:
            return graph_error(410, "syncStateNotFound")
        return httpx.Response(200, json={"value": [], "@odata.deltaLink": LINK_2})

    transport.route = route

    assert reader_of(transport, cursor).fetch_new() == []
    assert cursor.value == LINK_2


def test_removed_items_and_vanished_mails_are_skipped(transport: FakeGraph) -> None:
    cursor = MemoryCursor(LINK_1)
    page = {
        "value": [item("keep"), {"id": "gone", "@removed": {"reason": "deleted"}}, item("moved")],
        "@odata.deltaLink": LINK_2,
    }
    transport.route = inbox_route(
        {LINK_1: page},
        mail=lambda item_id: (
            graph_error(404, "ErrorItemNotFound")
            if item_id == "moved"
            else httpx.Response(200, content=inbound(f"<{item_id}@c.example.com>"))
        ),
    )
    reader = reader_of(transport, cursor)

    mails = reader.fetch_new()

    assert [m.ack_token for m in mails] == ["keep"]
    reader.ack("keep")
    assert cursor.value == LINK_2


def test_a_failing_read_stores_nothing(transport: FakeGraph) -> None:
    cursor = MemoryCursor(LINK_1)
    transport.route = inbox_route(
        {LINK_1: {"value": [item("m1")], "@odata.deltaLink": LINK_2}},
        mail=lambda item_id: graph_error(503),
    )

    with pytest.raises(Exception, match="graph request failed"):
        reader_of(transport, cursor).fetch_new()

    assert cursor.value == LINK_1


def test_a_long_walk_stops_at_the_page_cap_and_resumes_from_the_last_link(
    transport: FakeGraph,
) -> None:
    cursor = MemoryCursor(LINK_1)

    def route(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/$value"):
            return httpx.Response(200, content=inbound("<m@c.example.com>"))
        number = 1 if url == LINK_1 else int(url.rsplit("PAGE", 1)[1])
        return httpx.Response(
            200,
            json={
                "value": [item(f"m{number}")],
                "@odata.nextLink": f"{DELTA}?$skiptoken=PAGE{number + 1}",
            },
        )

    transport.route = route
    reader = reader_of(transport, cursor)

    mails = reader.fetch_new()
    for mail in mails:
        reader.ack(mail.ack_token)

    pages = [r for r in transport.calls() if not str(r.url).endswith("/$value")]
    assert len(pages) == len(mails) == 4
    assert cursor.value == f"{DELTA}?$skiptoken=PAGE5"  # the unread page: the walk resumes there


def test_a_malformed_page_is_an_error(transport: FakeGraph) -> None:
    transport.route = inbox_route({DELTA: {"value": [item("m1")]}})  # no link at all

    with pytest.raises(Exception, match="graph request failed"):
        reader_of(transport, MemoryCursor()).fetch_new()


# --- reading: the sent folder -------------------------------------------------------------------


def headers_route(sent_page: dict, headers: dict[str, list[dict] | int]):
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/mailFolders/sentitems/messages"):
            return httpx.Response(200, json=sent_page)
        item_id = unquote(request.url.path.rsplit("/", 1)[1])
        found = headers[item_id]
        if isinstance(found, int):
            return graph_error(found)
        return httpx.Response(200, json={"internetMessageHeaders": found})

    return route


def test_the_sent_folder_is_read_from_a_time_cursor(transport: FakeGraph, frozen_clock) -> None:
    frozen_clock.set(NOW)
    page = {
        "value": [
            sent_item("<a@send.example.com>", "ana@b.example.com", "2026-11-03T10:00:00Z", "A"),
            sent_item("<b@send.example.com>", "bob@b.example.com", "2026-11-03T11:30:00Z", "B"),
            sent_item("<c@send.example.com>", "cy@b.example.com", "2026-11-03T12:00:00Z", "C"),
            {"id": "D", "internetMessageId": None, "sentDateTime": "2026-11-03T12:30:00Z"},
        ]
    }
    transport.route = headers_route(
        page,
        {
            "A": [{"name": "In-Reply-To", "value": "<reply@client.example.com>"}],
            "B": [{"name": "Subject", "value": "x"}],
            "C": 404,  # deleted since
        },
    )
    reader = reader_of(transport, MemoryCursor())

    mails, cursor = reader.fetch_sent_since(None)

    assert [(m.message_id_smtp, m.in_reply_to, m.to_address) for m in mails] == [
        ("<a@send.example.com>", "<reply@client.example.com>", "ana@b.example.com"),
        ("<b@send.example.com>", None, "bob@b.example.com"),
        ("<c@send.example.com>", None, "cy@b.example.com"),
    ]
    assert mails[0].sent_at.isoformat() == "2026-11-03T10:00:00+00:00"
    assert cursor == "2026-11-03T12:00:00Z" == mails[-1].cursor
    first = transport.calls()[0].url.params
    assert first["$filter"] == "sentDateTime ge 2026-11-01T18:00:00Z"
    assert first["$orderby"] == "sentDateTime"

    transport.route = headers_route({"value": []}, {})
    assert reader.fetch_sent_since(cursor) == ([], cursor)
    assert transport.calls()[-1].url.params["$filter"] == f"sentDateTime gt {cursor}"


def test_a_cursor_that_is_not_a_time_is_ignored(transport: FakeGraph, frozen_clock) -> None:
    frozen_clock.set(NOW)
    transport.route = headers_route({"value": []}, {})

    reader_of(transport, MemoryCursor()).fetch_sent_since("x' or 1 eq 1")

    assert transport.calls()[0].url.params["$filter"] == "sentDateTime ge 2026-11-01T18:00:00Z"


def test_a_full_page_does_not_split_a_second(transport: FakeGraph) -> None:
    page = {
        "value": [
            sent_item("<a@x.example.com>", "a@b.example.com", "2026-11-03T10:00:00Z", "A"),
            sent_item("<b@x.example.com>", "b@b.example.com", "2026-11-03T10:00:05Z", "B"),
            sent_item("<c@x.example.com>", "c@b.example.com", "2026-11-03T10:00:05Z", "C"),
        ],
        "@odata.nextLink": f"{SENT}?$skiptoken=2",
    }
    transport.route = headers_route(page, {"A": [], "B": [], "C": []})

    mails, cursor = reader_of(transport, MemoryCursor()).fetch_sent_since(None)

    assert [m.message_id_smtp for m in mails] == ["<a@x.example.com>"]  # B and C come next run
    assert cursor == "2026-11-03T10:00:00Z"


# --- A page whose only new items are unreadable is passed over after three reads ---------


def test_a_page_of_only_unreadable_items_is_passed_over_on_the_third_identical_read(
    transport: FakeGraph, caplog
) -> None:
    cursor = MemoryCursor(LINK_1)
    reader = reader_of(transport, cursor)
    transport.route = inbox_route(
        {LINK_1: {"value": [item("m1"), item("m2")], "@odata.deltaLink": LINK_2}},
        mail=lambda item_id: graph_error(500, "ErrorInternalServerError"),
    )

    for _ in range(2):  # the first two reads say it is the read, not the items
        with pytest.raises(Exception, match="graph request failed"):
            reader.fetch_new()
        assert cursor.value == LINK_1
    with caplog.at_level(logging.WARNING):
        assert reader.fetch_new() == []

    assert cursor.value == LINK_2  # the inbox moves on
    assert reader.skipped_last_fetch == 2
    hashes = sorted(hashlib.sha256(name.encode()).hexdigest()[:16] for name in ("m1", "m2"))
    assert f"hashes={','.join(hashes)}" in caplog.text
    assert "m1" not in caplog.text.replace(hashes[0], "").replace(hashes[1], "")


def test_unreadable_items_that_change_between_reads_start_the_count_again(
    transport: FakeGraph,
) -> None:
    cursor = MemoryCursor(LINK_1)
    reader = reader_of(transport, cursor)
    pages = [["m1"], ["m1", "m2"], ["m1", "m2"]]
    for names in pages:
        transport.route = inbox_route(
            {LINK_1: {"value": [item(n) for n in names], "@odata.deltaLink": LINK_2}},
            mail=lambda item_id: graph_error(500),
        )
        with pytest.raises(Exception, match="graph request failed"):
            reader.fetch_new()
    assert cursor.value == LINK_1  # two identical reads only

    assert reader.fetch_new() == []  # the third identical one
    assert cursor.value == LINK_2


# --- An expired delta reads back as far as the cursor is old --------------------------------


@pytest.mark.parametrize(("age_days", "days"), [(1, 2), (5, 5), (30, 7)])
def test_an_expired_delta_reads_back_as_far_as_the_cursor_is_old(
    transport: FakeGraph, frozen_clock, age_days: int, days: int
) -> None:
    frozen_clock.set(NOW)
    cursor = MemoryCursor(LINK_1, written_at=NOW - timedelta(days=age_days))
    seen: list[str] = []

    def route(request: httpx.Request) -> httpx.Response:
        if str(request.url) == LINK_1:
            return graph_error(410, "syncStateNotFound")
        seen.append(request.url.params["$filter"])
        return httpx.Response(200, json={"value": [], "@odata.deltaLink": LINK_2})

    transport.route = route

    assert reader_of(transport, cursor).fetch_new() == []
    since = (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert seen == [f"receivedDateTime ge {since}"]


# --- the Junk Email folder: bounces only ---------------------------------

JUNK = (
    "https://graph.microsoft.com/v1.0/users/sender1@send.example.com/mailFolders/junkemail/messages"
)


def junk_item(item_id: str, sender: str) -> dict:
    return {
        "id": item_id,
        "receivedDateTime": "2026-11-03T18:04:00Z",
        "from": {"emailAddress": {"address": sender}},
    }


def junk_route(items: list[dict], fetched: list[str]):
    from fixtures.eml import load_eml

    def route(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/$value"):
            item_id = unquote(url.rsplit("/messages/", 1)[1].removesuffix("/$value"))
            fetched.append(item_id)
            return httpx.Response(200, content=load_eml("dsn_m365", original_id="<ours-6@x>"))
        if url.startswith(JUNK):
            return httpx.Response(200, json={"value": items})
        raise AssertionError(f"unexpected {url}")

    return route


def test_bounces_that_landed_in_junk_are_read_and_nothing_else(
    transport: FakeGraph, frozen_clock
) -> None:
    fetched: list[str] = []
    transport.route = junk_route(
        [
            junk_item("ndr1", "MicrosoftExchange329e71ec@send.example.com"),
            junk_item("ndr2", "postmaster@other.example.net"),
            junk_item("spam1", "deals@shop.example.com"),
        ],
        fetched,
    )
    reader = reader_of(transport, MemoryCursor(LINK_1))

    mails = reader.fetch_junk_bounces()

    assert fetched == ["ndr1", "ndr2"]  # a mail from a person is never opened
    assert [m.ack_token for m in mails] == ["junk:ndr1", "junk:ndr2"]
    assert all(m.is_dsn and m.original_message_id == "<ours-6@x>" for m in mails)
    junk_call = next(r for r in transport.calls() if str(r.url).startswith(JUNK))
    assert "receivedDateTime ge" in unquote(str(junk_call.url))


def test_a_handled_junk_bounce_is_not_read_again_and_leaves_the_inbox_cursor_alone(
    transport: FakeGraph, frozen_clock
) -> None:
    fetched: list[str] = []
    transport.route = junk_route([junk_item("ndr1", "postmaster@x.example.net")], fetched)
    cursor = MemoryCursor(LINK_1)
    reader = reader_of(transport, cursor)

    [mail] = reader.fetch_junk_bounces()
    reader.ack(mail.ack_token)

    assert reader.fetch_junk_bounces() == []
    assert fetched == ["ndr1"]
    assert (cursor.value, cursor.writes) == (LINK_1, 0)


def test_a_failing_junk_read_never_stops_the_inbox(
    transport: FakeGraph, frozen_clock, caplog
) -> None:
    transport.route = lambda request: graph_error(503)
    reader = reader_of(transport, MemoryCursor(LINK_1))

    with caplog.at_level(logging.WARNING, logger="nod.graph"):
        assert reader.fetch_junk_bounces() == []

    assert any("junk" in r.getMessage() for r in caplog.records)


def test_the_inbox_job_also_handles_the_bounces_from_junk(
    world: World, transport: FakeGraph
) -> None:
    class Bounces:
        def __init__(self) -> None:
            self.acked: list[str] = []

        def fetch_new(self):
            return []

        def fetch_junk_bounces(self):
            from fixtures.eml import mail_from

            return [replace(mail_from("dsn_m365"), ack_token="junk:ndr1")]

        def ack(self, token: str) -> None:
            self.acked.append(token)

        def reject(self, token: str) -> None:
            self.acked.append(token)

    class Always:
        def classify(self, mail) -> str:
            return "bounce"

    reader = Bounces()
    result = _inbox(world.factory, NOW, reader, Always())

    assert result["received"] == 1
    assert reader.acked == ["junk:ndr1"]

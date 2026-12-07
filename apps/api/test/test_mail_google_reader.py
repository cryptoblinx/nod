"""The Gmail reader (inbox history, sent label), against httpx.MockTransport."""

import hashlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from urllib.parse import unquote

import httpx
import pytest
from fixtures.gmail import (
    TOKEN,
    FakeGmail,
    b64url,
    gmail_error,
    listing,
    metadata,
)
from fixtures.graph import MemoryCursor
from fixtures.send_world import NOW, World

from nod.adapters import mail_google
from nod.adapters.mail_google import GmailMailReader
from nod.worker.cursors import MailboxCursorStore
from nod.worker.jobs import _inbox

RECEIVED_MS = 1_793_000_000_000  # 2026-10-26: whatever the mail says, it is what is stored


def inbound(message_id: str, text: str = "Tell me more.") -> bytes:
    mail = EmailMessage()
    mail["Message-ID"] = message_id
    mail["In-Reply-To"] = "<ours@send.example.com>"
    mail["From"] = "ana@brandco.example.com"
    mail["Subject"] = "Re: hello"
    mail.set_content(text)
    return mail.as_bytes()


def raw_ok(item_id: str) -> httpx.Response:
    body = {
        "id": item_id,
        "internalDate": str(RECEIVED_MS),
        "raw": b64url(inbound(f"<{item_id}@c.example.com>")),
    }
    return httpx.Response(200, json=body)


def reader_of(gmail: FakeGmail, cursor: MemoryCursor | MailboxCursorStore) -> GmailMailReader:
    return GmailMailReader(gmail.client, lambda: TOKEN, cursor)


def added(*ids: str) -> list[dict]:
    return [{"message": {"id": i, "threadId": i, "labelIds": ["INBOX"]}} for i in ids]


def record(record_id: str, *ids: str) -> dict:
    return {"id": record_id, "messagesAdded": added(*ids)}


def inbox_route(
    history: dict[tuple[str, str | None], dict | httpx.Response] | None = None,
    *,
    profile: str = "5000",
    messages: Callable[[httpx.Request], httpx.Response] | None = None,
    mail: Callable[[str], httpx.Response] = raw_ok,
):
    """The profile, history pages by (startHistoryId, pageToken), `messages.list`, raw messages."""

    def route(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/gmail/v1/users/me/")
        params = request.url.params
        if path == "profile":
            return httpx.Response(
                200, json={"emailAddress": "x@y.example.com", "historyId": profile}
            )
        if path == "history":
            page = (history or {})[(params["startHistoryId"], params.get("pageToken"))]
            return page if isinstance(page, httpx.Response) else httpx.Response(200, json=page)
        if path == "messages":
            assert messages is not None, f"unexpected list {params}"
            return messages(request)
        assert params["format"] == "raw"
        return mail(unquote(path.removeprefix("messages/")))

    return route


def only(*ids: str, **extra: object) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(200, json=listing(*ids, **extra))


# --- reading: the first read --------------------------------------------------------------------


def test_the_first_read_lists_two_days_and_keeps_the_history_id_after_the_batch(
    world: World, gmail: FakeGmail
) -> None:
    store = MailboxCursorStore(world.factory)
    reader = reader_of(gmail, store)
    gmail.route = inbox_route(profile="5000", messages=only("m2", "m1"))  # Gmail: newest first

    mails = reader.fetch_new()

    assert [m.ack_token for m in mails] == ["m1", "m2"]  # oldest first
    assert mails[0].message_id_smtp == "<m1@c.example.com>"
    assert mails[0].received == datetime.fromtimestamp(RECEIVED_MS / 1000, UTC)
    listed = next(r for r in gmail.calls() if r.url.path.endswith("/messages"))
    assert listed.url.params["q"] == "in:inbox newer_than:2d"
    assert listed.url.params["maxResults"] == "25"
    assert gmail.calls()[0].url.path.endswith("/profile")  # taken before the list: no gap
    assert all(r.headers["Authorization"] == f"Bearer {TOKEN}" for r in gmail.calls())
    assert world.mailbox_row().read_cursor is None  # nothing is confirmed yet

    reader.ack("m1")
    reader.reject("m2")  # a parked mail is passed over like an acked one
    assert world.mailbox_row().read_cursor == "5000"


def test_the_first_read_follows_the_pages_up_to_the_cap(
    gmail: FakeGmail, caplog: pytest.LogCaptureFixture
) -> None:
    cursor = MemoryCursor()

    def messages(request: httpx.Request) -> httpx.Response:
        token = request.url.params.get("pageToken")
        number = 1 if token is None else int(token)
        return httpx.Response(200, json=listing(f"m{number}", nextPageToken=str(number + 1)))

    gmail.route = inbox_route(messages=messages)

    with caplog.at_level(logging.DEBUG):
        mails = reader_of(gmail, cursor).fetch_new()

    assert len(mails) == mail_google.FIRST_SYNC_MAX_PAGES
    assert "page cap" in caplog.text


def test_a_stored_cursor_that_is_not_a_history_id_starts_the_first_read(
    gmail: FakeGmail,
) -> None:
    cursor = MemoryCursor("x' or 1=1")
    gmail.route = inbox_route(profile="77", messages=only())

    assert reader_of(gmail, cursor).fetch_new() == []

    assert cursor.value == "77"
    assert all("startHistoryId" not in str(r.url) for r in gmail.calls())


# --- reading: the history -----------------------------------------------------------------------


def test_history_cursor_is_opaque_and_stored_after_the_batch(
    world: World, gmail: FakeGmail
) -> None:
    store = MailboxCursorStore(world.factory)
    store.set("1000")
    reader = reader_of(gmail, store)
    gmail.route = inbox_route(
        {
            ("1000", None): {
                "history": [record("1001", "m1"), record("1002", "m2")],
                "nextPageToken": "P2",
                "historyId": "9999",
            },
            ("1000", "P2"): {"history": [record("1003", "m3", "m1")], "historyId": "2000"},
        }
    )

    mails = reader.fetch_new()

    assert [m.ack_token for m in mails] == ["m1", "m2", "m3"]  # once each, in order
    first = gmail.calls()[0].url.params
    assert dict(first) == {
        "startHistoryId": "1000",
        "labelId": "INBOX",
        "historyTypes": "messageAdded",
        "maxResults": "100",
    }
    assert gmail.calls()[1].url.params["pageToken"] == "P2"
    assert world.mailbox_row().read_cursor == "1000"  # nothing is confirmed yet

    reader.ack("m1")
    reader.reject("m2")
    assert world.mailbox_row().read_cursor == "1000"  # one is still open
    reader.ack("m3")
    assert world.mailbox_row().read_cursor == "2000"  # the id of the last page

    gmail.route = inbox_route({("2000", None): {"historyId": "2001"}})
    assert reader.fetch_new() == []
    assert gmail.calls()[-1].url.params["startHistoryId"] == "2000"
    assert world.mailbox_row().read_cursor == "2001"  # an empty batch moves the cursor at once


def test_an_idle_mailbox_does_not_rewrite_its_cursor(gmail: FakeGmail) -> None:
    cursor = MemoryCursor("1000")
    gmail.route = inbox_route({("1000", None): {"historyId": "1000"}})

    assert reader_of(gmail, cursor).fetch_new() == []

    assert cursor.writes == 0


def test_a_mail_left_unconfirmed_keeps_the_old_cursor_and_is_read_again(gmail: FakeGmail) -> None:
    cursor = MemoryCursor("1000")
    reader = reader_of(gmail, cursor)
    gmail.route = inbox_route(
        {("1000", None): {"history": [record("1001", "m1", "m2")], "historyId": "2000"}}
    )

    assert len(reader.fetch_new()) == 2
    reader.ack("m1")  # m2 was deferred by the worker: never acked
    assert cursor.value == "1000"
    assert [m.ack_token for m in reader.fetch_new()] == ["m2"]  # what was acked is not returned
    reader.ack("m2")
    assert cursor.value == "2000"
    reader.ack("m2")  # a repeated ack changes nothing
    assert cursor.writes == 1
    fetched = [r for r in gmail.calls() if r.url.path.count("/") > 5]
    assert [r.url.path.rsplit("/", 1)[-1] for r in fetched] == ["m1", "m2", "m2"]


def test_a_reread_after_a_partial_ack_does_not_classify_the_acked_mail_again(
    world: World, gmail: FakeGmail
) -> None:
    class Counting:
        def __init__(self) -> None:
            self.seen: list[str] = []

        def classify(self, mail) -> str:
            self.seen.append(mail.ack_token)
            return "interested"

    cursor = MemoryCursor("1000")
    reader = reader_of(gmail, cursor)
    classifier = Counting()
    gmail.route = inbox_route(
        {("1000", None): {"history": [record("1001", "m1", "m2")], "historyId": "2000"}}
    )
    first = reader.fetch_new()
    reader.ack(first[0].ack_token)  # m1 handled, the process went on without acking m2

    result = _inbox(world.factory, NOW, reader, classifier)

    assert classifier.seen == ["m2"]
    assert result["received"] == 1 and result["stored"] == 1
    assert cursor.value == "2000"


def test_one_unreadable_item_does_not_wedge_the_read(
    gmail: FakeGmail, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cursor = MemoryCursor("1000")
    reader = reader_of(gmail, cursor)
    page = {
        "history": [record("1001", "good1", "corrupt", "broken-500", "good2")],
        "historyId": "2000",
    }
    gmail.route = inbox_route(
        {("1000", None): page},
        mail=lambda item_id: (
            gmail_error(500, "backendError") if item_id == "broken-500" else raw_ok(item_id)
        ),
    )
    real = mail_google.parse_mail

    def parse(raw: bytes, received, ack_token: str):
        if ack_token == "corrupt":
            raise ValueError("cannot parse ana@brandco.example.com")
        return real(raw, received, ack_token=ack_token)

    monkeypatch.setattr(mail_google, "parse_mail", parse)

    with caplog.at_level(logging.DEBUG):
        mails = reader.fetch_new()

    assert [m.ack_token for m in mails] == ["good1", "good2"]
    assert reader.skipped_last_fetch == 2
    assert "ana@" not in caplog.text and "corrupt" not in caplog.text
    assert "broken-500" not in caplog.text
    assert hashlib.sha256(b"corrupt").hexdigest()[:16] in caplog.text
    assert cursor.value == "1000"  # the two good ones are still open
    reader.ack("good1")
    reader.reject("good2")
    assert cursor.value == "2000"  # the skipped items do not hold the cursor back

    gmail.route = inbox_route({("2000", None): {"historyId": "2000"}})
    assert reader.fetch_new() == [] and reader.skipped_last_fetch == 0


def test_a_raw_body_that_is_not_base64_is_an_unreadable_item(gmail: FakeGmail) -> None:
    cursor = MemoryCursor("1000")
    gmail.route = inbox_route(
        {("1000", None): {"history": [record("1001", "m1", "bad")], "historyId": "2000"}},
        mail=lambda item_id: (
            httpx.Response(200, json={"id": item_id, "raw": "!!not base64!!"})
            if item_id == "bad"
            else raw_ok(item_id)
        ),
    )
    reader = reader_of(gmail, cursor)

    assert [m.ack_token for m in reader.fetch_new()] == ["m1"]
    assert reader.skipped_last_fetch == 1


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_a_refusal_or_a_busy_gmail_stops_the_read_and_skips_nothing(
    gmail: FakeGmail, status: int
) -> None:
    cursor = MemoryCursor("1000")
    gmail.route = inbox_route(
        {("1000", None): {"history": [record("1001", "m1")], "historyId": "2000"}},
        mail=lambda item_id: gmail_error(status, "rateLimitExceeded"),
    )

    with pytest.raises(Exception, match="gmail request failed"):
        reader_of(gmail, cursor).fetch_new()

    assert cursor.value == "1000"


def test_a_page_where_every_item_fails_aborts_with_the_cursor_unchanged(gmail: FakeGmail) -> None:
    cursor = MemoryCursor("1000")
    reader = reader_of(gmail, cursor)
    gmail.route = inbox_route(
        {("1000", None): {"history": [record("1001", "m1", "m2")], "historyId": "2000"}},
        mail=lambda item_id: gmail_error(500, "backendError"),
    )

    with pytest.raises(Exception, match="gmail request failed"):
        reader.fetch_new()

    assert cursor.value == "1000" and cursor.writes == 0
    assert reader.skipped_last_fetch == 0


def test_one_failing_item_among_good_ones_is_still_skipped(gmail: FakeGmail) -> None:
    cursor = MemoryCursor("1000")
    reader = reader_of(gmail, cursor)
    gmail.route = inbox_route(
        {("1000", None): {"history": [record("1001", "m1", "bad")], "historyId": "2000"}},
        mail=lambda item_id: gmail_error(500) if item_id == "bad" else raw_ok(item_id),
    )

    assert [m.ack_token for m in reader.fetch_new()] == ["m1"]
    assert reader.skipped_last_fetch == 1
    reader.ack("m1")  # the skipped item is not waited for, so this ack completes the batch
    assert cursor.value == "2000"


def expired_history_query(gmail: FakeGmail, cursor: MemoryCursor, frozen_clock=None) -> str:
    """Read with a history id Gmail forgot; the `q` of the list that starts the read again."""
    gmail.route = inbox_route(
        {("1000", None): gmail_error(404, "notFound")}, profile="8000", messages=only("m1")
    )
    reader = reader_of(gmail, cursor)

    assert [m.ack_token for m in reader.fetch_new()] == ["m1"]

    reader.ack("m1")
    assert cursor.value == "8000"
    [listed] = [r for r in gmail.calls() if r.url.path.endswith("/messages")]
    return listed.url.params["q"]


def test_a_stored_history_id_that_gmail_forgot_starts_the_read_again_and_logs_no_ids(
    gmail: FakeGmail, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        query = expired_history_query(gmail, MemoryCursor("1000"))

    assert query == "in:inbox newer_than:7d"  # nobody knows how old the cursor is
    assert "expired" in caplog.text
    assert "1000" not in caplog.text and "ana@" not in caplog.text


@pytest.mark.parametrize(
    ("age", "days"),
    [
        (timedelta(hours=3), 2),  # never less than the first read's two days
        (timedelta(days=3, hours=1), 4),  # rounded up: the day it was written is covered
        (timedelta(days=5), 5),
        (timedelta(days=7), 7),
        (timedelta(days=30), 7),  # a week at most
    ],
)
def test_the_resync_reads_back_as_far_as_the_cursor_is_old_at_most_a_week(
    gmail: FakeGmail, frozen_clock, age: timedelta, days: int
) -> None:
    frozen_clock.set(NOW)
    cursor = MemoryCursor("1000", written_at=NOW - age)

    assert expired_history_query(gmail, cursor) == f"in:inbox newer_than:{days}d"


def test_a_cursor_that_is_not_a_history_id_is_read_back_like_a_lost_place(
    gmail: FakeGmail, frozen_clock
) -> None:
    frozen_clock.set(NOW)
    cursor = MemoryCursor("x' or 1=1", written_at=NOW - timedelta(days=5))
    gmail.route = inbox_route(profile="8000", messages=only())

    reader_of(gmail, cursor).fetch_new()

    assert gmail.calls()[1].url.params["q"] == "in:inbox newer_than:5d"


def test_the_first_ever_read_keeps_two_days_whatever_the_store_says(
    gmail: FakeGmail, frozen_clock
) -> None:
    frozen_clock.set(NOW)
    cursor = MemoryCursor(None, written_at=NOW - timedelta(days=5))
    gmail.route = inbox_route(profile="8000", messages=only())

    reader_of(gmail, cursor).fetch_new()

    assert gmail.calls()[1].url.params["q"] == "in:inbox newer_than:2d"


def test_the_mailbox_store_tells_when_the_cursor_was_written_not_when_the_row_changed(
    world: World, frozen_clock
) -> None:
    store = MailboxCursorStore(world.factory)
    assert store.written_at() is None  # never written: the age is unknown

    frozen_clock.set(NOW)
    store.set("1234")
    assert store.get() == "1234"
    assert store.written_at() == NOW
    assert world.mailbox_row().read_cursor_at == NOW

    # Any other change to the row moves `updated_at`, not the age of the cursor.
    world.sql(
        "UPDATE outreach.mailboxes SET consecutive_send_errors = 2,"
        " updated_at = '2026-12-01T00:00:00Z'"
    )
    assert store.written_at() == NOW
    assert store.get() == "1234"

    frozen_clock.set(NOW + timedelta(days=1))
    store.set("1300")
    assert store.written_at() == NOW + timedelta(days=1)


def test_any_other_history_failure_is_not_a_resync(gmail: FakeGmail) -> None:
    cursor = MemoryCursor("1000")
    gmail.route = inbox_route({("1000", None): gmail_error(503, "backendError")}, messages=only())

    with pytest.raises(Exception, match="gmail request failed"):
        reader_of(gmail, cursor).fetch_new()

    assert cursor.value == "1000"


def test_vanished_mails_are_skipped_silently(gmail: FakeGmail) -> None:
    cursor = MemoryCursor("1000")
    gmail.route = inbox_route(
        {("1000", None): {"history": [record("1001", "keep", "moved")], "historyId": "2000"}},
        mail=lambda item_id: (
            gmail_error(404, "notFound") if item_id == "moved" else raw_ok(item_id)
        ),
    )
    reader = reader_of(gmail, cursor)

    mails = reader.fetch_new()

    assert [m.ack_token for m in mails] == ["keep"]
    assert reader.skipped_last_fetch == 0  # gone, not unreadable
    reader.ack("keep")
    assert cursor.value == "2000"


def test_a_long_walk_stops_at_the_page_cap_and_resumes_after_the_last_record(
    gmail: FakeGmail,
) -> None:
    cursor = MemoryCursor("1000")

    def history(request: httpx.Request) -> httpx.Response:
        start, token = request.url.params["startHistoryId"], request.url.params.get("pageToken")
        number = 1 if token is None else int(token)
        return httpx.Response(
            200,
            json={
                "history": [record(str(int(start) + number), f"m{number}")],
                "nextPageToken": str(number + 1),
                "historyId": "9999",
            },
        )

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/history"):
            return history(request)
        return raw_ok(request.url.path.rsplit("/", 1)[-1])

    gmail.route = route
    reader = reader_of(gmail, cursor)

    mails = reader.fetch_new()
    for mail in mails:
        reader.ack(mail.ack_token)

    pages = [r for r in gmail.calls() if r.url.path.endswith("/history")]
    assert len(pages) == len(mails) == mail_google.MAX_PAGES == 4
    assert cursor.value == "1004"  # the id of the last record read: the walk resumes after it


def test_a_malformed_page_is_an_error(gmail: FakeGmail) -> None:
    for page in ({"history": [record("1001", "m1")]}, {"history": [{"messagesAdded": []}]}):
        cursor = MemoryCursor("1000")
        gmail.route = inbox_route({("1000", None): page})

        with pytest.raises(Exception, match="gmail request failed"):
            reader_of(gmail, cursor).fetch_new()

        assert cursor.value == "1000"


def test_a_profile_without_a_history_id_is_an_error(gmail: FakeGmail) -> None:
    gmail.route = lambda request: httpx.Response(200, json={"emailAddress": "x@y.example.com"})

    with pytest.raises(Exception, match="gmail request failed"):
        reader_of(gmail, MemoryCursor()).fetch_new()


# --- reading: the sent label --------------------------------------------------------------------

BASE_MS = 1_793_000_000_000  # an internalDate; seconds below are BASE_MS // 1000 + n


def seconds(n: int) -> int:
    return BASE_MS // 1000 + n


def sent_route(ids_newest_first: list[str], items: dict[str, dict | int], **page: object):
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/messages"):
            return httpx.Response(200, json=listing(*ids_newest_first, **page))
        found = items[request.url.path.rsplit("/", 1)[-1]]
        return gmail_error(found) if isinstance(found, int) else httpx.Response(200, json=found)

    return route


def sent_item(item_id: str, offset: int, to: str = "ana@b.example.com", **kw) -> dict:
    return metadata(item_id, f"<{item_id}@send.example.com>", to, BASE_MS + offset * 1000, **kw)


def test_the_sent_label_is_read_from_a_time_cursor(gmail: FakeGmail, frozen_clock) -> None:
    frozen_clock.set(NOW)
    gmail.route = sent_route(
        ["c", "b", "a", "d"],  # Gmail lists the newest first
        {
            "a": sent_item("a", 0, in_reply_to="<reply@client.example.com>"),
            "b": sent_item("b", 90, to="bob@b.example.com"),
            "c": sent_item("c", 120, to="cy@b.example.com"),
            "d": 404,  # deleted since
        },
    )
    reader = reader_of(gmail, MemoryCursor())

    mails, cursor = reader.fetch_sent_since(None)

    assert [(m.message_id_smtp, m.in_reply_to, m.to_address) for m in mails] == [
        ("<a@send.example.com>", "<reply@client.example.com>", "ana@b.example.com"),
        ("<b@send.example.com>", None, "bob@b.example.com"),
        ("<c@send.example.com>", None, "cy@b.example.com"),
    ]
    assert mails[0].sent_at == datetime.fromtimestamp(BASE_MS / 1000, UTC)
    assert cursor == str(seconds(120)) == mails[-1].cursor
    first = gmail.calls()[0].url.params
    assert first["q"] == f"in:sent after:{int(NOW.timestamp()) - 2 * 86400}"
    meta_call = gmail.calls()[1].url
    assert meta_call.params["format"] == "metadata"
    assert meta_call.query.count(b"metadataHeaders=") == 4
    assert {v for k, v in meta_call.params.multi_items() if k == "metadataHeaders"} == {
        "Message-ID",
        "In-Reply-To",
        "To",
        "Date",
    }

    gmail.route = sent_route([], {})
    assert reader.fetch_sent_since(cursor) == ([], cursor)
    assert gmail.calls()[-1].url.params["q"] == f"in:sent after:{cursor}"


def test_a_mail_in_the_cursor_second_is_not_returned_again(gmail: FakeGmail) -> None:
    gmail.route = sent_route(
        ["b", "a"], {"a": sent_item("a", 0), "b": sent_item("b", 60)}
    )  # `after:` may include the second of the cursor itself

    mails, cursor = reader_of(gmail, MemoryCursor()).fetch_sent_since(str(seconds(0)))

    assert [m.message_id_smtp for m in mails] == ["<b@send.example.com>"]
    assert cursor == str(seconds(60))


def test_a_cursor_that_is_not_a_time_is_ignored(gmail: FakeGmail, frozen_clock) -> None:
    frozen_clock.set(NOW)
    gmail.route = sent_route([], {})

    reader_of(gmail, MemoryCursor()).fetch_sent_since("1 OR in:inbox")

    assert gmail.calls()[0].url.params["q"] == f"in:sent after:{int(NOW.timestamp()) - 2 * 86400}"


def test_a_full_batch_does_not_split_a_second(gmail: FakeGmail) -> None:
    ids = [f"s{n:03d}" for n in range(mail_google.SENT_PAGE_SIZE + 2)]  # oldest first
    items = {i: sent_item(i, n) for n, i in enumerate(ids)}
    # The batch is the oldest 50 (index 0-49); the last two of them share one second.
    items[ids[48]] = sent_item(ids[48], 500)
    items[ids[49]] = sent_item(ids[49], 500)
    gmail.route = sent_route(list(reversed(ids)), items)

    mails, cursor = reader_of(gmail, MemoryCursor()).fetch_sent_since(None)

    assert len(mails) == mail_google.SENT_PAGE_SIZE - 2  # the two tied at the end wait
    assert cursor == mails[-1].cursor
    assert cursor == str(seconds(47))


def test_a_non_404_failure_reading_a_sent_mail_stops_the_read(gmail: FakeGmail) -> None:
    gmail.route = sent_route(["a"], {"a": 503})

    with pytest.raises(Exception, match="gmail request failed"):
        reader_of(gmail, MemoryCursor()).fetch_sent_since(None)


def test_sent_ids_are_listed_page_by_page(gmail: FakeGmail) -> None:
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/messages"):
            if request.url.params.get("pageToken") == "P2":
                return httpx.Response(200, json=listing("a"))
            return httpx.Response(200, json=listing("b", nextPageToken="P2"))
        item_id = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json=sent_item(item_id, 0 if item_id == "a" else 60))

    gmail.route = route

    mails, _ = reader_of(gmail, MemoryCursor()).fetch_sent_since(None)

    assert [m.message_id_smtp for m in mails] == ["<a@send.example.com>", "<b@send.example.com>"]


# --- A page whose only new items are unreadable is passed over after three reads ---------


def test_a_page_of_only_unreadable_items_is_passed_over_on_the_third_identical_read(
    gmail: FakeGmail, caplog
) -> None:
    cursor = MemoryCursor("1000")
    reader = reader_of(gmail, cursor)
    gmail.route = inbox_route(
        {("1000", None): {"history": [record("1001", "m1", "m2")], "historyId": "2000"}},
        mail=lambda item_id: gmail_error(500, "backendError"),
    )

    for _ in range(2):
        with pytest.raises(Exception, match="gmail request failed"):
            reader.fetch_new()
        assert cursor.value == "1000"
    with caplog.at_level(logging.WARNING):
        assert reader.fetch_new() == []

    assert cursor.value == "2000"
    assert reader.skipped_last_fetch == 2
    hashes = sorted(hashlib.sha256(name.encode()).hexdigest()[:16] for name in ("m1", "m2"))
    assert f"hashes={','.join(hashes)}" in caplog.text

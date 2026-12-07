"""The IMAP reader and the sent lookup of the smtp provider, against a scripted server.

Review focus 4 and 5: a server that resets UIDVALIDITY never makes the reader replay the mailbox,
and odd real-world mail (encoded or raw 8-bit headers, no text part, a delivery report, one
message nobody can parse) never stops the read. Reading never marks mail as seen.
"""

import imaplib
import logging
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

import pytest
from fixtures.graph import MemoryCursor, plain_email
from fixtures.imap import FakeImap, imap_error
from pydantic import SecretStr
from test_mail_smtp import FakeSmtp

from nod.adapters.mail_credentials import MailLogin
from nod.adapters.mail_imap import ImapMailbox, ImapMailReader, imap_reader
from nod.adapters.mail_reader import MailReaderUnavailable, build_mail_reader
from nod.adapters.mail_smtp import SmtpSender
from nod.adapters.sender import Accepted, Rejected, SentProbe, Uncertain
from nod.config import Settings

PASSWORD = "imap-pw-never-shown-77"
LOGIN = MailLogin(username="sender@send.example.com", password=SecretStr(PASSWORD))
UNKNOWN_SENT = None


def inbound(n: int, text: str = "Tell me more.") -> bytes:
    mail = EmailMessage()
    mail["Message-ID"] = f"<reply{n}@brandco.example.com>"
    mail["In-Reply-To"] = "<ours@send.example.com>"
    mail["From"] = "Ana <ana@brandco.example.com>"
    mail["Subject"] = "Re: hello"
    mail.set_content(text)
    return mail.as_bytes()


def sent_mail(n: int, to: str = "ana@brandco.example.com") -> bytes:
    mail = EmailMessage()
    mail["Message-ID"] = f"<sent{n}@send.example.com>"
    mail["In-Reply-To"] = "<reply1@brandco.example.com>"
    mail["To"] = to
    mail["Date"] = "Mon, 26 Oct 2026 09:00:00 +0000"
    mail.set_content("Thanks, talk soon.")
    return mail.as_bytes()


def reader_of(
    fake: FakeImap, cursor: MemoryCursor | None = None, sent_folder: str | None = None
) -> tuple[ImapMailReader, MemoryCursor]:
    store = cursor or MemoryCursor()
    reader = ImapMailReader(
        host="imap.send.example.com",
        port=993,
        login=LOGIN,
        sent_folder=sent_folder,
        cursor_store=store,
        imap_factory=lambda host, port: fake,  # type: ignore[arg-type, return-value]
    )
    return reader, store


def inbox(*messages: tuple[int, bytes]) -> FakeImap:
    return FakeImap({"INBOX": dict(messages), "Sent Items": {}})


def test_first_run_starts_at_the_newest_uid_and_reads_nothing_old() -> None:
    fake = inbox((1, inbound(1)), (2, inbound(2)), (3, inbound(3)))
    reader, store = reader_of(fake)

    assert reader.fetch_new() == []

    assert store.value == "7:3"  # UIDVALIDITY 7, newest UID 3; written at once, nothing to ack
    assert not any(call[:2] == ("uid", "FETCH") for call in fake.calls)
    assert fake.logged_out


def test_new_mail_becomes_incoming_mail_with_threading_headers() -> None:
    fake = inbox((1, inbound(1)), (2, inbound(2, "Yes, call me.")))
    reader, _ = reader_of(fake, MemoryCursor("7:1"))

    [mail] = reader.fetch_new()

    assert mail.message_id_smtp == "<reply2@brandco.example.com>"
    assert mail.in_reply_to == "<ours@send.example.com>"
    assert mail.from_address == "ana@brandco.example.com"
    assert mail.subject == "Re: hello"
    assert mail.text.strip() == "Yes, call me."
    assert mail.received == datetime(2026, 10, 26, 10, 0, tzinfo=UTC)
    assert mail.ack_token == "2"
    assert not mail.is_dsn


def test_reading_never_marks_mail_as_seen_or_changes_the_mailbox() -> None:
    fake = inbox((1, inbound(1)), (2, inbound(2)))
    reader, _ = reader_of(fake, MemoryCursor("7:1"))

    reader.fetch_new()

    selects = [call for call in fake.calls if call[0] == "select"]
    assert selects == [("select", "INBOX", True)]  # read-only
    fetches = [call for call in fake.calls if call[:2] == ("uid", "FETCH")]
    assert fetches and all("BODY.PEEK[]" in call[3] for call in fetches)
    assert not any(call[0] == "append" for call in fake.calls)


def test_cursor_advances_only_after_ack() -> None:
    fake = inbox((1, inbound(1)), (2, inbound(2)), (3, inbound(3)))
    reader, store = reader_of(fake, MemoryCursor("7:1"))

    first, second = reader.fetch_new()
    assert store.value == "7:1"  # a crash here reads both again

    again = reader.fetch_new()
    assert [m.ack_token for m in again] == ["2", "3"]
    assert store.value == "7:1"

    reader.ack(first.ack_token)
    assert store.value == "7:1"  # one of two still waits
    reader.reject(second.ack_token)  # rejected counts as dealt with
    assert store.value == "7:3"
    assert reader.fetch_new() == []


def test_an_unconfirmed_mail_keeps_the_old_cursor_and_is_read_again() -> None:
    fake = inbox((1, inbound(1)), (2, inbound(2)))
    reader, store = reader_of(fake, MemoryCursor("7:0"))

    one, two = reader.fetch_new()
    reader.ack(one.ack_token)  # the second one failed to commit
    assert store.value == "7:0"

    [left] = reader.fetch_new()  # the one already confirmed is not handed over again
    assert left.ack_token == two.ack_token


def test_a_batch_is_at_most_fifty_mails_and_the_next_run_continues() -> None:
    fake = inbox(*[(n, inbound(n)) for n in range(1, 121)])
    reader, store = reader_of(fake, MemoryCursor("7:0"))

    batch = reader.fetch_new()
    assert len(batch) == 50
    for mail in batch:
        reader.ack(mail.ack_token)
    assert store.value == "7:50"
    assert [m.ack_token for m in reader.fetch_new()][:2] == ["51", "52"]


def test_uidvalidity_change_restarts_at_the_newest_uid_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = inbox(*[(n, inbound(n)) for n in range(1, 6)])
    fake.validity["INBOX"] = 99  # the mailbox was rebuilt: the old UIDs mean nothing
    reader, store = reader_of(fake, MemoryCursor("7:2"))

    with caplog.at_level(logging.WARNING, logger="nod"):
        mails = reader.fetch_new()

    assert mails == []  # nothing is replayed as a new reply
    assert store.value == "99:5"
    assert "uidvalidity" in caplog.text.lower()
    assert PASSWORD not in caplog.text


def test_a_cursor_that_cannot_be_read_is_taken_as_lost_place() -> None:
    fake = inbox((1, inbound(1)), (2, inbound(2)))
    reader, store = reader_of(fake, MemoryCursor("not-a-cursor"))

    assert reader.fetch_new() == []
    assert store.value == "7:2"


def test_encoded_and_latin1_headers_parse() -> None:
    encoded = (
        b"Message-ID: <enc@x.example.com>\r\nFrom: =?ISO-8859-1?Q?Ren=E9?= <rene@x.example.com>\r\n"
        b"Subject: =?ISO-8859-1?Q?Caf=E9?=\r\nContent-Type: text/plain; charset=iso-8859-1\r\n"
        b"Content-Transfer-Encoding: quoted-printable\r\n\r\nHola caf=E9\r\n"
    )
    raw_latin1 = (
        b"Message-ID: <raw@x.example.com>\r\nFrom: Jos\xe9 <rene@x.example.com>\r\n"
        b"Subject: Caf\xe9 ma\xf1ana\r\nContent-Type: text/plain; charset=iso-8859-1\r\n\r\n"
        b"Hola caf\xe9\r\n"
    )
    fake = inbox((1, encoded), (2, raw_latin1))
    reader, _ = reader_of(fake, MemoryCursor("7:0"))

    first, second = reader.fetch_new()

    assert first.subject == "Café" and first.text.strip() == "Hola café"
    assert first.from_address == "rene@x.example.com"
    assert second.subject == "Café mañana" and second.text.strip() == "Hola café"
    assert second.from_address == "rene@x.example.com"


def test_message_without_text_part_has_empty_text() -> None:
    picture = (
        b"Message-ID: <pic@x.example.com>\r\nFrom: ana@x.example.com\r\nSubject: look\r\n"
        b"Content-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n\r\niVBORw0KGgo=\r\n"
    )
    fake = inbox((1, picture))
    reader, _ = reader_of(fake, MemoryCursor("7:0"))

    [mail] = reader.fetch_new()

    assert (mail.subject, mail.text) == ("look", "")


def test_a_text_part_in_an_unknown_charset_is_read_with_the_rest() -> None:
    odd = (
        b"Message-ID: <odd@x.example.com>\r\nFrom: ana@x.example.com\r\nSubject: hi\r\n"
        b"Content-Type: text/plain; charset=made-up-9\r\n\r\nplain words\r\n"
    )
    fake = inbox((1, odd), (2, inbound(2)))
    reader, store = reader_of(fake, MemoryCursor("7:0"))

    mails = reader.fetch_new()

    assert [m.ack_token for m in mails] == ["1", "2"]
    assert mails[0].text.strip() == "plain words"  # read as UTF-8, never dropped
    reader.ack("1")
    reader.ack("2")
    assert store.value == "7:2"


BOUNCE = (
    b"Message-ID: <bounce@mx.example.com>\r\nFrom: MAILER-DAEMON@mx.example.com\r\n"
    b"Subject: Undelivered Mail Returned to Sender\r\n"
    b"Content-Type: multipart/report; report-type=delivery-status; boundary=BB\r\n\r\n"
    b"--BB\r\nContent-Type: text/plain\r\n\r\nYour mail could not be delivered.\r\n"
    b"--BB\r\nContent-Type: message/delivery-status\r\n\r\n"
    b"Reporting-MTA: dns; mx.example.com\r\n\r\n"
    b"Final-Recipient: rfc822; gone@brandco.example.com\r\nAction: failed\r\nStatus: 5.1.1\r\n\r\n"
    b"--BB\r\nContent-Type: message/rfc822\r\n\r\n"
    b"Message-ID: <ours@send.example.com>\r\nFrom: sender@send.example.com\r\n"
    b"To: gone@brandco.example.com\r\nSubject: hello\r\n\r\nbody\r\n"
    b"--BB--\r\n"
)


def test_delivery_report_is_flagged_dsn_with_status_and_original_id() -> None:
    fake = inbox((1, BOUNCE))
    reader, _ = reader_of(fake, MemoryCursor("7:0"))

    [mail] = reader.fetch_new()

    assert mail.is_dsn
    assert mail.dsn_status == "5.1.1"
    assert mail.original_message_id == "<ours@send.example.com>"
    assert mail.dsn_recipient == "gone@brandco.example.com"


def test_one_unparseable_message_is_skipped_and_reading_goes_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from nod.adapters import mail_imap

    real = mail_imap.parse_mail

    def picky(raw: bytes, received: datetime, ack_token: str):
        if b"reply2@" in raw:
            raise ValueError("cannot parse ana@brandco.example.com")
        return real(raw, received, ack_token)

    monkeypatch.setattr(mail_imap, "parse_mail", picky)
    fake = inbox((1, inbound(1)), (2, inbound(2)), (3, inbound(3)))
    reader, store = reader_of(fake, MemoryCursor("7:0"))

    with caplog.at_level(logging.WARNING, logger="nod"):
        mails = reader.fetch_new()

    assert [m.ack_token for m in mails] == ["1", "3"]
    assert "ana@brandco" not in caplog.text  # the type and the uid, never the content
    for mail in mails:
        reader.ack(mail.ack_token)
    assert store.value == "7:3"  # the cursor moves beyond the one nobody can read


def test_a_message_that_vanished_between_search_and_fetch_is_skipped() -> None:
    fake = inbox((1, inbound(1)), (2, inbound(2)))
    reader, _ = reader_of(fake, MemoryCursor("7:0"))
    original = fake.uid

    def uid(command: str, *args: str):
        if command == "FETCH" and args[0] == "1":
            return "OK", [None]  # expunged by another client
        return original(command, *args)

    fake.uid = uid  # type: ignore[method-assign]

    assert [m.ack_token for m in reader.fetch_new()] == ["2"]


def test_a_connection_failure_changes_nothing_and_is_raised() -> None:
    fake = inbox((1, inbound(1)))
    fake.fail["select"] = imap_error("connection lost")
    reader, store = reader_of(fake, MemoryCursor("7:0"))

    with pytest.raises(imaplib.IMAP4.error):
        reader.fetch_new()

    assert store.value == "7:0"
    assert fake.logged_out


def test_login_is_quoted_and_the_password_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    fake = inbox()
    fake.fail["login"] = imap_error("LOGIN failed")
    reader, _ = reader_of(fake)

    with caplog.at_level(logging.DEBUG), pytest.raises(imaplib.IMAP4.error):
        reader.fetch_new()

    assert PASSWORD not in caplog.text
    assert ("login", '"sender@send.example.com"') in fake.calls  # quoted: an atom is not safe


def test_sent_folder_found_by_special_use_flag() -> None:
    fake = inbox()
    fake.folders["Sent Items"] = {1: sent_mail(1)}
    reader, _ = reader_of(fake)

    reader.fetch_sent_since("7:0")

    assert ("select", '"Sent Items"', True) in fake.calls
    [listing] = [call for call in fake.calls if call[0] == "list"][:1]
    assert "SPECIAL-USE" in listing[1]


def test_sent_folder_falls_back_to_a_plain_list_and_then_to_sent() -> None:
    plain = FakeImap(
        {"INBOX": {}, "Archive": {}, "Gesendet": {1: sent_mail(1)}},
        listing=(rb'(\HasNoChildren \Sent) "/" Gesendet', rb'(\HasNoChildren) "/" Archive'),
        fail={"list-special-use": imap_error("BAD unknown selection")},
    )
    reader, _ = reader_of(plain)
    reader.fetch_sent_since("7:0")
    assert ("select", "Gesendet", True) in plain.calls

    nothing = FakeImap({"INBOX": {}, "Sent": {}}, listing=(rb'(\HasNoChildren) "/" "INBOX"',))
    reader, _ = reader_of(nothing)
    reader.fetch_sent_since("7:0")
    assert ("select", "Sent", True) in nothing.calls


def test_a_configured_sent_folder_wins_over_the_flag() -> None:
    fake = FakeImap({"INBOX": {}, "Sent Items": {}, "Mine": {1: sent_mail(1)}})
    reader, _ = reader_of(fake, sent_folder="Mine")

    reader.fetch_sent_since("7:0")

    assert ("select", "Mine", True) in fake.calls
    assert not any(call[0] == "list" for call in fake.calls)


def test_fetch_sent_since_returns_sent_mail_and_new_cursor() -> None:
    fake = inbox()
    fake.folders["Sent Items"] = {1: sent_mail(1), 2: sent_mail(2, "bob@brandco.example.com")}
    reader, _ = reader_of(fake)

    mails, cursor = reader.fetch_sent_since("7:1")

    [mail] = mails
    assert mail.message_id_smtp == "<sent2@send.example.com>"
    assert mail.in_reply_to == "<reply1@brandco.example.com>"
    assert mail.to_address == "bob@brandco.example.com"
    assert mail.sent_at == datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
    assert mail.cursor == "7:2" and cursor == "7:2"
    assert reader.fetch_sent_since(cursor) == ([], cursor)  # nothing new: the cursor stays


def test_the_first_sent_read_keeps_a_place_and_a_reset_does_not_replay(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = inbox()
    fake.folders["Sent Items"] = {n: sent_mail(n) for n in range(1, 4)}
    reader, _ = reader_of(fake)

    mails, cursor = reader.fetch_sent_since(None)
    assert [m.message_id_smtp for m in mails] == [f"<sent{n}@send.example.com>" for n in (1, 2, 3)]
    assert cursor == "7:3"

    fake.validity["Sent Items"] = 55
    with caplog.at_level(logging.WARNING, logger="nod"):
        assert reader.fetch_sent_since("7:1") == ([], "55:3")
    assert "uidvalidity" in caplog.text.lower()


def test_one_unreadable_sent_mail_does_not_stop_the_others() -> None:
    fake = inbox()
    fake.folders["Sent Items"] = {1: b"\x00\xff garbage with no headers", 2: sent_mail(2)}
    reader, _ = reader_of(fake)

    mails, cursor = reader.fetch_sent_since("7:0")

    assert [m.message_id_smtp for m in mails][-1] == "<sent2@send.example.com>"
    assert cursor == "7:2"


def sender_of(
    imap: FakeImap | None, *, save_sent: bool = False, sent_folder: str | None = None
) -> SmtpSender:
    mailbox = (
        None
        if imap is None
        else ImapMailbox(
            host="imap.send.example.com",
            port=993,
            login=LOGIN,
            sent_folder=sent_folder,
            imap_factory=lambda host, port: imap,  # type: ignore[arg-type, return-value]
        )
    )
    return SmtpSender(
        host="smtp.send.example.com",
        port=587,
        security="starttls",
        login=LOGIN,
        smtp_factory=lambda host, port, timeout: FakeSmtp(),  # type: ignore[arg-type, return-value]
        imap=mailbox,
        save_sent=save_sent,
    )


def probe(message_id: str = "<abc@send.example.com>") -> SentProbe:
    return SentProbe(message_id_smtp=message_id)


def test_find_sent_true_false_and_none_on_error() -> None:
    fake = inbox()
    fake.folders["Sent Items"] = {1: plain_email().as_bytes()}
    sender = sender_of(fake)

    assert sender.find_sent(probe()) is True
    assert sender.find_sent(probe("<other@send.example.com>")) is False
    assert sender.find_sent(probe("abc@send.example.com")) is True  # brackets or not

    fake.fail["select"] = imap_error("down")
    assert sender.find_sent(probe()) is UNKNOWN_SENT

    broken = FakeImap({"INBOX": {}}, fail={"login": OSError("no route")})
    assert sender_of(broken).find_sent(probe()) is UNKNOWN_SENT


def test_find_sent_does_not_take_a_longer_id_for_ours() -> None:
    other = plain_email()
    del other["Message-ID"]
    other["Message-ID"] = "<xabc@send.example.com>"
    fake = inbox()
    fake.folders["Sent Items"] = {1: other.as_bytes()}

    assert sender_of(fake).find_sent(probe()) is False


def test_find_sent_is_unknown_when_there_is_no_sent_folder_to_ask() -> None:
    fake = FakeImap({"INBOX": {}}, listing=())  # no flag and no folder named Sent
    assert sender_of(fake).find_sent(probe()) is UNKNOWN_SENT


@pytest.mark.parametrize("bad", ['<a"b@x>', "<a\\b@x>", "<a b@x>", "<a\r\nb@x>", "<é@x>", ""])
def test_find_sent_never_puts_an_unsafe_id_in_a_command(bad: str) -> None:
    fake = inbox()
    assert sender_of(fake).find_sent(probe(bad)) is UNKNOWN_SENT
    assert not any(call[:2] == ("uid", "SEARCH") for call in fake.calls)


def test_find_sent_without_imap_still_cannot_tell() -> None:
    assert sender_of(None).find_sent(probe()) is None


def test_save_sent_appends_accepted_message_once() -> None:
    fake = inbox()
    sender = sender_of(fake, save_sent=True)
    email = plain_email()
    email["From"] = "sender@send.example.com"

    result = sender.send(email)

    assert isinstance(result, Accepted)
    [(folder, copy)] = fake.appended
    assert folder == "Sent Items"
    assert b"Message-ID: <abc@send.example.com>" in copy
    assert b"\r\n" in copy  # on the wire the same way it was sent


def test_save_sent_off_appends_nothing_and_failures_to_save_do_not_change_the_result(
    caplog: pytest.LogCaptureFixture,
) -> None:
    email = plain_email()
    email["From"] = "sender@send.example.com"
    quiet = inbox()
    assert isinstance(sender_of(quiet).send(email), Accepted)
    assert quiet.appended == []

    broken = inbox()
    broken.fail["append"] = imap_error("quota")
    with caplog.at_level(logging.WARNING, logger="nod"):
        assert isinstance(sender_of(broken, save_sent=True).send(email), Accepted)
    assert PASSWORD not in caplog.text


def test_only_an_accepted_message_is_saved() -> None:
    email = plain_email()
    email["From"] = "sender@send.example.com"
    for step, outcome in (("data", (451, b"later")), ("rcpt", (550, b"no"))):
        fake, smtp = inbox(), FakeSmtp(fail={step: outcome})
        sender = sender_of(fake, save_sent=True)
        sender._factory = lambda host, port, timeout, smtp=smtp: smtp  # type: ignore[assignment]
        assert isinstance(sender.send(email), Uncertain | Rejected)
        assert fake.appended == []


def settings_with(tmp_path: Path, **extra: object) -> Settings:
    logins = tmp_path / "logins.json"
    logins.write_text('{"sender@send.example.com": {"password": "pw1"}}', encoding="utf-8")
    return Settings(
        database_url="postgresql+psycopg://u:p@127.0.0.1:1/x",
        mail_provider="smtp",
        mail_smtp_host="smtp.send.example.com",
        mail_credentials_file=logins,
        _env_file=None,
        **extra,  # type: ignore[arg-type]
    )


def test_build_mail_reader_returns_the_imap_reader_for_smtp(tmp_path: Path) -> None:
    settings = settings_with(
        tmp_path,
        mail_reader="provider",
        mail_imap_host="imap.send.example.com",
        mail_imap_sent_folder="Sent Items",
    )

    reader = build_mail_reader(settings, MemoryCursor(), mailbox="Sender@Send.Example.com")

    assert isinstance(reader, ImapMailReader)
    with pytest.raises(ValueError, match="cursor store"):
        build_mail_reader(settings, None)


def test_a_mailbox_without_a_login_has_no_reader_and_the_reason_names_no_address(
    tmp_path: Path,
) -> None:
    settings = settings_with(tmp_path, mail_reader="provider", mail_imap_host="imap.x.example.com")

    with pytest.raises(MailReaderUnavailable, match="NOD_MAIL_CREDENTIALS_FILE") as refused:
        imap_reader(settings, MemoryCursor(), "nobody@send.example.com")
    assert "nobody@" not in str(refused.value)


def test_the_imap_settings_and_their_rules(tmp_path: Path) -> None:
    settings = settings_with(tmp_path, mail_imap_host="imap.send.example.com")
    assert (settings.mail_imap_port, settings.mail_imap_sent_folder) == (993, None)
    assert settings.mail_save_sent is False

    with pytest.raises(ValueError, match="NOD_MAIL_IMAP_HOST"):
        settings_with(tmp_path, mail_reader="provider")
    with pytest.raises(ValueError, match="NOD_MAIL_IMAP_HOST"):
        settings_with(tmp_path, mail_save_sent=True)
    with pytest.raises(ValueError):
        settings_with(tmp_path, mail_imap_host="imap.x.example.com", mail_imap_port=0)


def test_the_sender_factory_wires_the_imap_lookup_and_save_sent(tmp_path: Path) -> None:
    from nod.adapters.mail_smtp import smtp_sender

    plain = smtp_sender(settings_with(tmp_path), "sender@send.example.com")
    wired = smtp_sender(
        settings_with(tmp_path, mail_imap_host="imap.send.example.com", mail_save_sent=True),
        "sender@send.example.com",
    )

    assert plain.find_sent(probe()) is None and plain._imap is None
    assert wired._imap is not None and wired._save_sent is True


def refuse_fetch(fake: FakeImap, *refused: str) -> None:
    """The server answers a tagged NO to FETCH of these UIDs (a corrupt message)."""
    original = fake.uid

    def uid(command: str, *args: str):
        if command == "FETCH" and args[0] in refused:
            return "NO", [b"message is corrupt"]
        return original(command, *args)

    fake.uid = uid  # type: ignore[method-assign]


def test_a_uid_the_server_refuses_to_fetch_is_passed_over_after_repeated_reads(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = inbox((1, inbound(1)), (2, inbound(2)), (3, inbound(3)))
    refuse_fetch(fake, "2")
    reader, store = reader_of(fake, MemoryCursor("7:0"))

    for _ in range(2):  # the first reads may be a hiccup: nothing moves
        with pytest.raises(imaplib.IMAP4.error):
            reader.fetch_new()
        assert store.value == "7:0"

    with caplog.at_level(logging.ERROR, logger="nod"):
        mails = reader.fetch_new()  # the same UID refused three reads in a row

    assert [m.ack_token for m in mails] == ["1", "3"]
    assert "passed over" in caplog.text
    for mail in mails:
        reader.ack(mail.ack_token)
    assert store.value == "7:3"


def test_a_refusal_that_goes_away_does_not_count_against_the_uid() -> None:
    fake = inbox((1, inbound(1)), (2, inbound(2)))
    reader, _ = reader_of(fake, MemoryCursor("7:0"))
    original = fake.uid
    refuse_fetch(fake, "2")
    for _ in range(2):
        with pytest.raises(imaplib.IMAP4.error):
            reader.fetch_new()
    fake.uid = original  # type: ignore[method-assign]

    assert [m.ack_token for m in reader.fetch_new()] == ["1", "2"]
    refuse_fetch(fake, "2")
    with pytest.raises(imaplib.IMAP4.error):  # the count started again
        reader.fetch_new()


def test_a_sent_uid_the_server_refuses_is_passed_over_after_repeated_reads() -> None:
    fake = inbox()
    fake.folders["Sent Items"] = {n: sent_mail(n) for n in range(1, 4)}
    refuse_fetch(fake, "2")
    reader, _ = reader_of(fake)

    for _ in range(2):
        with pytest.raises(imaplib.IMAP4.error):
            reader.fetch_sent_since("7:0")

    mails, cursor = reader.fetch_sent_since("7:0")

    assert [m.message_id_smtp for m in mails] == [
        "<sent1@send.example.com>",
        "<sent3@send.example.com>",
    ]
    assert cursor == "7:3"


@pytest.mark.parametrize("failure", [imap_error("BYE"), OSError("reset")])
def test_a_failed_logout_still_closes_the_socket(failure: Exception) -> None:
    fake = FakeImap({"INBOX": {}, "Sent Items": {}}, fail={"logout": failure})
    reader, _ = reader_of(fake)

    assert reader.fetch_new() == []

    assert fake.shut_down is True


def test_a_clean_logout_needs_no_second_close() -> None:
    fake = inbox()
    reader, _ = reader_of(fake)

    reader.fetch_new()

    assert fake.logged_out is True
    assert fake.shut_down is False

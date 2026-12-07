"""dsn.parse: delivery status notifications, in RFC 3464 and in the two common other shapes."""

import pytest
from fixtures.eml import DEFAULT_ID, DEFAULT_RECIPIENT, load_eml, mail_from

from nod.adapters import dsn


@pytest.mark.parametrize(
    ("name", "status", "hard"),
    [
        ("dsn_rfc3464", "5.1.1", True),
        ("dsn_m365", "5.1.1", True),
        ("dsn_gmail", "4.4.1", False),
        ("dsn_soft", "4.2.2", False),
    ],
)
def test_every_shape_gives_the_status_the_original_and_the_recipient(name, status, hard) -> None:
    report = dsn.parse(load_eml(name))

    assert report is not None
    assert report.status == status
    assert report.hard is hard
    assert report.original_message_id == DEFAULT_ID
    assert report.recipient == DEFAULT_RECIPIENT


def test_the_status_field_wins_over_the_diagnostic_code() -> None:
    raw = load_eml("dsn_rfc3464").replace(
        b"Diagnostic-Code: smtp; 550 5.1.1 User unknown",
        b"Diagnostic-Code: smtp; 554 5.7.1 blocked",
    )

    assert dsn.parse(raw).status == "5.1.1"


def test_the_diagnostic_code_gives_the_status_when_there_is_no_status_field() -> None:
    raw = load_eml("dsn_rfc3464").replace(b"Status: 5.1.1\r\n", b"")

    assert dsn.parse(raw).status == "5.1.1"


def test_the_action_gives_a_status_class_when_nothing_else_does() -> None:
    raw = load_eml("dsn_rfc3464")
    raw = raw.replace(b"Status: 5.1.1\r\n", b"").replace(b"Diagnostic-Code: ", b"X-Note: ")

    report = dsn.parse(raw)

    assert report.status == "5.0.0"
    assert report.hard


def test_a_report_with_no_status_at_all_is_not_hard() -> None:
    raw = load_eml("dsn_rfc3464")
    raw = raw.replace(b"Status: 5.1.1\r\n", b"").replace(b"Diagnostic-Code: ", b"X-Note: ")
    raw = raw.replace(b"Action: failed\r\n", b"")

    report = dsn.parse(raw)

    assert report is not None
    assert report.status == ""
    assert not report.hard


def test_the_original_is_found_in_the_in_reply_to_when_no_part_carries_it() -> None:
    raw = load_eml("dsn_rfc3464")
    raw = raw.replace(b"Original-Message-ID: " + DEFAULT_ID.encode() + b"\r\n", b"")
    raw = raw.replace(b"Message-ID: " + DEFAULT_ID.encode() + b"\r\n", b"X-Gone: 1\r\n")
    raw = raw.replace(
        b"MIME-Version: 1.0", b"In-Reply-To: " + DEFAULT_ID.encode() + b"\r\nMIME-Version: 1.0"
    )

    assert dsn.parse(raw).original_message_id == DEFAULT_ID


def test_a_dsn_that_names_no_original_has_none() -> None:
    raw = load_eml("dsn_soft").replace(b"Message-ID: " + DEFAULT_ID.encode(), b"X-Gone: 1")

    assert dsn.parse(raw).original_message_id is None


def test_an_ordinary_reply_is_not_a_dsn() -> None:
    assert dsn.parse(load_eml("quote_gmail")) is None


def test_mail_from_a_daemon_with_no_report_and_no_original_is_not_a_dsn() -> None:
    raw = (
        b"From: MAILER-DAEMON@mx.example.org\r\nSubject: hello\r\n"
        b"Message-ID: <x@mx.example.org>\r\n\r\nSomething else.\r\n"
    )

    assert dsn.parse(raw) is None


@pytest.mark.parametrize(
    "garbage", [b"", b"\x00\xff\xfe", b"Content-Type: multipart/report\r\n\r\n"]
)
def test_unreadable_input_is_not_a_dsn_and_does_not_raise(garbage) -> None:
    assert dsn.parse(garbage) is None


def test_the_reader_fills_the_dsn_fields() -> None:
    bounce = mail_from("dsn_m365")
    plain = mail_from("quote_gmail")

    assert (bounce.is_dsn, bounce.dsn_status, bounce.original_message_id) == (
        True,
        "5.1.1",
        DEFAULT_ID,
    )
    assert bounce.dsn_recipient == DEFAULT_RECIPIENT
    assert (plain.is_dsn, plain.dsn_status, plain.original_message_id) == (False, None, None)

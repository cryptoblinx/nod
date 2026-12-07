"""The sender adapters and the MIME the dry run writes (no database for the adapters)."""

import hashlib
from email import message_from_bytes, policy
from email.message import EmailMessage

import pytest
from fixtures.pipeline import (
    BASE_URL,
    make_campaign,
    make_contact,
    make_footer,
    make_lead,
    make_mailbox,
    make_message,
)

from nod.adapters.sender import (
    Accepted,
    DisabledSender,
    DryRunSender,
    LiveSenderUnavailable,
    LiveSendingLocked,
    SenderDisabled,
    SentProbe,
    sender_for,
)
from nod.domain.legal.footer import footer_for_contact
from nod.domain.sending.mime import build_email

MESSAGE_ID = "<abc123@send.example.com>"


def sample_email(message_id: str = MESSAGE_ID) -> EmailMessage:
    email = EmailMessage()
    email["Message-ID"] = message_id
    email["To"] = "ana@brandco.example.com"
    email["Subject"] = "Hello"
    email.set_content("Body text")
    return email


def test_dry_run_writes_one_eml_named_by_the_hash_of_the_message_id(tmp_path) -> None:
    sender = DryRunSender(tmp_path / "outbox")

    result = sender.send(sample_email())

    assert result == Accepted(provider_id=None)
    expected = hashlib.sha256(MESSAGE_ID.encode()).hexdigest()[:32] + ".eml"
    [written] = list((tmp_path / "outbox").iterdir())
    assert written.name == expected
    assert b"Body text" in written.read_bytes()


def test_the_dry_run_file_name_holds_nothing_of_the_lead(tmp_path) -> None:
    DryRunSender(tmp_path).send(sample_email())

    [written] = list(tmp_path.iterdir())
    for secret in ("ana", "brandco", "Hello", "abc123"):
        assert secret not in written.name


def test_dry_run_finds_what_it_wrote_and_nothing_else(tmp_path) -> None:
    sender = DryRunSender(tmp_path)
    sender.send(sample_email())

    assert sender.find_sent(SentProbe(MESSAGE_ID)) is True
    assert sender.find_sent(SentProbe("<other@send.example.com>")) is False


def test_the_disabled_sender_refuses_to_send(tmp_path) -> None:
    sender = DisabledSender()

    with pytest.raises(SenderDisabled):
        sender.send(sample_email())
    assert sender.find_sent(SentProbe(MESSAGE_ID)) is None


def test_sender_for_picks_by_mode(tmp_path) -> None:
    assert isinstance(sender_for("disabled", gate_complete=False, outbox=tmp_path), DisabledSender)
    dry = sender_for("dry_run", gate_complete=True, outbox=tmp_path)
    assert isinstance(dry, DryRunSender)


def test_live_is_locked_while_the_gate_is_open(tmp_path) -> None:
    with pytest.raises(LiveSendingLocked):
        sender_for("live", gate_complete=False, outbox=tmp_path)


def test_live_has_no_sender_even_with_the_gate_complete(tmp_path) -> None:
    with pytest.raises(LiveSenderUnavailable):
        sender_for("live", gate_complete=True, outbox=tmp_path)


def test_an_unknown_mode_is_refused(tmp_path) -> None:
    with pytest.raises(ValueError):
        sender_for("smtp", gate_complete=True, outbox=tmp_path)


def built(db, *, step_number: int = 1, in_reply_to: str | None = None):
    mailbox = make_mailbox(db)
    campaign = make_campaign(db, mailbox=mailbox)
    footer = make_footer(db)
    contact = make_contact(db, campaign=campaign, lead_id=make_lead(db, campaign=campaign).id)
    message = make_message(
        db, contact=contact, step_number=step_number, footer=footer, approved_by="owner"
    )
    message.in_reply_to = in_reply_to
    text = footer_for_contact(footer, token=contact.unsubscribe_token, base_url=BASE_URL)
    url = f"{BASE_URL}/u/{contact.unsubscribe_token}"
    email = build_email(
        message=message, contact=contact, mailbox=mailbox, footer_text=text, unsubscribe_url=url
    )
    return email, message, contact, mailbox, text, url


def test_build_email_sets_the_headers_and_the_plain_text_body(engine, db) -> None:
    email, message, contact, mailbox, footer_text, url = built(db)

    assert email["Message-ID"] == message.message_id_smtp
    assert email["Subject"] == message.subject
    assert email["To"] == contact.email
    assert mailbox.address in email["From"]
    assert "Example Sender" in email["From"]
    assert email["List-Unsubscribe"] == f"<{url}>"
    assert email["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert email["In-Reply-To"] is None
    assert email["Date"] is not None
    parsed = message_from_bytes(email.as_bytes(), policy=policy.default)
    body = parsed.get_content()
    assert body.startswith(message.body)
    assert body.rstrip("\n").endswith(footer_text)
    assert message.body + "\n\n" + footer_text in body.replace("\r\n", "\n")


def test_a_follow_up_threads_on_the_message_it_answers(engine, db) -> None:
    parent = "<first@send.example.com>"

    email, *_ = built(db, step_number=2, in_reply_to=parent)

    assert email["In-Reply-To"] == parent
    assert email["References"] == parent


def test_a_first_email_has_no_thread_headers(engine, db) -> None:
    email, *_ = built(db, step_number=1, in_reply_to="<ignored@send.example.com>")

    assert email["In-Reply-To"] is None
    assert email["References"] is None

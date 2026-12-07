"""The SMTP sender, against a fake connection that records every call (no network).

The point is the line the sender draws at DATA: before it nothing can have been delivered, so a
failure is a rejection; from the moment DATA is sent a failure is uncertain, never a rejection,
or the worker would send the same email twice.
"""

import logging
import smtplib
from pathlib import Path

import pytest
from fixtures.graph import plain_email
from pydantic import SecretStr

from nod.adapters import mail_smtp
from nod.adapters.mail_credentials import MailLogin
from nod.adapters.mail_smtp import SmtpSender, smtp_sender
from nod.adapters.sender import (
    Accepted,
    LiveSenderUnavailable,
    Rejected,
    SentProbe,
    Uncertain,
)
from nod.config import Settings

PASSWORD = "pw-never-shown-0451"
LOGIN = MailLogin(username="sender@send.example.com", password=SecretStr(PASSWORD))


class FakeSmtp:
    """Records the calls; `fail` maps a call name to an exception or a (code, reply) to return."""

    def __init__(self, fail: dict[str, object] | None = None) -> None:
        self.calls: list[str] = []
        self.fail = fail or {}
        self.sent: list[tuple[str, object]] = []
        self.rcpts: list[str] = []
        self.sender = ""
        self.payload = b""
        self.starttls_context: object = None

    def _step(self, name: str, ok: tuple[int, bytes] = (250, b"ok")) -> tuple[int, bytes]:
        self.calls.append(name)
        outcome = self.fail.get(name)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome if isinstance(outcome, tuple) else ok

    def ehlo(self) -> tuple[int, bytes]:
        return self._step("ehlo")

    def starttls(self, *, context: object = None) -> tuple[int, bytes]:
        self.starttls_context = context
        return self._step("starttls", (220, b"go"))

    def login(self, user: str, password: str) -> tuple[int, bytes]:
        self.sent.append((user, password))
        return self._step("login", (235, b"ok"))

    def mail(self, sender: str, options: object = ()) -> tuple[int, bytes]:
        self.sender = sender
        return self._step("mail")

    def rcpt(self, recipient: str, options: object = ()) -> tuple[int, bytes]:
        self.rcpts.append(recipient)
        return self._step("rcpt")

    def data(self, payload: object) -> tuple[int, bytes]:
        assert isinstance(payload, bytes)
        self.payload = payload
        return self._step("data", (250, b"queued"))

    def quit(self) -> tuple[int, bytes]:
        return self._step("quit", (221, b"bye"))

    def close(self) -> None:
        self.calls.append("close")


def sender_with(fake: FakeSmtp, security: str = "starttls") -> tuple[SmtpSender, list[tuple]]:
    made: list[tuple] = []

    def factory(host: str, port: int, timeout: float) -> FakeSmtp:
        made.append((host, port, timeout))
        return fake

    sender = SmtpSender(
        host="smtp.send.example.com",
        port=587,
        security=security,  # type: ignore[arg-type]
        login=LOGIN,
        smtp_factory=factory,  # type: ignore[arg-type]
    )
    return sender, made


def email_with_sender():
    email = plain_email()
    email["From"] = "Ada <sender@send.example.com>"
    return email


def test_an_accepted_message_without_a_message_id_has_no_provider_id() -> None:
    email = email_with_sender()
    del email["Message-ID"]
    sender, _ = sender_with(FakeSmtp())

    assert sender.send(email) == Accepted(provider_id=None)


def test_accepted_send_returns_our_message_id() -> None:
    fake = FakeSmtp()
    sender, made = sender_with(fake)

    result = sender.send(email_with_sender())

    assert result == Accepted(provider_id="<abc@send.example.com>")
    assert made == [("smtp.send.example.com", 587, mail_smtp.TIMEOUT_SECONDS)]
    assert fake.sender == "sender@send.example.com"
    assert fake.rcpts == ["ana@brandco.example.com"]
    assert b"Message-ID: <abc@send.example.com>\r\n" in fake.payload
    assert b"\n" not in fake.payload.replace(b"\r\n", b"")  # SMTP policy: CRLF only
    assert fake.sent == [("sender@send.example.com", PASSWORD)]


def test_starttls_then_login_then_send() -> None:
    fake = FakeSmtp()
    sender, _ = sender_with(fake)

    sender.send(email_with_sender())

    assert fake.calls == ["ehlo", "starttls", "ehlo", "login", "mail", "rcpt", "data", "quit"]
    assert fake.starttls_context is not None  # certificates are checked


def test_tls_mode_uses_smtp_ssl_and_no_starttls(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSmtp()
    sender, _ = sender_with(fake, "tls")
    sender.send(email_with_sender())
    assert fake.calls == ["ehlo", "login", "mail", "rcpt", "data", "quit"]

    built: list[tuple[str, dict]] = []

    def fake_ssl(host: str, port: int, **kwargs: object) -> FakeSmtp:
        built.append((host, kwargs))
        return FakeSmtp()

    monkeypatch.setattr(mail_smtp.smtplib, "SMTP_SSL", fake_ssl)
    SmtpSender(host="h.example.com", port=465, security="tls", login=LOGIN).send(
        email_with_sender()
    )
    assert built and built[0][1]["context"] is not None
    assert built[0][1]["timeout"] == mail_smtp.TIMEOUT_SECONDS


def test_permanent_5xx_on_recipient_is_rejected_permanent() -> None:
    refused = smtplib.SMTPRecipientsRefused({"ana@brandco.example.com": (550, b"no such user")})
    fake = FakeSmtp({"rcpt": refused})
    sender, _ = sender_with(fake)

    assert sender.send(email_with_sender()) == Rejected(code=550, permanent=True)
    assert "data" not in fake.calls
    assert fake.calls[-1] == "quit"


def test_a_5xx_reply_to_rcpt_is_permanent_too() -> None:
    sender, _ = sender_with(FakeSmtp({"rcpt": (550, b"unknown")}))
    assert sender.send(email_with_sender()) == Rejected(code=550, permanent=True)


@pytest.mark.parametrize(
    "reply",
    [
        (554, b"5.7.1 Relay access denied"),
        (550, b"5.7.1 blocked by policy"),
        (550, b"5.7.708 Service unavailable, traffic not accepted"),
        (554, b"transaction failed"),
        (552, b"5.2.2 mailbox full of ours"),
    ],
)
def test_a_policy_rejection_at_rcpt_is_not_a_hard_bounce(reply: tuple[int, bytes]) -> None:
    fake = FakeSmtp({"rcpt": reply})
    sender, _ = sender_with(fake)

    assert sender.send(email_with_sender()) == Rejected(code=reply[0], permanent=False)
    assert "data" not in fake.calls


@pytest.mark.parametrize(
    "reply",
    [
        (550, b"5.1.1 user unknown"),
        (553, b"5.1.3 bad address syntax"),
        (551, b"user not local"),
        (550, b"no such user"),
        (553, b"mailbox name not allowed"),
    ],
)
def test_an_unknown_mailbox_at_rcpt_stays_permanent(reply: tuple[int, bytes]) -> None:
    sender, _ = sender_with(FakeSmtp({"rcpt": reply}))
    assert sender.send(email_with_sender()) == Rejected(code=reply[0], permanent=True)


def test_a_refused_recipients_error_with_a_policy_code_is_not_permanent() -> None:
    refused = smtplib.SMTPRecipientsRefused({"a@b.example.com": (554, b"5.7.1 Relay denied")})
    sender, _ = sender_with(FakeSmtp({"rcpt": refused}))
    assert sender.send(email_with_sender()) == Rejected(code=554, permanent=False)


def test_4xx_before_data_is_rejected_temporary() -> None:
    fake = FakeSmtp({"mail": (451, b"try later")})
    sender, _ = sender_with(fake)

    assert sender.send(email_with_sender()) == Rejected(code=451, permanent=False)
    assert "data" not in fake.calls


def test_a_5xx_on_the_sender_is_our_problem_not_the_address() -> None:
    sender, _ = sender_with(FakeSmtp({"mail": (553, b"sender not allowed")}))
    assert sender.send(email_with_sender()) == Rejected(code=553, permanent=False)


@pytest.mark.parametrize(
    ("step", "error"),
    [
        ("factory", OSError("unreachable")),
        ("ehlo", smtplib.SMTPServerDisconnected("gone")),
        ("starttls", smtplib.SMTPNotSupportedError("no starttls")),
        ("login", smtplib.SMTPAuthenticationError(535, b"bad credentials")),
        ("mail", TimeoutError("slow")),
    ],
)
def test_connect_or_login_failure_is_rejected_temporary(step: str, error: Exception) -> None:
    fake = FakeSmtp({} if step == "factory" else {step: error})

    def factory(host: str, port: int, timeout: float) -> FakeSmtp:
        if step == "factory":
            raise error
        return fake

    sender = SmtpSender(
        host="h.example.com",
        port=587,
        security="starttls",
        login=LOGIN,
        smtp_factory=factory,  # type: ignore[arg-type]
    )

    result = sender.send(email_with_sender())

    assert isinstance(result, Rejected)
    assert result.permanent is False
    assert "data" not in fake.calls  # nothing was sent
    if step == "starttls":
        assert "login" not in fake.calls  # never a password over a plain connection


@pytest.mark.parametrize(
    "outcome",
    [
        smtplib.SMTPServerDisconnected("connection lost"),
        smtplib.SMTPDataError(554, b"transaction failed"),
        TimeoutError("no final reply"),
        OSError("reset"),
        (451, b"not accepted"),
    ],
)
def test_drop_after_data_is_uncertain_not_rejected(outcome: object) -> None:
    fake = FakeSmtp({"data": outcome})
    sender, _ = sender_with(fake)

    result = sender.send(email_with_sender())

    assert isinstance(result, Uncertain)
    assert fake.calls[-1] == "quit"


@pytest.mark.parametrize("step", ["ehlo", "starttls", "login"])
def test_a_failed_open_closes_the_connection(step: str) -> None:
    fake = FakeSmtp({step: smtplib.SMTPServerDisconnected("gone")})
    sender, _ = sender_with(fake)

    assert isinstance(sender.send(email_with_sender()), Rejected)
    assert "close" in fake.calls


def test_a_non_ascii_password_is_rejected_not_uncertain() -> None:
    class AsciiOnly(FakeSmtp):
        def login(self, user: str, password: str) -> tuple[int, bytes]:
            password.encode("ascii")  # what smtplib does: raises UnicodeEncodeError
            return super().login(user, password)

    fake = AsciiOnly()
    login = MailLogin(username="u@send.example.com", password=SecretStr("pässwörd"))
    sender = SmtpSender(
        host="h.example.com",
        port=587,
        security="starttls",
        login=login,
        smtp_factory=lambda *_: fake,  # type: ignore[arg-type,return-value]
    )

    assert sender.send(email_with_sender()) == Rejected(code=0, permanent=False)
    assert "data" not in fake.calls


def test_a_message_that_cannot_be_built_is_rejected_before_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSmtp()
    sender, _ = sender_with(fake)
    email = email_with_sender()

    def boom(*_args: object, **_kwargs: object) -> bytes:
        raise ValueError("cannot serialise")

    monkeypatch.setattr(type(email), "as_bytes", boom)

    assert sender.send(email) == Rejected(code=0, permanent=False)
    assert "data" not in fake.calls


def test_a_quit_that_fails_does_not_change_the_result() -> None:
    sender, _ = sender_with(FakeSmtp({"quit": smtplib.SMTPServerDisconnected("closed")}))
    assert isinstance(sender.send(email_with_sender()), Accepted)

    sender, _ = sender_with(
        FakeSmtp({"data": smtplib.SMTPServerDisconnected("x"), "quit": OSError("y")})
    )
    assert isinstance(sender.send(email_with_sender()), Uncertain)


def test_auth_failure_message_names_the_setting_never_the_path_or_the_login(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    file = tmp_path / "mail-logins.json"
    error = smtplib.SMTPAuthenticationError(535, PASSWORD.encode())  # a server may echo it
    sender = SmtpSender(
        host="h.example.com",
        port=587,
        security="starttls",
        login=LOGIN,
        smtp_factory=lambda *_: FakeSmtp({"login": error}),  # type: ignore[arg-type,return-value]
    )

    with caplog.at_level(logging.DEBUG):
        result = sender.send(email_with_sender())

    assert result == Rejected(code=535, permanent=False)
    assert "NOD_MAIL_CREDENTIALS_FILE" in caplog.text
    assert str(file) not in caplog.text and file.name not in caplog.text
    assert LOGIN.username not in caplog.text
    assert PASSWORD not in caplog.text


def test_find_sent_cannot_tell_yet() -> None:
    sender, _ = sender_with(FakeSmtp())
    assert sender.find_sent(SentProbe(message_id_smtp="<abc@send.example.com>")) is None


def test_the_factory_reads_the_login_of_the_mailbox_from_the_file(
    app_settings: Settings, tmp_path: Path
) -> None:
    file = tmp_path / "logins.json"
    file.write_text(
        '{"Sender@Send.Example.com": {"password": "pw1"},'
        ' "b@send.example.com": {"password": "pw2"}}',
        encoding="utf-8",
    )
    settings = Settings(
        database_url=app_settings.database_url,
        mail_provider="smtp",
        mail_smtp_host="smtp.send.example.com",
        mail_credentials_file=file,
        _env_file=None,
    )

    sender = smtp_sender(settings, "SENDER@send.example.com")
    assert isinstance(sender, SmtpSender)
    assert (sender.host, sender.port, sender.security) == ("smtp.send.example.com", 587, "starttls")
    assert sender.login.username == "Sender@Send.Example.com"

    with pytest.raises(LiveSenderUnavailable, match="NOD_MAIL_CREDENTIALS_FILE") as refused:
        smtp_sender(settings, "nobody@send.example.com")
    # The reason names the setting: never the address, never the path of the file.
    assert "nobody@" not in str(refused.value)
    assert file.name not in str(refused.value)
    with pytest.raises(LiveSenderUnavailable):
        smtp_sender(settings, None)  # no mailbox named and no NOD_MAIL_USER

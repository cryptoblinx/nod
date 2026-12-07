"""A plain SMTP server as the mail provider (standard library only).

The session is driven step by step (`ehlo`, `starttls`, `login`, `mail`, `rcpt`, `data`) rather
than with `send_message`, so the code knows exactly where it stopped. That line is the safety of
the whole sender:

- before `data()` is called nothing can have been delivered: a failure is a `Rejected`;
- once `data()` has been called the server may have taken the mail whatever we saw next (a dropped
  connection, a timeout, a missing or odd final reply): the answer is `Uncertain`, never
  `Rejected`, so the worker never sends the same email twice.

Only a final 250 after the message is `Accepted`. A `Rejected` is permanent only when the server
says the recipient's mailbox is wrong (see `_address_fault`): a policy refusal (554, 5.7.x relay
denied or blocklisted), a refused sender, a login error or a 5xx elsewhere is our problem, and a
retry must not burn the lead. Logs carry codes, never
a reply text (a server may echo a password), an address or a body.

`find_sent` asks the sent folder over IMAP (see mail_imap.py) when NOD_MAIL_IMAP_HOST is set, and
says None (cannot tell) when it is not or when the lookup fails. With NOD_MAIL_SAVE_SENT the sender
also appends each accepted message to that folder, for servers that keep no copy of their own; a
failed copy never changes the result of the send.
"""

import logging
import re
import smtplib
import ssl
from collections.abc import Callable
from email.message import EmailMessage
from email.policy import SMTP as SMTP_POLICY
from email.utils import getaddresses, parseaddr
from typing import Literal

from nod.adapters.mail_credentials import NO_LOGIN, MailLogin, login_for
from nod.adapters.mail_imap import ImapMailbox, imap_mailbox
from nod.adapters.sender import (
    Accepted,
    LiveSenderUnavailable,
    Rejected,
    SendResult,
    SentProbe,
    Uncertain,
)
from nod.config import Settings

log = logging.getLogger("nod.smtp")

TIMEOUT_SECONDS = 30.0
NOT_CONNECTED = 0  # the code of a rejection that never reached an SMTP reply
ACCEPTED = 250
RECIPIENT_OK = (250, 251)
ADDRESS_FAULT_CODES = (550, 551, 553)  # unknown or wrong mailbox, when no enhanced code says more
ENHANCED_STATUS = re.compile(rb"^\s*([245])\.(\d{1,3})\.\d{1,3}\b")
UNKNOWN_RECIPIENT = 1  # enhanced status 5.1.x: the address is the problem

Security = Literal["starttls", "tls"]
SmtpFactory = Callable[[str, int, float], smtplib.SMTP]


def _code_of(error: smtplib.SMTPException) -> int:
    code = getattr(error, "smtp_code", None)
    if isinstance(code, int):
        return code
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        codes = [pair[0] for pair in error.recipients.values()]
        return codes[0] if codes else NOT_CONNECTED
    return NOT_CONNECTED


def _address_fault(code: int, reply: object) -> bool:
    """Does a reply to RCPT blame the address (permanent) rather than us or our policy?

    With an enhanced status code only 5.1.x counts. Without one, 550, 551 and 553 do. 554 and
    5.7.x (relay denied, blocklisted, sender policy) say nothing about the recipient.
    """
    if not 500 <= code < 600:
        return False
    text = reply if isinstance(reply, bytes) else str(reply or "").encode("utf-8", "replace")
    enhanced = ENHANCED_STATUS.match(text)
    if enhanced is not None:
        return enhanced.group(1) == b"5" and int(enhanced.group(2)) == UNKNOWN_RECIPIENT
    return code in ADDRESS_FAULT_CODES


def _refused_reply(error: smtplib.SMTPRecipientsRefused) -> tuple[int, object]:
    pairs = list(error.recipients.values())
    return (pairs[0][0], pairs[0][1]) if pairs else (NOT_CONNECTED, b"")


class SmtpSender:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        security: Security,
        login: MailLogin,
        smtp_factory: SmtpFactory | None = None,
        imap: ImapMailbox | None = None,
        save_sent: bool = False,
    ) -> None:
        self.host, self.port, self.security, self.login = host, port, security, login
        self._factory = smtp_factory
        self._imap = imap
        self._save_sent = save_sent and imap is not None

    def _connect(self) -> smtplib.SMTP:
        if self._factory is not None:
            return self._factory(self.host, self.port, TIMEOUT_SECONDS)
        if self.security == "tls":
            return smtplib.SMTP_SSL(
                self.host,
                self.port,
                timeout=TIMEOUT_SECONDS,
                context=ssl.create_default_context(),
            )
        return smtplib.SMTP(self.host, self.port, timeout=TIMEOUT_SECONDS)

    def _open(self) -> smtplib.SMTP:
        """A logged-in session. Never a password over a connection that did not become TLS."""
        connection = self._connect()
        try:
            connection.ehlo()
            if self.security == "starttls":
                connection.starttls(context=ssl.create_default_context())
                connection.ehlo()
            try:
                connection.login(self.login.username, self.login.password.get_secret_value())
            except smtplib.SMTPAuthenticationError as error:
                # The code only: no address, no user name, no path of the credentials file.
                log.warning(
                    "smtp login refused code=%s: check the login of this mailbox in the file"
                    " NOD_MAIL_CREDENTIALS_FILE names",
                    _code_of(error),
                )
                raise
        except BaseException:
            _close(connection)  # the socket must not outlive a failed handshake
            raise
        return connection

    def _envelope(
        self, connection: smtplib.SMTP, sender: str, recipients: list[str]
    ) -> Rejected | None:
        """MAIL and RCPT. A refusal here is a rejection: DATA was not sent."""
        code, _ = connection.mail(sender)
        if code != ACCEPTED:
            return Rejected(code=code, permanent=False)
        for recipient in recipients:
            code, reply = connection.rcpt(recipient)
            if code not in RECIPIENT_OK:
                return Rejected(code=code, permanent=_address_fault(code, reply))
        return None

    def send(self, email: EmailMessage) -> SendResult:
        sender = parseaddr(str(email["From"] or ""))[1]
        recipients = [a for _, a in getaddresses([str(email["To"] or "")]) if a]
        if not sender or not recipients:
            return Rejected(code=NOT_CONNECTED, permanent=False)
        try:
            payload = email.as_bytes(policy=SMTP_POLICY)
        except Exception as error:  # nothing was sent: building the bytes is before DATA
            log.warning("smtp message could not be built type=%s", type(error).__name__)
            return Rejected(code=NOT_CONNECTED, permanent=False)
        connection: smtplib.SMTP | None = None
        try:
            try:
                connection = self._open()
                refused = self._envelope(connection, sender, recipients)
            except smtplib.SMTPRecipientsRefused as error:
                code, reply = _refused_reply(error)
                return Rejected(code=code, permanent=_address_fault(code, reply))
            except Exception as error:  # anything before DATA (a bad password too) is a rejection
                code = _code_of(error) if isinstance(error, smtplib.SMTPException) else 0
                log.warning(
                    "smtp send failed before DATA type=%s code=%s", type(error).__name__, code
                )
                return Rejected(code=code, permanent=False)
            if refused is not None:
                return refused
            return self._transmit(connection, email, payload)
        finally:
            _quit(connection)

    def _transmit(
        self, connection: smtplib.SMTP, email: EmailMessage, payload: bytes
    ) -> SendResult:
        """From the DATA command on, only a final 250 counts; everything else is uncertain."""
        try:
            code, _ = connection.data(payload)
        except (smtplib.SMTPException, OSError) as error:
            log.warning("smtp connection failed after DATA type=%s", type(error).__name__)
            return Uncertain(type(error).__name__)
        if code == ACCEPTED:
            self._keep_copy(payload)
            return Accepted(provider_id=str(email["Message-ID"] or "").strip() or None)
        log.warning("smtp final reply after DATA was not 250 code=%s", code)
        return Uncertain("reply")

    def _keep_copy(self, payload: bytes) -> None:
        """Once, after the final 250: the message is accepted whatever happens to its copy."""
        if not self._save_sent or self._imap is None:
            return
        try:
            self._imap.append_to_sent(payload)
        except Exception as error:
            log.warning("sent copy not saved type=%s", type(error).__name__)

    def find_sent(self, probe: SentProbe) -> bool | None:
        if self._imap is None:
            return None
        return self._imap.has_message_id(probe.message_id_smtp)


def _close(connection: smtplib.SMTP) -> None:
    try:
        connection.close()
    except (smtplib.SMTPException, OSError):
        pass


def _quit(connection: smtplib.SMTP | None) -> None:
    if connection is None:
        return
    try:
        connection.quit()
    except (smtplib.SMTPException, OSError):
        pass


def smtp_sender(settings: Settings, mailbox: str | None) -> SmtpSender:
    """The sender of one mailbox: `mailbox`, or NOD_MAIL_USER when none is named."""
    path, host = settings.mail_credentials_file, settings.mail_smtp_host
    if path is None or not host:  # the validator forbids it; a copied Settings may be
        raise LiveSenderUnavailable("the smtp mail provider has no host or credentials file")
    try:
        login = login_for(path, mailbox or settings.mail_user)
    except ValueError:
        # The reason names the address and the file: neither goes into the error.
        raise LiveSenderUnavailable(NO_LOGIN) from None
    return SmtpSender(
        host=host,
        port=settings.mail_smtp_port,
        security=settings.mail_smtp_security,
        login=login,
        imap=imap_mailbox(settings, login),
        save_sent=settings.mail_save_sent,
    )

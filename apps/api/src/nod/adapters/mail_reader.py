"""Who brings the replies in: nobody (disabled), or the `.eml` files in a folder (dry run).

The dry-run reader is how a test, or the owner, drops a reply into the flow: one `.eml` file per
mail.
Reading is idempotent until the caller says what became of a mail: `fetch_new` leaves
the files where they are, `ack(token)` moves one to `done/` once the worker has committed it, and
`reject(token)` parks one in `rejected/` after a failure that is not a crash. A crash between the
commit and the `ack` reads the mail again, and storing it twice is a no-op. The token is opaque to
the worker.

The sent folder is read the same way a real one would be, from a cursor: `fetch_sent_since`
returns what is newer than the cursor and the cursor to keep. In dry run the cursor is the name of
the last file seen in the sent folder.
"""

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from nod import clock
from nod.adapters import dsn
from nod.config import Settings

if TYPE_CHECKING:
    import httpx

log = logging.getLogger("nod.inbox")


class MailReaderUnavailable(ValueError):
    """A provider reader that cannot be built for one mailbox (no login for it): the message says
    which; the others are not affected."""


DONE_DIR = "done"
REJECTED_DIR = "rejected"


@dataclass(frozen=True)
class IncomingMail:
    message_id_smtp: str
    in_reply_to: str | None
    from_address: str
    subject: str
    text: str
    received: datetime
    # Set when the mail is a delivery status notification (see dsn.py): the status code, the
    # message it is about, and the address it bounced from. The address is only for pairing.
    is_dsn: bool = False
    dsn_status: str | None = None
    original_message_id: str | None = None
    dsn_recipient: str | None = None
    # What the reader needs to ack or reject this mail later; opaque to everyone else. Required
    # (keyword only) so a reader that forgets it fails loudly.
    ack_token: str = field(kw_only=True)


@dataclass(frozen=True)
class SentMail:
    """A mail that left the mailbox by another way than nod: the owner answering from his
    client."""

    message_id_smtp: str
    in_reply_to: str | None
    to_address: str
    sent_at: datetime
    # Where the reader stands once this mail is handled: opaque, kept as the sent cursor.
    cursor: str


class CursorStore(Protocol):
    """Where a reader keeps its place in the inbox between runs: an opaque string, or None.

    The worker wires it to the reading mailbox; the adapter never touches the database.
    """

    def get(self) -> str | None: ...

    def set(self, value: str) -> None: ...

    def written_at(self) -> datetime | None:
        """When the cursor was last written, or None when that is not known."""
        ...


class MailReader(Protocol):
    def fetch_new(self) -> list[IncomingMail]:
        """Every mail not yet acked or rejected; calling it again returns the same mails."""
        ...

    def ack(self, token: str) -> None:
        """The mail is committed: it is not returned again."""
        ...

    def reject(self, token: str) -> None:
        """The mail failed for good: park it so it does not block the queue."""
        ...

    def fetch_sent_since(self, cursor: str | None) -> tuple[list[SentMail], str | None]:
        """What the sent folder holds after the cursor, and the cursor once all of it is handled.

        Each mail carries its own `cursor`, so the caller can stop at the last one handled.
        """
        ...


class DisabledMailReader:
    def fetch_new(self) -> list[IncomingMail]:
        return []

    def ack(self, token: str) -> None:
        return None

    def reject(self, token: str) -> None:
        return None

    def fetch_sent_since(self, cursor: str | None) -> tuple[list[SentMail], str | None]:
        return [], cursor


def _plain_text(parsed: EmailMessage) -> str:
    """The plain-text part. A charset Python does not know is read as UTF-8 with replacement
    marks, never dropped: the mail may be an opt-out, and its ASCII words still read."""
    body = parsed.get_body(preferencelist=("plain",))
    if body is None:
        return ""
    try:
        return str(body.get_content())
    except LookupError:
        payload = body.get_payload(decode=True)
        log.warning("mail text in an unknown charset read as utf-8")
        return payload.decode("utf-8", "replace") if isinstance(payload, bytes) else ""


_HEADER_END = re.compile(rb"\r?\n\r?\n")


def _readable_headers(raw: bytes) -> bytes:
    """The mail with raw 8-bit header bytes made UTF-8: a header that is not valid UTF-8 is taken
    for Latin-1 (what such mail almost always is), instead of being read as replacement marks."""
    end = _HEADER_END.search(raw)
    head, rest = (raw, b"") if end is None else (raw[: end.start()], raw[end.start() :])
    if head.isascii():
        return raw
    try:
        head.decode("utf-8")
    except UnicodeDecodeError:
        return head.decode("latin-1").encode("utf-8") + rest
    return raw


def parse_mail(raw: bytes, received: datetime, ack_token: str) -> IncomingMail:
    parsed = cast(
        EmailMessage, BytesParser(policy=policy.default).parsebytes(_readable_headers(raw))
    )
    message_id = str(parsed["Message-ID"] or "").strip()
    if not message_id:  # a mail with no id still gets a stable one, so it is stored once
        message_id = f"<{hashlib.sha256(raw).hexdigest()[:32]}@dry-run.invalid>"
    in_reply_to = str(parsed["In-Reply-To"] or "").strip() or None
    report = dsn.parse(raw)
    return IncomingMail(
        message_id_smtp=message_id,
        in_reply_to=in_reply_to,
        from_address=parseaddr(str(parsed["From"] or ""))[1],
        subject=str(parsed["Subject"] or ""),
        text=_plain_text(parsed),
        received=received,
        is_dsn=report is not None,
        dsn_status=None if report is None else report.status or None,
        original_message_id=None if report is None else report.original_message_id,
        dsn_recipient=None if report is None else report.recipient,
        ack_token=ack_token,
    )


def parse_sent(raw: bytes, fallback_time: datetime, cursor: str) -> SentMail:
    parsed = cast(
        EmailMessage, BytesParser(policy=policy.default).parsebytes(_readable_headers(raw))
    )
    message_id = str(parsed["Message-ID"] or "").strip()
    if not message_id:
        message_id = f"<{hashlib.sha256(raw).hexdigest()[:32]}@dry-run.invalid>"
    try:
        sent_at = parsedate_to_datetime(str(parsed["Date"]))
    except (TypeError, ValueError):
        sent_at = fallback_time
    if sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=UTC)
    return SentMail(
        message_id_smtp=message_id,
        in_reply_to=str(parsed["In-Reply-To"] or "").strip() or None,
        to_address=parseaddr(str(parsed["To"] or ""))[1],
        sent_at=sent_at,
        cursor=cursor,
    )


class DryRunMailReader:
    def __init__(self, inbox: Path, sent: Path | None = None) -> None:
        self.inbox = inbox
        self.sent = sent

    def _move(self, path: Path, folder: str) -> None:
        target = self.inbox / folder
        target.mkdir(exist_ok=True)
        path.replace(target / path.name)

    def _park(self, name: str, folder: str, what: str) -> None:
        path = self.inbox / Path(name).name  # a token is a file name, never a path
        try:
            if path.is_file():
                self._move(path, folder)
        except OSError as exc:
            log.error("dry-run mail not %s file=%s error=%s", what, path.name, type(exc).__name__)

    def fetch_new(self) -> list[IncomingMail]:
        if not self.inbox.is_dir():
            return []
        mails: list[IncomingMail] = []
        for path in sorted(self.inbox.glob("*.eml")):
            try:
                mails.append(parse_mail(path.read_bytes(), clock.now(), path.name))
            except Exception as exc:
                # The type and the file name only: the content belongs to the lead.
                log.warning("dry-run mail not read file=%s error=%s", path.name, type(exc).__name__)
                self._park(path.name, REJECTED_DIR, "parked")  # unreadable: no one can handle it
        log.info("dry-run inbox read count=%d", len(mails))
        return mails

    def ack(self, token: str) -> None:
        self._park(token, DONE_DIR, "acked")

    def reject(self, token: str) -> None:
        self._park(token, REJECTED_DIR, "parked")

    def fetch_sent_since(self, cursor: str | None) -> tuple[list[SentMail], str | None]:
        if self.sent is None or not self.sent.is_dir():
            return [], cursor
        mails: list[SentMail] = []
        last = cursor
        for path in sorted(self.sent.glob("*.eml")):
            if cursor is not None and path.name <= cursor:
                continue
            last = path.name  # an unreadable file is passed over, never re-read for ever
            try:
                mails.append(parse_sent(path.read_bytes(), clock.now(), path.name))
            except Exception as exc:
                log.warning("dry-run sent not read file=%s error=%s", path.name, type(exc).__name__)
        log.info("dry-run sent read count=%d", len(mails))
        return mails, last


def build_mail_reader(
    settings: Settings,
    cursor_store: CursorStore | None = None,
    http: "httpx.Client | None" = None,
    mailbox: str | None = None,
) -> MailReader:
    """`mailbox` is the address a provider reader reads; without it, the configured NOD_MAIL_USER.

    The dry-run reader has one folder for all the mailboxes and ignores it.
    """
    if settings.mail_reader == "dry_run":
        return DryRunMailReader(settings.dryrun_inbox, settings.dryrun_sent)
    if settings.mail_reader == "provider":
        if settings.mail_provider == "smtp":
            if cursor_store is None:
                raise ValueError("a provider mail reader needs a cursor store")
            from nod.adapters.mail_imap import imap_reader

            return imap_reader(settings, cursor_store, mailbox)
        if settings.mail_provider in ("microsoft", "google"):
            if cursor_store is None:
                raise ValueError("a provider mail reader needs a cursor store")
            # Imported here: the provider modules build on the types above.
            from nod.adapters.http import shared_http_client
            from nod.adapters.mail_google import google_reader
            from nod.adapters.mail_microsoft import microsoft_reader

            reader = google_reader if settings.mail_provider == "google" else microsoft_reader
            return reader(settings, http or shared_http_client(), cursor_store, mailbox)
        raise ValueError(f"no mail reader for provider {settings.mail_provider!r}")
    return DisabledMailReader()

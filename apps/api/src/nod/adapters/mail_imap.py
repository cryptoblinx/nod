"""Replies and sent mail over IMAP (standard library only): the reader of the `smtp` provider.

Reading never changes the mailbox: folders are opened read-only and mail is fetched with
`BODY.PEEK[]`, so nothing is marked as seen. Where the reader stands is a UID cursor,
`"<UIDVALIDITY>:<last UID>"`, one for the inbox (the read cursor) and one for the sent folder.

A UIDVALIDITY that is not the one in the cursor means the UIDs no longer name the same mail (the
mailbox was rebuilt or migrated). The reader then does not replay the mailbox as new replies: it
restarts at the highest UID the folder holds and logs it. A first run does the same, so it reads
nothing old.

Each run opens a connection, does its work and logs out; at most `BATCH_SIZE` mails are read per
run. One mail nobody can parse is skipped and the read goes on; a connection or login failure
stops the read and changes nothing. Logs carry the exception type, UIDs and the UIDVALIDITY, never
a password, an address, a subject or a body.
"""

import imaplib
import logging
import re
import ssl
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from nod import clock
from nod.adapters.mail_common import FIRST_SYNC_LOOKBACK, UNREADABLE_READS, BatchAck, item_hash
from nod.adapters.mail_credentials import NO_LOGIN, MailLogin, login_for
from nod.adapters.mail_reader import (
    CursorStore,
    IncomingMail,
    MailReaderUnavailable,
    SentMail,
    parse_mail,
    parse_sent,
)
from nod.config import Settings

log = logging.getLogger("nod.imap")

TIMEOUT_SECONDS = 30.0
BATCH_SIZE = 50
INBOX = "INBOX"
DEFAULT_SENT_FOLDER = "Sent"
OK = "OK"
SENT_HEADERS = "(MESSAGE-ID IN-REPLY-TO TO DATE)"

# Only an id made of these (inside angle brackets) is ever put in a SEARCH command.
SEARCHABLE_ID = re.compile(r"<[A-Za-z0-9!#$%&'*+/=?^_`{|}~.@-]+>")
CURSOR = re.compile(r"(\d+):(\d+)")
LIST_LINE = re.compile(rb'\((?P<flags>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>.+)')
INTERNAL_DATE = re.compile(
    rb'INTERNALDATE "\s*(\d{1,2}-[A-Za-z]{3}-\d{4} \d\d:\d\d:\d\d [+-]\d{4})"'
)
ATOM_SAFE = re.compile(r"[A-Za-z0-9!#$&'*+,./:;<=>?@^_`|~\[\]-]+")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

ImapFactory = Callable[[str, int], Any]  # (host, port) -> an imaplib.IMAP4_SSL-like connection


class FetchRefused(Exception):
    """The server answered a tagged NO to the FETCH of one UID (a corrupt message, say)."""


@dataclass(frozen=True)
class Cursor:
    validity: int
    uid: int

    def __str__(self) -> str:
        return f"{self.validity}:{self.uid}"


def parse_cursor(value: str | None) -> Cursor | None:
    found = None if value is None else CURSOR.fullmatch(value)
    return None if found is None else Cursor(int(found[1]), int(found[2]))


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _mailbox_arg(name: str) -> str:
    """A folder name as a command argument: quoted unless it is a plain atom."""
    return name if ATOM_SAFE.fullmatch(name) else _quote(name)


def _tls_connection(host: str, port: int) -> imaplib.IMAP4_SSL:
    return imaplib.IMAP4_SSL(
        host, port, ssl_context=ssl.create_default_context(), timeout=TIMEOUT_SECONDS
    )


def _data(response: tuple[str, list[Any]], what: str) -> list[Any]:
    typ, data = response
    if typ != OK:
        raise imaplib.IMAP4.error(f"{what} was refused")
    return data


def _uids(response: tuple[str, list[Any]]) -> list[int]:
    data = _data(response, "search")
    first = data[0] if data else None
    return sorted({int(token) for token in (first or b"").split()})


def _internal_date(head: bytes) -> datetime | None:
    found = INTERNAL_DATE.search(head)
    if found is None:
        return None
    try:
        return datetime.strptime(found[1].decode("ascii"), "%d-%b-%Y %H:%M:%S %z").astimezone(UTC)
    except ValueError:
        return None


def _since(moment: datetime) -> str:
    """An IMAP date (`26-Oct-2026`), whatever the locale."""
    return f"{moment.day}-{MONTHS[moment.month - 1]}-{moment.year}"


def _shutdown(connection: Any) -> None:
    try:
        connection.shutdown()
    except (imaplib.IMAP4.error, OSError):
        pass


class ImapMailbox:
    """One mailbox over IMAP: a logged-in session, the sent folder, and the two things the sender
    needs (look for a Message-ID, append a copy). The reader builds on it."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        login: MailLogin,
        sent_folder: str | None,
        imap_factory: ImapFactory | None = None,
    ) -> None:
        self.host, self.port, self.login = host, port, login
        self._configured_sent = (sent_folder or "").strip() or None
        self._factory = imap_factory or _tls_connection
        self._sent: str | None = None  # the folder found by its flag, kept for the next runs

    @contextmanager
    def session(self) -> Iterator[Any]:
        """A logged-in connection, logged out at the end whatever happened."""
        connection = self._factory(self.host, self.port)
        try:
            # The user name is quoted: imaplib sends it as it is, and an atom is not guaranteed.
            _data(
                connection.login(
                    _quote(self.login.username), self.login.password.get_secret_value()
                ),
                "login",
            )
            yield connection
        finally:
            try:
                connection.logout()
            except (imaplib.IMAP4.error, OSError):
                _shutdown(connection)  # a failed LOGOUT leaves the socket open

    def select(self, connection: Any, folder: str) -> int:
        """Opens a folder read-only and returns its UIDVALIDITY."""
        _data(connection.select(_mailbox_arg(folder), readonly=True), "select")
        _, value = connection.response(
            "UIDVALIDITY"
        )  # (the code asked for, its data), not a status
        if not value or value[0] is None:
            raise imaplib.IMAP4.error("the server gave no UIDVALIDITY")
        return int(value[0])

    def sent_folder(self, connection: Any) -> str:
        """The configured folder, else the one flagged \\Sent, else `Sent`."""
        if self._configured_sent:
            return self._configured_sent
        if self._sent is None:
            self._sent = self._flagged_sent(connection) or DEFAULT_SENT_FOLDER
        return self._sent

    def _flagged_sent(self, connection: Any) -> str | None:
        for directory in ('(SPECIAL-USE) ""', '""'):  # a server without the extension says BAD
            try:
                typ, lines = connection.list(directory, '"*"')
            except imaplib.IMAP4.error:
                continue
            if typ != OK:
                continue
            for line in lines:
                name = _sent_name(line)
                if name is not None:
                    return name
        return None

    def has_message_id(self, message_id: str) -> bool | None:
        """Whether the sent folder holds a mail with this Message-ID; None when it cannot tell."""
        bare = message_id.strip()
        wanted = bare if bare.startswith("<") else f"<{bare}>"
        if not SEARCHABLE_ID.fullmatch(wanted):
            return None  # an id that cannot be put in a command safely cannot be looked for
        try:
            with self.session() as connection:
                self.select(connection, self.sent_folder(connection))
                found = _uids(connection.uid("SEARCH", "HEADER", "Message-ID", f'"{wanted}"'))
        except (imaplib.IMAP4.error, OSError, ValueError) as error:
            log.warning("imap sent lookup failed type=%s", type(error).__name__)
            return None
        return bool(found)

    def append_to_sent(self, message: bytes) -> None:
        """Adds a copy of an accepted message to the sent folder, marked as seen."""
        with self.session() as connection:
            folder = self.sent_folder(connection)
            stamp = imaplib.Time2Internaldate(clock.now().timestamp())
            _data(
                connection.append(_mailbox_arg(folder), "\\Seen", stamp, message),
                "append",
            )


def _sent_name(line: Any) -> str | None:
    """The folder name of a LIST line flagged \\Sent (a literal arrives as a tuple)."""
    literal = None
    if isinstance(line, tuple):
        line, literal = line[0], line[1]
    if not isinstance(line, bytes):
        return None
    found = LIST_LINE.fullmatch(line.strip())
    if found is None:
        return None
    flags = found["flags"].lower().split()
    if b"\\sent" not in flags or b"\\noselect" in flags:
        return None
    name = literal if literal is not None else found["name"].strip()
    if literal is None and name.startswith(b'"') and name.endswith(b'"'):
        name = re.sub(rb"\\(.)", rb"\1", name[1:-1])
    return name.decode("ascii", "replace") or None


class ImapMailReader(BatchAck):
    """The reader of one mailbox: its inbox by UID, its sent folder by UID.

    The inbox cursor is also the ack, as in the Gmail reader (`BatchAck`): `fetch_new` holds the
    new cursor and the UIDs of the batch, `ack` / `reject` tick one off, and the cursor is stored
    when the last one is ticked. A mail the worker leaves unconfirmed keeps the old cursor, so the
    batch is read again. A UID of the batch that could not be read is moved beyond.
    """

    def __init__(
        self,
        *,
        host: str,
        port: int,
        login: MailLogin,
        sent_folder: str | None,
        cursor_store: CursorStore,
        imap_factory: ImapFactory | None = None,
    ) -> None:
        super().__init__(cursor_store)
        self._box = ImapMailbox(
            host=host, port=port, login=login, sent_folder=sent_folder, imap_factory=imap_factory
        )
        self.skipped_last_fetch = 0  # mails the last `fetch_new` passed over as unreadable
        # How many reads in a row the server refused to FETCH each UID (key: folder and UID).
        self._refusals: dict[str, int] = {}

    def _fetch_one(
        self, connection: Any, folder: str, uid: int, spec: str
    ) -> tuple[bytes, datetime | None] | None:
        """One mail, as the Gmail reader treats an item that fails: a refusal stops the read (it
        may be a hiccup, and nothing moves) until the same UID has been refused `UNREADABLE_READS`
        reads in a row; then it is passed over, logged at error level, so the folder never stalls.
        Anything else (a lost connection, a failed command) is not about the UID and raises."""
        key = f"{folder}:{uid}"
        try:
            fetched = _fetch(connection, uid, spec)
        except FetchRefused:
            count = self._refusals.get(key, 0) + 1
            if count < UNREADABLE_READS:
                self._refusals[key] = count
                log.warning("imap fetch refused uid=%s count=%d", item_hash(str(uid)), count)
                raise imaplib.IMAP4.error("the server refused to fetch a mail") from None
            self._refusals.pop(key, None)
            log.error(
                "imap %s mail passed over after %d refused reads uid=%s",
                folder,
                count,
                item_hash(str(uid)),
            )
            return None
        self._refusals.pop(key, None)
        return fetched

    # -- the inbox ---------------------------------------------------------------------------

    def fetch_new(self) -> list[IncomingMail]:
        stored = self._store.get()
        self._read_from = stored
        with self._box.session() as connection:
            validity = self._box.select(connection, INBOX)
            cursor = _usable_cursor(stored, validity, "inbox")
            if cursor is None:
                self._hold(str(Cursor(validity, _newest(connection))), set())
                return []
            uids = _after(connection, cursor.uid)[:BATCH_SIZE]
            mails, skipped = self._read(connection, uids)
        self.skipped_last_fetch = skipped
        newest = Cursor(validity, uids[-1] if uids else cursor.uid)
        self._hold(str(newest), {mail.ack_token for mail in mails})
        log.info("imap inbox read count=%d skipped=%d", len(mails), skipped)
        return mails

    def _read(self, connection: Any, uids: list[int]) -> tuple[list[IncomingMail], int]:
        mails: list[IncomingMail] = []
        skipped = 0
        for uid in uids:
            if str(uid) in self._done:  # confirmed already: the cursor has not caught up yet
                continue
            try:
                fetched = self._fetch_one(connection, INBOX, uid, "(BODY.PEEK[] INTERNALDATE)")
                if fetched is not None:
                    raw, received = fetched
                    mails.append(parse_mail(raw, received or clock.now(), ack_token=str(uid)))
            except (imaplib.IMAP4.error, OSError):
                raise  # the connection or the server: nothing is wrong with the mail
            except Exception as error:
                skipped += 1
                log.warning(
                    "imap inbox mail skipped uid=%s type=%s",
                    item_hash(str(uid)),
                    type(error).__name__,
                )
        return mails, skipped

    # -- the sent folder ---------------------------------------------------------------------

    def fetch_sent_since(self, cursor: str | None) -> tuple[list[SentMail], str | None]:
        with self._box.session() as connection:
            folder = self._box.sent_folder(connection)
            validity = self._box.select(connection, folder)
            known = _usable_cursor(cursor, validity, "sent")
            if known is None and cursor is None:
                uids = _since_uids(connection)  # the first run looks back a couple of days
                start = Cursor(validity, _newest(connection))
            elif known is None:
                return [], str(Cursor(validity, _newest(connection)))
            else:
                uids = _after(connection, known.uid)
                start = known
            uids = uids[:BATCH_SIZE]
            mails = self._sent_mails(connection, validity, uids)
        if not uids:
            return [], str(start) if cursor is None else cursor
        log.info("imap sent read count=%d", len(mails))
        return mails, str(Cursor(validity, uids[-1]))

    def _sent_mails(self, connection: Any, validity: int, uids: list[int]) -> list[SentMail]:
        mails: list[SentMail] = []
        for uid in uids:
            try:
                fetched = self._fetch_one(
                    connection, "sent", uid, f"(BODY.PEEK[HEADER.FIELDS {SENT_HEADERS}])"
                )
                if fetched is not None:
                    raw, received = fetched
                    mails.append(
                        parse_sent(raw, received or clock.now(), str(Cursor(validity, uid)))
                    )
            except (imaplib.IMAP4.error, OSError):
                raise
            except Exception as error:  # passed over: the cursor still moves beyond it
                log.warning(
                    "imap sent mail skipped uid=%s type=%s",
                    item_hash(str(uid)),
                    type(error).__name__,
                )
        return mails


def _usable_cursor(stored: str | None, validity: int, folder: str) -> Cursor | None:
    """The stored cursor when it still belongs to this folder; None when the reader must restart
    at the newest UID (first run, a cursor nobody can read, or a UIDVALIDITY that changed)."""
    cursor = parse_cursor(stored)
    if cursor is not None and cursor.validity == validity:
        return cursor
    if stored is None:
        log.info("imap %s first read starts at the newest uid", folder)
    else:
        log.warning(
            "imap %s uidvalidity changed or the cursor is unreadable, restarting at the newest uid"
            " uidvalidity=%d",
            folder,
            validity,
        )
    return None


def _newest(connection: Any) -> int:
    """The highest UID of the open folder, 0 when it is empty."""
    found = _uids(connection.uid("SEARCH", "UID", "*"))
    return found[-1] if found else 0


def _after(connection: Any, last: int) -> list[int]:
    """The UIDs above `last`, oldest first (`n:*` returns the last mail even below `n`)."""
    return [uid for uid in _uids(connection.uid("SEARCH", "UID", f"{last + 1}:*")) if uid > last]


def _since_uids(connection: Any) -> list[int]:
    day = clock.now() - FIRST_SYNC_LOOKBACK
    return _uids(connection.uid("SEARCH", "SINCE", _since(day)))


def _fetch(connection: Any, uid: int, spec: str) -> tuple[bytes, datetime | None] | None:
    """One mail's bytes and its INTERNALDATE; None when it is gone (expunged since the search)."""
    typ, data = connection.uid("FETCH", str(uid), spec)
    if typ == "NO":
        raise FetchRefused
    for item in _data((typ, data), "fetch"):
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
            return item[1], _internal_date(item[0])
    return None


def imap_mailbox(settings: Settings, login: MailLogin) -> ImapMailbox | None:
    """The IMAP side of a mailbox, or None when NOD_MAIL_IMAP_HOST is not set."""
    host = (settings.mail_imap_host or "").strip()
    if not host:
        return None
    return ImapMailbox(
        host=host,
        port=settings.mail_imap_port,
        login=login,
        sent_folder=settings.mail_imap_sent_folder,
    )


def imap_reader(
    settings: Settings, cursor_store: CursorStore, mailbox: str | None
) -> ImapMailReader:
    """The reader of one mailbox: `mailbox`, or NOD_MAIL_USER when none is named."""
    path, host = settings.mail_credentials_file, (settings.mail_imap_host or "").strip()
    if path is None or not host:  # the validator forbids it; a copied Settings may be
        raise MailReaderUnavailable("the smtp mail reader has no IMAP host or credentials file")
    try:
        login = login_for(path, mailbox or settings.mail_user)
    except ValueError:
        # The reason names the address and the file: neither goes into the error.
        raise MailReaderUnavailable(NO_LOGIN) from None
    return ImapMailReader(
        host=host,
        port=settings.mail_imap_port,
        login=login,
        sent_folder=settings.mail_imap_sent_folder,
        cursor_store=cursor_store,
    )

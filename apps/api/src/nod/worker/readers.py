"""The mail readers of the worker: one per mailbox of the provider, or one dry-run folder.

A provider (Graph, Gmail) is read mailbox by mailbox: every mailbox whose send mode is not
`disabled` has its own reader, its own inbox cursor and its own place in the Sent folder. The set
follows the database, so a mailbox created, switched off or renamed in the panel is picked up on
the next run with no restart. The dry-run reader has a single folder for every mailbox, and keeps
its place on the reading mailbox as it always did.

What each reader remembers between runs (how often a mail failed, what was already handled) is
kept here per mailbox, in memory: a restart resets it (three more tries, a batch read again).
"""

import logging
from dataclasses import dataclass, field

from sqlalchemy import select

from nod.adapters.mail_reader import MailReader, MailReaderUnavailable, build_mail_reader
from nod.config import Settings
from nod.db.models import Mailbox
from nod.worker.cursors import MailboxCursorStore
from nod.worker.scheduler import SessionFactory

PROVIDER = "provider"

log = logging.getLogger("nod.inbox")


@dataclass
class MailboxReader:
    """A reader and its memory. `mailbox_id` is None for the dry-run folder."""

    mailbox_id: int | None
    reader: MailReader
    sent_failures: dict[str, int] = field(default_factory=dict)
    sent_handled: set[str] = field(default_factory=set)
    inbox_deferrals: dict[str, int] = field(default_factory=dict)


class MailboxReaders:
    def __init__(self, settings: Settings, session_factory: SessionFactory) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._by_mailbox: dict[tuple[int, str], MailboxReader] = {}
        self._folder: MailboxReader | None = None

    def current(self) -> list[MailboxReader]:
        """The readers to run now, in mailbox order."""
        if self._settings.mail_reader != PROVIDER:
            if self._folder is None:
                store = MailboxCursorStore(self._session_factory)
                self._folder = MailboxReader(None, build_mail_reader(self._settings, store))
            return [self._folder]
        with self._session_factory() as db:
            rows = db.execute(
                select(Mailbox.id, Mailbox.address)
                .where(Mailbox.send_mode != "disabled")
                .order_by(Mailbox.id)
            ).all()
        kept: dict[tuple[int, str], MailboxReader] = {}
        for mailbox_id, address in rows:
            key = (mailbox_id, address)
            try:
                kept[key] = self._by_mailbox.get(key) or self._build(mailbox_id, address)
            except MailReaderUnavailable as error:
                # One mailbox with no login (a dry-run one, say) must not stop the others.
                # The id and the error type only: the text names the address and the file path.
                log.warning("mailbox %d has no reader (%s)", mailbox_id, type(error).__name__)
        self._by_mailbox = kept  # a mailbox that is gone or disabled loses its reader
        return list(kept.values())

    def _build(self, mailbox_id: int, address: str) -> MailboxReader:
        store = MailboxCursorStore(self._session_factory, mailbox_id)
        return MailboxReader(mailbox_id, build_mail_reader(self._settings, store, mailbox=address))

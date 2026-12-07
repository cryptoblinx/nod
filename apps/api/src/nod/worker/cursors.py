"""Where a mail reader keeps its place between runs: a mailbox's `read_cursor`."""

from datetime import datetime

from sqlalchemy.orm import Session

from nod import clock
from nod.db.models import Mailbox
from nod.domain.mailboxes import reading_mailbox
from nod.worker.scheduler import SessionFactory


class MailboxCursorStore:
    """`CursorStore` over the inbox cursor of one mailbox; one short transaction each.

    With a `mailbox_id` it is that mailbox's cursor: a provider reader has one store per mailbox.
    Without one it is the reading mailbox's (the lowest-id one that is not disabled): the dry-run
    reader has a single folder and a single place in it. A mailbox that is gone reads as no
    cursor, and a write for it is dropped.
    """

    def __init__(self, session_factory: SessionFactory, mailbox_id: int | None = None) -> None:
        self._session_factory = session_factory
        self._mailbox_id = mailbox_id

    def _mailbox(self, db: Session) -> Mailbox | None:
        if self._mailbox_id is None:
            return reading_mailbox(db)
        return db.get(Mailbox, self._mailbox_id)

    def get(self) -> str | None:
        with self._session_factory() as db:
            mailbox = self._mailbox(db)
            return None if mailbox is None else mailbox.read_cursor

    def written_at(self) -> datetime | None:
        """When the cursor was last written; None when it never was (or the mailbox is gone)."""
        with self._session_factory() as db:
            mailbox = self._mailbox(db)
            return None if mailbox is None else mailbox.read_cursor_at

    def set(self, value: str) -> None:
        with self._session_factory() as db:
            mailbox = self._mailbox(db)
            if mailbox is not None:
                mailbox.read_cursor = value
                mailbox.read_cursor_at = clock.now()
            db.commit()

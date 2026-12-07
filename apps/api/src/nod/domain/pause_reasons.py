"""The reasons a mailbox is paused: they accumulate (`"bounces; send_errors"`) until the owner
resumes it."""

from datetime import datetime

from nod.db.models import Mailbox

SEPARATOR = "; "
PAUSED = "paused"


def mark_paused(mailbox: Mailbox, now: datetime) -> None:
    """Take the mailbox out of `ok`; the instant is that of the first pause, not of later ones."""
    mailbox.send_status = PAUSED
    if mailbox.paused_at is None:
        mailbox.paused_at = now


def add_pause_reason(mailbox: Mailbox, code: str) -> bool:
    """Append `code` to the mailbox's reasons; False when it was already one of them."""
    current = mailbox.pause_reason
    codes = current.split(SEPARATOR) if current else []
    if code in codes:
        return False
    mailbox.pause_reason = SEPARATOR.join([*codes, code])
    return True

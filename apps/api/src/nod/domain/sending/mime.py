"""The email as it goes on the wire: plain text, body then footer, with one-click unsubscribe.

An answer to a reply (`kind = reply`) carries its signature block where the footer would be,
no unsubscribe headers (the person started the conversation), and threads under their reply.
"""

from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime

from nod import clock
from nod.constants import REPLY
from nod.db.models import Contact, Mailbox, Message

FOLLOW_UP_FROM_STEP = 2


def _sender_address(mailbox: Mailbox) -> Address:
    return Address(display_name=mailbox.display_name.strip(), addr_spec=mailbox.address)


def _thread_headers(email: EmailMessage, message: Message) -> None:
    """In-Reply-To is the person's reply; References is the thread's first mail, then that reply."""
    if not message.in_reply_to:
        return
    email["In-Reply-To"] = message.in_reply_to
    references = [message.thread_id, message.in_reply_to] if message.thread_id else []
    email["References"] = " ".join(dict.fromkeys(references or [message.in_reply_to]))


def build_email(
    *,
    message: Message,
    contact: Contact,
    mailbox: Mailbox,
    footer_text: str,
    unsubscribe_url: str | None,
    kind: str = "cold",
) -> EmailMessage:
    """`footer_text` is the cold footer, or the signature block for a `reply`."""
    email = EmailMessage()
    email["From"] = _sender_address(mailbox)
    email["To"] = Address(addr_spec=contact.email)
    email["Subject"] = message.subject
    email["Date"] = format_datetime(clock.now())
    email["Message-ID"] = message.message_id_smtp
    if kind == REPLY:
        _thread_headers(email, message)
    else:
        if message.step_number >= FOLLOW_UP_FROM_STEP and message.in_reply_to:
            email["In-Reply-To"] = message.in_reply_to
            email["References"] = message.in_reply_to
        email["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        email["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    email.set_content(f"{message.body}\n\n{footer_text}")
    return email

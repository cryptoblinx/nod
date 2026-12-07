"""Invented `.eml` files in fixtures/mails/: bounces and replies with quoted text.

A file holds `%ORIGINAL_ID%` and `%RECIPIENT%` where a test wants the id of the message it sent
and the address it went to; nothing in them is a real address.
"""

from datetime import UTC, datetime
from pathlib import Path

from nod.adapters.mail_reader import IncomingMail, parse_mail

MAILS = Path(__file__).parent / "mails"
RECEIVED = datetime(2026, 11, 3, 18, 0, tzinfo=UTC)
DEFAULT_ID = "<sent-1@brandco.example.com>"
DEFAULT_RECIPIENT = "owner1@brandco1.example.com"


def load_eml(
    name: str, *, original_id: str = DEFAULT_ID, recipient: str = DEFAULT_RECIPIENT
) -> bytes:
    text = (MAILS / f"{name}.eml").read_text(encoding="utf-8")
    text = text.replace("%ORIGINAL_ID%", original_id).replace("%RECIPIENT%", recipient)
    return text.replace("\n", "\r\n").encode("utf-8")


def mail_from(
    name: str, *, original_id: str = DEFAULT_ID, recipient: str = DEFAULT_RECIPIENT
) -> IncomingMail:
    raw = load_eml(name, original_id=original_id, recipient=recipient)
    return parse_mail(raw, RECEIVED, ack_token="")

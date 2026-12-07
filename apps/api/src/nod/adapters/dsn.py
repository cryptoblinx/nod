"""Delivery status notifications: the mail that says an earlier mail did not arrive.

`parse` reads a raw mail and returns a DsnReport when it is a bounce, else None. Three shapes are
recognised: RFC 3464 (`multipart/report; report-type=delivery-status`), Microsoft's NDRs (from
postmaster@, marked `X-MS-Exchange-Message-Is-Ndr` or titled "Undeliverable:", or from Exchange's
own NDR sender `MicrosoftExchange<hex>@`, which must carry the mark) and Gmail's
(`mailer-daemon@googlemail.com`), the last two with the original attached and the status only in
the text. A status starting with 5 is permanent, 4 is temporary. What a status means for the
contact (a bad address, or a refusal of the sender) is decided in domain.inbox, and so is whether
the sender of a report is believed: this module only reads.

The report carries an address, so nothing here logs one; callers log ids and codes only.
"""

import re
from dataclasses import dataclass
from email import policy
from email.message import EmailMessage, Message
from email.parser import BytesParser, Parser
from email.utils import parseaddr

__all__ = ["DSN_SENDERS", "EXCHANGE_NDR_PREFIX", "DsnReport", "parse"]

DSN_SENDERS = frozenset({"postmaster", "mailer-daemon"})
# Exchange Online signs its own bounce notices as MicrosoftExchange<hex>@<a domain of the tenant>.
EXCHANGE_NDR_PREFIX = "microsoftexchange"
GMAIL_DOMAINS = frozenset({"googlemail.com", "gmail.com"})
NDR_HEADER = "X-MS-Exchange-Message-Is-Ndr"
NDR_SUBJECT = "undeliverable:"
ACTION_STATUS = {"failed": "5.0.0", "delayed": "4.0.0"}
MAX_ID_CHARS = 998

_STATUS = re.compile(r"^\s*([245]\.\d{1,3}\.\d{1,3})\s*$")
_ENHANCED = re.compile(r"(?<![\d.])([245]\.\d{1,3}\.\d{1,3})(?![\d.])")
_SMTP_AND_ENHANCED = re.compile(r"(?<!\d)[245]\d\d[ -]+([245]\.\d{1,3}\.\d{1,3})(?![\d.])")


@dataclass(frozen=True)
class DsnReport:
    status: str  # "5.1.1"; empty when the notification does not say
    original_message_id: str | None
    recipient: str | None  # only to pair the bounce with a contact; never logged

    @property
    def hard(self) -> bool:
        return self.status.startswith("5")


def _text(value: object) -> str:
    return str(value).strip() if value is not None else ""


def _message_id(value: object) -> str | None:
    tokens = _text(value).split()
    if not tokens or len(tokens[0]) > MAX_ID_CHARS:
        return None
    return tokens[0]


def _address(value: object) -> str | None:
    """The address in a header value such as `rfc822; ana@x.example.com` or `Ana <ana@x>`."""
    address = parseaddr(_text(value).split(";")[-1])[1]
    return address or None


def _blocks(report: Message) -> list[Message]:
    payload = report.get_payload()
    return (
        [block for block in payload if isinstance(block, Message)]
        if isinstance(payload, list)
        else []
    )


def _delivery_status(msg: EmailMessage) -> Message | None:
    for part in msg.walk():
        if part.get_content_type() == "message/delivery-status":
            return part
    return None


def _status_of(block: Message) -> str:
    match = _STATUS.match(_text(block.get("Status")))
    if match:
        return match.group(1)
    found = _ENHANCED.search(_text(block.get("Diagnostic-Code")))
    if found:
        return found.group(1)
    return ACTION_STATUS.get(_text(block.get("Action")).lower(), "")


def _original_headers(msg: EmailMessage) -> Message | None:
    """The headers of the mail that bounced, when the notification attaches it."""
    for part in msg.walk():
        kind = part.get_content_type()
        if kind == "message/rfc822":
            payload = part.get_payload()
            if isinstance(payload, list) and payload and isinstance(payload[0], Message):
                return payload[0]
        elif kind == "text/rfc822-headers":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                return Parser(policy=policy.default).parsestr(payload.decode("utf-8", "replace"))
    return None


def _rfc3464(msg: EmailMessage) -> DsnReport | None:
    if msg.get_content_type() != "multipart/report":
        return None
    if _text(msg.get_param("report-type")).lower() != "delivery-status":
        return None
    status_part = _delivery_status(msg)
    if status_part is None:
        return None
    blocks = _blocks(status_part)
    recipients = blocks[1:]
    status = next((s for s in map(_status_of, recipients) if s), "")
    original = next(
        (_message_id(b.get("Original-Message-ID")) for b in blocks if b.get("Original-Message-ID")),
        None,
    )
    attached = _original_headers(msg)
    if original is None and attached is not None:
        original = _message_id(attached.get("Message-ID"))
    if original is None:
        original = _message_id(msg.get("In-Reply-To"))
    recipient = next(
        (
            _address(b.get("Final-Recipient") or b.get("Original-Recipient"))
            for b in recipients
            if b.get("Final-Recipient") or b.get("Original-Recipient")
        ),
        None,
    )
    if recipient is None and attached is not None:
        recipient = _address(attached.get("To"))
    return DsnReport(status=status, original_message_id=original, recipient=recipient)


def _is_vendor_ndr(msg: EmailMessage) -> bool:
    local, _, domain = parseaddr(_text(msg.get("From")))[1].lower().partition("@")
    if local.startswith(EXCHANGE_NDR_PREFIX):
        return (
            msg.get(NDR_HEADER) is not None
        )  # the name alone proves nothing: the mark must be there
    if local not in DSN_SENDERS:
        return False
    return (
        msg.get(NDR_HEADER) is not None
        or _text(msg.get("Subject")).lower().startswith(NDR_SUBJECT)
        or (local == "mailer-daemon" and domain in GMAIL_DOMAINS)
    )


def _own_text(msg: EmailMessage) -> str:
    """The notification's own text parts, not the mail attached to it."""
    parts = msg.iter_parts() if msg.is_multipart() else [msg]
    chunks = [
        str(part.get_content())
        for part in parts
        if part.get_content_type() == "text/plain" and isinstance(part, EmailMessage)
    ]
    return "\n".join(chunks)


def _status_in_text(text: str) -> str:
    match = _SMTP_AND_ENHANCED.search(text) or _ENHANCED.search(text)
    return match.group(1) if match else ""


def _vendor(msg: EmailMessage) -> DsnReport | None:
    if not _is_vendor_ndr(msg):
        return None
    attached = _original_headers(msg)
    if attached is None:
        return None
    return DsnReport(
        status=_status_in_text(_own_text(msg)),
        original_message_id=_message_id(attached.get("Message-ID")),
        recipient=_address(attached.get("To")),
    )


def parse(raw: bytes) -> DsnReport | None:
    """The delivery report in the mail, or None when it is not one (or cannot be read)."""
    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        if not isinstance(msg, EmailMessage):
            return None
        return _rfc3464(msg) or _vendor(msg)
    except Exception:  # an unreadable mail is simply not a DSN; the caller classifies it as mail
        return None

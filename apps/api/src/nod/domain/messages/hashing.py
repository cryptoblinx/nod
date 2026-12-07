"""The content hash that ties an approval to the exact text that will be sent."""

import hashlib

SEPARATOR = "\x1f"


def _unix_newlines(value: str) -> str:
    return value.replace("\r\n", "\n")


def content_hash(subject: str, body: str, footer_text: str, display_name: str) -> str:
    """The hash of everything the recipient sees: subject, body, footer and the sender's name."""
    parts = (subject, body, footer_text, display_name)
    joined = SEPARATOR.join(_unix_newlines(part) for part in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()

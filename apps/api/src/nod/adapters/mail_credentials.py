"""The logins of the SMTP provider: a JSON file named by NOD_MAIL_CREDENTIALS_FILE.

Never the database.

`{"<address>": {"password": "...", "username": "<optional, defaults to the address>"}}`. Addresses
are compared in lower case. A problem names the file and the address, never a password.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import SecretStr


@dataclass(frozen=True)
class MailLogin:
    username: str
    password: SecretStr = SecretStr("")  # repr hides it


# What a caller may show or log when a mailbox has no login: no address, no path.
NO_LOGIN = "no usable login for this mailbox in the file NOD_MAIL_CREDENTIALS_FILE names"


def _entry(path: Path, address: str, raw: object) -> MailLogin:
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: the entry for {address} must be an object with a password")
    password, username = raw.get("password"), raw.get("username", address)
    if not isinstance(password, str) or not password:
        raise ValueError(f"{path}: the entry for {address} has no password")
    if not isinstance(username, str) or not username:
        raise ValueError(f"{path}: the username for {address} must be a non-empty string")
    return MailLogin(username=username, password=SecretStr(password))


def load_credentials(path: Path) -> dict[str, MailLogin]:
    """One login per mailbox address (lower case). Raises ValueError naming the path and address."""
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        # Only the type: a parse error can quote the text around the fault.
        raise ValueError(f"{path}: cannot read the credentials ({type(error).__name__})") from None
    if not isinstance(body, dict):
        raise ValueError(f"{path}: the credentials must be a JSON object keyed by address")
    return {address.strip().lower(): _entry(path, address, raw) for address, raw in body.items()}


def login_for(path: Path, mailbox: str | None) -> MailLogin:
    """The login of one mailbox. Raises ValueError naming the file and the address."""
    address = (mailbox or "").strip().lower()
    if not address:
        raise ValueError("the smtp mail provider needs a mailbox address")
    login = load_credentials(path).get(address)
    if login is None:
        raise ValueError(f"no login for {address} in {path}")
    return login

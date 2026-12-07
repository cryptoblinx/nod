"""What `live` needs for one mailbox, as a list the owner reads before he switches.

The mode change refuses one missing piece at a time; this shows them all at once. It runs the same
checks as `set_send_mode` plus the footer in force, and carries no value: only whether each piece
is there, and which setting to look at when it is not.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy.orm import Session

from nod.config import Settings
from nod.db.models import Mailbox
from nod.domain.control import gate_complete
from nod.domain.legal.footer import current_footer
from nod.domain.legal.postal import footer_address_problem, postal_problem
from nod.domain.sending.mode import holds_demo_data, unsubscribe_base_problem

CheckState = Literal["ok", "missing", "warning"]
PROVIDERS = ("microsoft", "google", "smtp")


@dataclass(frozen=True)
class LiveCheck:
    code: str
    status: CheckState
    text: str


def _check(code: str, ok: bool, yes: str, no: str) -> LiveCheck:
    return LiveCheck(code, "ok" if ok else "missing", yes if ok else no)


def _gate(db: Session, settings: Settings) -> LiveCheck:
    if gate_complete(db):
        return LiveCheck("gate", "ok", "Gates G1-G6 are all ticked: live mail goes to anyone.")
    if settings.test_recipients:
        return LiveCheck(
            "gate",
            "warning",
            "Gates G1-G6 are not all ticked: live mail goes only to the addresses in "
            "NOD_TEST_RECIPIENTS; the rest waits.",
        )
    return LiveCheck(
        "gate",
        "missing",
        "Gates G1-G6 are not all ticked and NOD_TEST_RECIPIENTS is empty: live is refused.",
    )


def _footer(db: Session, now: datetime) -> LiveCheck:
    footer = current_footer(db, now)
    if footer is None:
        return LiveCheck(
            "footer", "missing", "There is no legal footer: no email leaves without one."
        )
    if footer_address_problem(footer.postal_address) is not None:
        return LiveCheck(
            "footer",
            "missing",
            f"Footer version {footer.version} has no full postal address: save a new version.",
        )
    return LiveCheck(
        "footer", "ok", f"Footer version {footer.version} is in force, with an address."
    )


def _smtp_login_missing(settings: Settings, address: str) -> bool:
    """True when the credentials file has no usable entry for this mailbox address."""
    from nod.adapters.mail_credentials import load_credentials

    path = settings.mail_credentials_file
    try:
        return path is None or address.strip().lower() not in load_credentials(path)
    except ValueError:
        return True


def _provider(settings: Settings, mailbox: Mailbox) -> LiveCheck:
    if settings.mail_provider == "smtp" and _smtp_login_missing(settings, mailbox.address):
        return LiveCheck(
            "provider",
            "missing",
            f"NOD_MAIL_CREDENTIALS_FILE has no login for {mailbox.address}: add it.",
        )
    return _check(
        "provider",
        settings.mail_provider in PROVIDERS,
        f"Mail provider: {settings.mail_provider}.",
        "No mail provider is set: NOD_MAIL_PROVIDER is none.",
    )


def live_checklist(
    db: Session, mailbox: Mailbox, settings: Settings, now: datetime
) -> list[LiveCheck]:
    """Each piece live needs for this mailbox, in the order the mode change checks them."""
    base_problem = unsubscribe_base_problem(settings.unsubscribe_base_url, settings.public_host)
    return [
        _check(
            "demo",
            not holds_demo_data(db),
            "This database holds no demo data.",
            "This database holds the demo data: start again with an empty database.",
        ),
        _check(
            "unsubscribe_link",
            base_problem is None,
            "The unsubscribe link is https on the public address.",
            "The unsubscribe link is not public:"
            " check NOD_UNSUBSCRIBE_BASE_URL and NOD_PUBLIC_HOST.",
        ),
        _check(
            "postal_address",
            postal_problem(settings.postal_address) is None,
            "NOD_POSTAL_ADDRESS is set.",
            "NOD_POSTAL_ADDRESS is missing or holds a placeholder.",
        ),
        _check(
            "owner",
            settings.reply_signing.owner_name is not None,
            "NOD_OWNER_NAME is set: the reply agent can name who it works for.",
            "NOD_OWNER_NAME is not set: the reply agent has nobody to name.",
        ),
        _check(
            "assistant",
            settings.reply_signing.name_for(mailbox.address) is not None,
            "This mailbox has an assistant name to sign answers.",
            "This mailbox has no assistant name: add it to NOD_ASSISTANT_NAME.",
        ),
        _gate(db, settings),
        _provider(settings, mailbox),
        _footer(db, now),
    ]

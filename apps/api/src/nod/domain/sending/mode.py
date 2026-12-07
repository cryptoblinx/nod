"""Changing a mailbox's send mode. Live is refused here, before anything changes."""

from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from nod.adapters.sender import (
    AssistantNameMissing,
    DemoDataPresent,
    PostalAddressPlaceholder,
    UnsubscribeBaseNotPublic,
    UnsubscribeBaseUnsafe,
    sender_for,
)
from nod.config import LOOPBACK_HOSTS, Settings
from nod.constants import DEMO_MAILBOX_ADDRESS
from nod.db.models import Mailbox
from nod.db.models.sending import SEND_MODES
from nod.domain import audit
from nod.domain.control import gate_complete
from nod.domain.legal.postal import postal_problem

# Checking `live` builds no sender that writes files, so the outbox is only a placeholder argument.
_UNUSED_OUTBOX = Path()


LOOPBACK_OR_HTTP = "loopback_or_http"
NOT_PUBLIC_HOST = "not_public_host"


def _host_name(host: str | None) -> str:
    """A host in the normal form the public-host guard compares: lower-case, no final dot."""
    return (host or "").strip().lower().rstrip(".")


def unsubscribe_base_problem(base_url: str, public_host: str | None = None) -> str | None:
    """Why the footer's opt-out link could not work for a recipient, or None.

    It points at this machine or is not served over https; or, with a public host set, it names
    another host: the panel's private address is https and not loopback, yet only the private
    network can open it, so every recipient would get a dead link.
    """
    parts = urlsplit(base_url)
    host = _host_name(parts.hostname)
    if parts.scheme != "https" or not host or host in LOOPBACK_HOSTS:
        return LOOPBACK_OR_HTTP
    if public_host and host != _host_name(public_host):
        return NOT_PUBLIC_HOST
    return None


def unsubscribe_base_is_unsafe(base_url: str, public_host: str | None = None) -> bool:
    return unsubscribe_base_problem(base_url, public_host) is not None


def refuse_unsafe_base(base_url: str, public_host: str | None) -> None:
    """Raise when live sending would put a link in the footer that the public cannot open."""
    problem = unsubscribe_base_problem(base_url, public_host)
    if problem == LOOPBACK_OR_HTTP:
        raise UnsubscribeBaseUnsafe("unsubscribe base url is loopback or not https")
    if problem == NOT_PUBLIC_HOST:
        raise UnsubscribeBaseNotPublic("unsubscribe base url is not on the public host")


def refuse_live_without_signing_and_address(mailbox: Mailbox, settings: Settings) -> None:
    """Raise when live sending would put a placeholder street in the footer or leave
    this mailbox's answers with no owner to name or no name to sign them. Nothing here carries
    the values."""
    if postal_problem(settings.postal_address) is not None:
        raise PostalAddressPlaceholder("NOD_POSTAL_ADDRESS is missing or holds a placeholder")
    signing = settings.reply_signing
    if signing.owner_name is None:
        raise AssistantNameMissing("NOD_OWNER_NAME is not set")
    if signing.name_for(mailbox.address) is None:
        raise AssistantNameMissing("this mailbox has no assistant name in NOD_ASSISTANT_NAME")


def holds_demo_data(db: Session) -> bool:
    """Whether `nod demo` was run here: its mailbox exists. Its footer names an invented
    company, so nothing may go live next to it."""
    found = db.scalar(select(Mailbox.id).where(Mailbox.address == DEMO_MAILBOX_ADDRESS))
    return found is not None


def set_send_mode(
    db: Session,
    mailbox_id: int,
    mode: str,
    *,
    actor: str,
    unsubscribe_base_url: str,
    settings: Settings | None = None,
) -> Mailbox:
    """Set a mode; `live` raises (unsafe opt-out link, locked gate, or no mail provider).

    `settings` says which provider could send and which host is public; without it `live` never
    has a sender. The checks, in order: the database is not a demo; the link is https and not
    loopback; it is on the public host; the postal address is real; the owner has a name and
    the mailbox an assistant name;
    the gate is complete, or NOD_TEST_RECIPIENTS names the owner's test addresses; a provider
    exists. The link, address and name checks have no override. Without `settings` the provider
    check refuses anyway, so the address and name checks need it to be there. The caller commits.
    """
    if mode not in SEND_MODES:
        raise ValueError(f"unknown send mode {mode!r}")
    mailbox = db.scalars(select(Mailbox).where(Mailbox.id == mailbox_id).with_for_update()).one()
    if mode == "live":
        if holds_demo_data(db):
            raise DemoDataPresent("this database holds the demo data")
        public_host = None if settings is None else settings.public_host
        refuse_unsafe_base(unsubscribe_base_url, public_host)
        if settings is not None:
            refuse_live_without_signing_and_address(mailbox, settings)
        sender_for(
            "live", gate_complete=gate_complete(db), outbox=_UNUSED_OUTBOX, settings=settings
        )
    previous = mailbox.send_mode
    mailbox.send_mode = mode
    audit.record(
        db,
        actor=actor,
        action="mailbox.send_mode",
        entity="mailbox",
        entity_id=mailbox.id,
        details={"mailbox_id": mailbox.id, "from": previous, "to": mode},
    )
    return mailbox

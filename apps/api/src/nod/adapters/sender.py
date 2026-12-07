"""Who puts a message on the wire: nobody (disabled), a file per message (dry run), or the provider.

`live` is refused until the gate is complete, and then only the configured provider can build one:
no provider, no live sender. The provider senders live in their own modules (Graph, Gmail, SMTP).

A provider sender acts as one mailbox: the one the caller names (`mailbox`, the address of the
message's mailbox row), or NOD_MAIL_USER when none is named. The app registration is one for all
the mailboxes; which mailbox a mail leaves from is decided by the message, not by configuration.

One exception: while the gate is open, a live sender is built when NOD_TEST_RECIPIENTS
lists the owner's own mailboxes, and it refuses, before anything leaves, a To outside that list.
"""

import hashlib
import os
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from nod.config import Settings

if TYPE_CHECKING:
    import httpx


@dataclass(frozen=True)
class Accepted:
    provider_id: str | None


@dataclass(frozen=True)
class Rejected:
    code: int
    permanent: bool


@dataclass(frozen=True)
class Uncertain:
    reason: str


SendResult = Accepted | Rejected | Uncertain


class SenderDisabled(RuntimeError):
    pass


class LiveSendingLocked(RuntimeError):
    """Live sending is refused: the gate (G1-G6) is not complete."""


class DemoDataPresent(LiveSendingLocked):
    """Live sending is refused: this database holds the data of `nod demo`."""


class UnsubscribeBaseUnsafe(LiveSendingLocked):
    """Live sending is refused: the opt-out link would point at this machine or lack https."""


class UnsubscribeBaseNotPublic(UnsubscribeBaseUnsafe):
    """Live sending is refused: the opt-out link names a host other than NOD_PUBLIC_HOST."""


class PostalAddressPlaceholder(LiveSendingLocked):
    """Live sending is refused: NOD_POSTAL_ADDRESS is missing or holds a <marker>."""


class AssistantNameMissing(LiveSendingLocked):
    """Live sending is refused: the mailbox has no name in NOD_ASSISTANT_NAME."""


class LiveSenderUnavailable(RuntimeError):
    """The gate is complete but no mail provider is configured to build a live sender."""


class RecipientNotListed(LiveSendingLocked):
    """A live send with the gate open went to an address outside NOD_TEST_RECIPIENTS: refused
    before anything left the machine."""


@dataclass(frozen=True)
class SentProbe:
    """What a sender may use to find out whether a message went out.

    The Message-ID is ours; a provider may rewrite it, so the recipient and the moment of the
    attempt (`sent_around`, when the row last changed: at or after the send) and the subject
    (`subject`) let it find the mail by another way.
    """

    message_id_smtp: str
    to_address: str = ""
    sent_around: datetime | None = None
    subject: str = ""


class Sender(Protocol):
    def send(self, email: EmailMessage) -> SendResult: ...

    def find_sent(self, probe: SentProbe) -> bool | None:
        """Whether the message went out: True or False, or None when this sender cannot tell.

        A sender that can also tell the id the provider gave the mail offers an optional
        `provider_id_of(probe) -> str | None`, asked right after a True.
        """
        ...


class DisabledSender:
    def send(self, email: EmailMessage) -> SendResult:
        raise SenderDisabled("sending is disabled for this mailbox")

    def find_sent(self, probe: SentProbe) -> bool | None:
        return None


class DryRunSender:
    """Writes `<outbox>/<sha256(message id)[:32]>.eml`; the name carries nothing of the lead."""

    def __init__(self, outbox: Path) -> None:
        self.outbox = outbox

    def _path(self, message_id_smtp: str) -> Path:
        digest = hashlib.sha256(message_id_smtp.encode("utf-8")).hexdigest()[:32]
        return self.outbox / f"{digest}.eml"

    def send(self, email: EmailMessage) -> SendResult:
        target = self._path(str(email["Message-ID"]))
        self.outbox.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".part")
        partial.write_bytes(email.as_bytes())
        os.replace(partial, target)  # a reader never sees half a file
        return Accepted(provider_id=None)

    def find_sent(self, probe: SentProbe) -> bool | None:
        return self._path(probe.message_id_smtp).is_file()


def _recipient(email: EmailMessage) -> str:
    """The To address in normal form, or "" when it cannot be read as one address."""
    addresses = getattr(email["To"], "addresses", ())
    if len(addresses) != 1:
        return ""
    return str(addresses[0].addr_spec).strip().lower()


class ListedRecipientsOnly:
    """A live sender while the gate is open: it sends only to the owner's test addresses.

    Guard 3 already holds every other recipient; this is the second lock, where the mail leaves.
    """

    def __init__(self, inner: Sender, listed: tuple[str, ...]) -> None:
        self.inner = inner
        self.listed = frozenset(listed)

    def send(self, email: EmailMessage) -> SendResult:
        if _recipient(email) not in self.listed:
            raise RecipientNotListed("the gate is open and the recipient is not a test address")
        return self.inner.send(email)

    def find_sent(self, probe: SentProbe) -> bool | None:
        return self.inner.find_sent(probe)

    def provider_id_of(self, probe: SentProbe) -> str | None:
        provider_id_of = getattr(self.inner, "provider_id_of", None)
        return None if provider_id_of is None else provider_id_of(probe)


def _provider_sender(
    settings: Settings | None, http: "httpx.Client | None", mailbox: str | None
) -> Sender:
    if settings is not None and settings.mail_provider == "microsoft":
        # Imported here: the provider module builds on the types above.
        from nod.adapters.http import shared_http_client
        from nod.adapters.mail_microsoft import microsoft_sender

        return microsoft_sender(settings, http or shared_http_client(), mailbox)
    if settings is not None and settings.mail_provider == "google":
        from nod.adapters.http import shared_http_client
        from nod.adapters.mail_google import google_sender

        return google_sender(settings, http or shared_http_client(), mailbox)
    if settings is not None and settings.mail_provider == "smtp":
        from nod.adapters.mail_smtp import smtp_sender

        return smtp_sender(settings, mailbox)
    raise LiveSenderUnavailable("no mail provider is configured for live sending")


def sender_for(
    send_mode: str,
    *,
    gate_complete: bool,
    outbox: Path,
    settings: Settings | None = None,
    http: "httpx.Client | None" = None,
    mailbox: str | None = None,
) -> Sender:
    """`mailbox` is the address a live sender acts as; without it, the configured NOD_MAIL_USER."""
    if send_mode == "disabled":
        return DisabledSender()
    if send_mode == "dry_run":
        return DryRunSender(outbox)
    if send_mode == "live":
        if gate_complete:
            return _provider_sender(settings, http, mailbox)
        listed = () if settings is None else settings.test_recipients
        if not listed:
            raise LiveSendingLocked("live sending stays locked until the gate is complete")
        return ListedRecipientsOnly(_provider_sender(settings, http, mailbox), listed)
    raise ValueError(f"unknown send mode {send_mode!r}")

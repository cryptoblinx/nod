"""What an answer to a reply carries in place of the cold footer: who is writing, and from where.

The agent says it is an AI agent in a line that is fixed text, appended by code, never written by
the model. Under it go the campaign's signature, the company and its postal address (taken from
the footer version the message was written under). The whole block is inside the content hash,
exactly as the footer is for a cold email, so what the owner approved is what leaves.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from nod.db.models import Campaign, Footer, Mailbox, Message
from nod.domain.messages.assistant import OPTOUT_LINE, ReplySigning

PRESENTATION_LINE = (
    "{name}, AI agent on {owner}'s team. {owner} reads every thread; "
    "reply '{owner}' to reach them directly."
)
UNSET_NAME = "[assistant name not set]"
UNSET_OWNER = "[owner name not set]"


@dataclass(frozen=True)
class SignatureParts:
    signature: str
    company: str
    postal_address: str


def signature_parts(campaign: Campaign, footer: Footer) -> SignatureParts:
    return SignatureParts(
        signature=(campaign.signature or "").strip(),
        company=footer.company.strip(),
        postal_address=footer.postal_address.strip(),
    )


def presentation_line(name: str, owner: str) -> str:
    return PRESENTATION_LINE.format(name=name.strip(), owner=owner.strip())


def render_signature(
    name: str, owner: str, parts: SignatureParts, *, optout_line: bool = False
) -> str:
    """The presentation line, then signature, company and address, one per line.

    With `optout_line` the opt-out line is the last one: it is part of the block, so of the hash.
    """
    lines = (presentation_line(name, owner), parts.signature, parts.company, parts.postal_address)
    if optout_line:
        lines = (*lines, OPTOUT_LINE)
    return "\n".join(line for line in lines if line)


def has_presentation(block: str | None, name: str | None, owner: str | None) -> bool:
    """Whether the block that would go out says who is writing (the `kind = reply` footer)."""
    if not (block and name and name.strip() and owner and owner.strip()):
        return False
    return presentation_line(name, owner) in block


@dataclass(frozen=True)
class SignatureBlock:
    """The block of one message. With no assistant or owner name the text carries a placeholder
    and `missing` is True: the caller decides what that means (the queue shows it, the sender
    sends the message back to review, an edit is refused)."""

    text: str
    missing: bool


def signature_block(db: Session, message: Message, signing: ReplySigning) -> SignatureBlock:
    """The one builder of an answer's block: review, queue, edit and sender all come here.

    The name is the one configured for the mailbox the message leaves from; the owner is the
    operator's, the same for every mailbox.
    """
    campaign = db.get(Campaign, message.campaign_id)
    footer = db.scalars(select(Footer).where(Footer.version == message.footer_version)).one()
    mailbox = db.get(Mailbox, message.mailbox_id)
    assistant_name = signing.name_for(mailbox.address)
    missing = assistant_name is None or signing.owner_name is None
    text = render_signature(
        assistant_name or UNSET_NAME,
        signing.owner_name or UNSET_OWNER,
        signature_parts(campaign, footer),
        optout_line=signing.optout_line,
    )
    return SignatureBlock(text, missing)

"""The reply world: a sent cold email, the reply a person wrote to it, and the agent's answer.

Plain functions over the send world (`world`), not fixtures: a test builds the thread it needs.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from email import message_from_bytes, policy
from uuid import uuid4

from sqlalchemy import select

from fixtures.compose_world import LONG_AGO, RecordingDrafter
from fixtures.pipeline import make_campaign, make_contact, make_lead, make_mailbox, make_message
from fixtures.send_world import NOW, World
from nod.db.models import Campaign, Contact, Mailbox, Message, Reply
from nod.domain import autonomy
from nod.domain.messages.assistant import ReplySigning, parse_assistant_names
from nod.domain.messages.hashing import content_hash
from nod.domain.messages.signature import render_signature, signature_parts
from nod.domain.replying import draft_replies

NAME = "Nora"
INTERESTED_TEXT = "Thanks for reaching out. Tell me more about how that would work for us."
OWNER_NAME = "Alex"
ANSWER_BODY = "Glad it helps. Which part of the month-end close takes the most hours for you?"


@dataclass
class Scene:
    contact: Contact
    cold: Message
    reply: Reply


def signing_for(name: str | None, *, optout: bool = False) -> ReplySigning:
    """What the answers are signed with: one bare name for every mailbox (or none at all)."""
    return ReplySigning(parse_assistant_names(name), optout_line=optout, owner_name=OWNER_NAME)


def with_assistant(world: World, name: str | None = NAME, *, optout: bool = False) -> World:
    """The send world's settings with an assistant name, and a footer already in force."""
    world.settings = world.settings.model_copy(
        update={"assistant_name": name, "reply_optout_line": optout, "owner_name": OWNER_NAME}
    )
    world.footer.effective_from = LONG_AGO
    world.db.commit()
    return world


def second_campaign(world: World, name: str = "second-test") -> Campaign:
    """A campaign on a new mailbox of the same world: where a per-mailbox name is told apart."""
    mailbox = make_mailbox(world.db, ramp_start=world.mailbox.ramp_start)
    campaign = make_campaign(world.db, mailbox=mailbox, name=name)
    world.db.commit()
    return campaign


def scene(
    world: World,
    *,
    campaign: Campaign | None = None,
    text: str = INTERESTED_TEXT,
    classification: str = "interested",
    lead_status: str = "replied",
    received_before: timedelta = timedelta(hours=1),
    contact: Contact | None = None,
) -> Scene:
    """A contact that got a cold email and wrote back; the lead moved on to `replied`."""
    world.count += 1
    if contact is None:
        lead_id = make_lead(
            world.db,
            campaign=campaign or world.campaign,
            company=f"Brandco {world.count}",
            status=lead_status,
        ).id
        contact = make_contact(
            world.db,
            campaign=campaign or world.campaign,
            lead_id=lead_id,
            email=f"owner{world.count}@brandco{world.count}.example.com",
        )
        cold = make_message(world.db, contact=contact, footer=world.footer, approved_by="owner")
        cold.status = "sent"  # the factory inserts it approved; the send is set here
        cold.sent_at = NOW - timedelta(days=2)
    else:
        cold = world.db.scalars(
            select(Message).where(Message.contact_id == contact.id, Message.kind == "cold")
        ).first()
    reply = Reply(
        message_id=cold.id,
        contact_id=contact.id,
        message_id_smtp=f"<{uuid4().hex}@brandco.example.com>",
        received_at=NOW - received_before,
        classification=classification,
        body=text,
    )
    world.db.add(reply)
    world.db.commit()
    return Scene(contact, cold, reply)


def answer_for(
    world: World,
    on: Scene,
    *,
    step_number: int = 1,
    status: str = "scheduled",
    approved_by: str | None = "owner",
    subject: str | None = None,
    body: str = ANSWER_BODY,
    name: str = NAME,
    optout: bool = False,
    due: datetime = NOW - timedelta(minutes=5),
) -> Message:
    """The agent's answer to the reply, hashed over the block it would really carry."""
    campaign = world.db.get(Campaign, on.contact.campaign_id)
    mailbox = world.db.get(Mailbox, campaign.mailbox_id)
    block = render_signature(
        name, "Alex", signature_parts(campaign, world.footer), optout_line=optout
    )
    subject = subject or f"Re: {on.cold.subject}"
    digest = content_hash(subject, body, block, mailbox.display_name)
    fields = {
        "contact_id": on.contact.id,
        "campaign_id": campaign.id,
        "step_id": None,
        "step_number": step_number,
        "kind": "reply",
        "mailbox_id": mailbox.id,
        "subject": subject,
        "body": body,
        "footer_version": world.footer.version,
        "content_hash": digest,
        "status": status,
        "in_reply_to": on.reply.message_id_smtp,
        "thread_id": on.cold.message_id_smtp,
        "expires_on": NOW.date(),
    }
    if approved_by is not None:
        fields.update(
            approved_by=approved_by,
            approved_at=NOW,
            approved_hash=digest,
            message_id_smtp=f"<{uuid4().hex}@send.example.com>",
        )
    if status == "scheduled":
        fields["scheduled_for"] = due
    if status == "sent":
        fields["sent_at"] = NOW - timedelta(hours=1)
    message = Message(**fields)
    world.db.add(message)
    world.db.commit()
    return message


def run_replies(
    world: World,
    drafter: RecordingDrafter | None = None,
    name: str | None = NAME,
    *,
    signing: ReplySigning | None = None,
):
    """One run of the answering job over the world's database; (drafter, counts)."""
    drafter = drafter or RecordingDrafter()
    counts = draft_replies(world.factory, NOW, drafter, signing or signing_for(name))
    return drafter, counts


def answers(world: World) -> list[Message]:
    with world.factory() as fresh:
        return list(
            fresh.scalars(select(Message).where(Message.kind == "reply").order_by(Message.id))
        )


def reply_row(world: World, on: Scene) -> Reply:
    with world.factory() as fresh:
        return fresh.get(Reply, on.reply.id)


def contact_row(world: World, on: Scene) -> Contact:
    with world.factory() as fresh:
        return fresh.get(Contact, on.contact.id)


def promote_replies(world: World) -> None:
    """`reply_email` to `autonomous`, through the 50 clean approvals."""
    action = autonomy.REPLY_ACTION
    for _ in range(autonomy.CLEAN_APPROVALS_FOR_AUTONOMOUS):
        autonomy.record_owner_approval(
            world.db, action=action, corrected=False, actor="owner", now=NOW
        )
    autonomy.promote(world.db, action, actor="owner", now=NOW)
    world.db.commit()


def sent_body(world: World, index: int = 0) -> str:
    """The decoded text of the index-th email the dry-run sender wrote."""
    raw = world.emls()[index].read_bytes()
    return message_from_bytes(raw, policy=policy.default).get_content()

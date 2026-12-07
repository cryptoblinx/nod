"""The drafting world: a mailbox, a campaign with steps, a footer and ready contacts."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from fixtures.pipeline import (
    BASE_URL,
    CLEAN_BODY,
    make_campaign,
    make_contact,
    make_footer,
    make_lead,
    make_mailbox,
    make_message,
)
from nod.db.engine import make_session_factory
from nod.db.models import Campaign, Contact, Footer, Mailbox, Message
from nod.domain import autonomy
from nod.domain.drafting.compose import (
    draft_due,
)
from nod.domain.drafting.drafter import (
    Draft,
    DraftRequest,
)

NOW = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)
LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)
CLEAN_DRAFT = Draft(subject="Your Staff Accountant opening", body=CLEAN_BODY)
TOUCH_2_STEP = 2
FOLLOW_UP_BODY = (
    "One more thought on the Staff Accountant seat at Brandco Accounting. When a seat sits empty, "
    "the close lands on whoever is closest to it. An agent can take the first pass on the "
    "reconciliations in week {n}, so they only check it. Would that help?\n\nSam"
)
# The amount goes before the closing question: the skill wants the question as the last line.
PRICED_DRAFT = Draft(
    subject="Your Staff Accountant opening",
    body=CLEAN_BODY.replace(
        "That part of the month", "The listing pays $65,000. That part of the month"
    ),
)


def varied_draft(message_id: int, step_number: int = 1) -> Draft:
    """CLEAN_DRAFT with a question and a close of its own, as the model writes them.

    The guide refuses a close used twice in a day and a follow-up that repeats its thread, so a
    test drafter that answered every contact with the same text would see its drafts discarded.
    Touch 2 is a short follow-up (the skill: at most 50 words) with a new angle.
    """
    if step_number == TOUCH_2_STEP:
        return Draft(subject=CLEAN_DRAFT.subject, body=FOLLOW_UP_BODY.format(n=message_id))
    body = CLEAN_BODY.replace(
        "Who ends up staying late to finish them?",
        f"Who ends up staying late to finish them in week {message_id}?",
    ).replace(
        "That part of the month can get a lot lighter.",
        f"That part of week {message_id} can get a lot lighter.",
    )
    return Draft(subject=CLEAN_DRAFT.subject, body=body)


@dataclass
class RecordingDrafter:
    """Keeps every request and answers with a fixed draft (or raises the given error).

    Without a fixed draft it answers `varied_draft` for the request's message id.
    """

    draft_to_return: Draft | None = None
    error: Exception | None = None
    requests: list[DraftRequest] = field(default_factory=list)

    def draft(self, request: DraftRequest) -> Draft:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return self.draft_to_return or varied_draft(request.message_id, request.step_number)


@dataclass
class World:
    mailbox: Mailbox
    campaign: Campaign
    footer: Footer | None
    contacts: list[Contact]


def add_ready_contact(db: Session, campaign: Campaign, index: int, **signal_args) -> Contact:
    signal_args.setdefault("signal_url", f"https://jobs.example.com/{index}")
    lead = make_lead(db, campaign=campaign, company=f"Brandco {index}", **signal_args)
    return make_contact(
        db, campaign=campaign, lead_id=lead.id, email=f"owner{index}@brandco{index}.example.com"
    )


def build_world(
    db: Session,
    *,
    contacts: int = 1,
    footer: bool = True,
    campaign_limit: int = 500,
    mailbox_limit: int = 30,
    steps: tuple[tuple[int, str, int], ...] = ((1, "A", 0), (2, "A", 3)),
    **signal_args,
) -> World:
    mailbox = make_mailbox(db, daily_limit=mailbox_limit)
    campaign = make_campaign(db, mailbox=mailbox, steps=steps)
    campaign.daily_limit = campaign_limit
    current = None
    if footer:
        current = make_footer(db)
        current.effective_from = LONG_AGO
    people = [add_ready_contact(db, campaign, i, **signal_args) for i in range(contacts)]
    db.commit()
    return World(mailbox, campaign, current, people)


def mark_sent(
    db: Session, contact: Contact, footer: Footer, sent_at: datetime, **fields
) -> Message:
    """A step-1 message already sent at `sent_at`."""
    message = make_message(db, contact=contact, footer=footer, approved_by="owner")
    message.status = "sent"
    message.sent_at = sent_at
    message.created_at = sent_at - timedelta(days=1)
    for name, value in fields.items():
        setattr(message, name, value)
    db.flush()
    return message


def run(engine, drafter, now: datetime = NOW) -> dict[str, int]:
    return draft_due(make_session_factory(engine), drafter, now, unsubscribe_base_url=BASE_URL)


def stored(engine, *where) -> list[Message]:
    with make_session_factory(engine)() as fresh:
        return list(fresh.scalars(select(Message).where(*where).order_by(Message.id)))


def promote_to_autonomous(db: Session, now: datetime) -> None:
    for _ in range(autonomy.CLEAN_APPROVALS_FOR_AUTONOMOUS):
        autonomy.record_owner_approval(
            db, action=autonomy.SEND_ACTION, corrected=False, actor="owner", now=now
        )
    autonomy.promote(db, autonomy.SEND_ACTION, actor="owner", now=now)
    db.commit()

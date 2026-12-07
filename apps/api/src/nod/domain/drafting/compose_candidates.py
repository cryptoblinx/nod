"""What the drafting job drafts next: candidates, daily budgets and the request for each.

Read-only. `plan_work` runs inside one short transaction and returns the Work items (in the order
follow-ups, first emails, redos) plus the counters of everything it left out and why. The flow that
calls the drafter and stores the result is in compose.py.
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import and_, exists, func, select
from sqlalchemy.orm import Session, aliased

from nod.constants import COLD, FIRST_STEP
from nod.db.models import (
    Campaign,
    Contact,
    Footer,
    Mailbox,
    Message,
    Sequence,
    SequenceStep,
)
from nod.db.models.campaigns import VARIANTS
from nod.domain import autonomy, lessons, operator
from nod.domain.campaigns import ACTIVE
from nod.domain.drafting.drafter import DraftRequest
from nod.domain.leads import has_signal, is_mailable, lead_context, lead_state
from nod.domain.legal.footer import FooterError, current_footer, footer_for_contact
from nod.domain.legal.region import check_recipient
from nod.domain.legal.suppression import find_suppression
from nod.domain.scheduling import day_cap, mailbox_local_date

log = logging.getLogger("nod.compose")

FIRST_EMAIL_DAILY_CAP = 25
FOLLOW_UP_DAILY_CAP = 60
MAX_DRAFT_ATTEMPTS = 2

REPLY_PREFIX = "Re: "
VALIDATOR_REASON = "validator"

FIRST = "first"
FOLLOW_UPS = "follow_ups"
REDONE = "redone"
INVALID = "invalid"
NO_SIGNAL = "skipped_no_signal"
NO_FOOTER = "skipped_no_footer"
NO_OFFER = "skipped_no_offer"  # the campaign does not say what the sender offers
SUPPRESSED = "skipped_suppressed"
STOPPED = "skipped_stopped"
LEAD_STATE = "skipped_lead_state"  # the lead is not qualified or contacted (or is gone)
CAPPED = "capped"
COUNT_KEYS = (
    FIRST,
    FOLLOW_UPS,
    REDONE,
    INVALID,
    NO_SIGNAL,
    NO_FOOTER,
    NO_OFFER,
    SUPPRESSED,
    STOPPED,
    LEAD_STATE,
    CAPPED,
)


def review_date(now: datetime) -> date:
    """The operator's calendar day: when a draft is due for review and which day a cap is of."""
    return now.astimezone(operator.day_zone()).date()


def day_bounds(now: datetime) -> tuple[datetime, datetime]:
    day = review_date(now)
    zone = operator.day_zone()
    start = datetime.combine(day, time.min, tzinfo=zone)
    return start, datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)


def first_email_cap(db: Session, now: datetime) -> int:
    """First emails allowed per day: 25 while the owner approves each one, the mailboxes' caps
    after.

    Each active mailbox counts with its own `day_cap` for today in its own time zone, so a mailbox
    in its ramp contributes 20 and not its full limit.
    """
    if autonomy.current(db, autonomy.SEND_ACTION).level == autonomy.LEVEL_WITH_APPROVAL:
        return FIRST_EMAIL_DAILY_CAP
    mailboxes = db.scalars(
        select(Mailbox).where(Mailbox.send_status == "ok", Mailbox.send_mode != "disabled")
    )
    return sum(day_cap(mailbox, mailbox_local_date(mailbox.timezone, now)) for mailbox in mailboxes)


@dataclass(frozen=True)
class Reply:
    subject: str
    in_reply_to: str | None
    thread_id: str | None


@dataclass(frozen=True)
class Work:
    """One draft to ask for, with everything storing it needs, so phase 3 reads nothing else."""

    outcome: str  # the count key when the draft becomes a draft
    contact_id: int
    campaign_id: int
    step_id: int
    mailbox_id: int
    request: DraftRequest
    footer_version: int
    footer_text: str
    display_name: str  # the sender name the hash covers
    diagnostic_script_ready: bool
    reply: Reply | None
    prior_discards: int
    redo_id: int | None


@dataclass(frozen=True)
class _Run:
    now: datetime
    footer: Footer | None
    base_url: str


@dataclass
class _Budget:
    first_left: int
    follow_up_left: int
    campaign_used: dict[int, int]

    def first_allowed(self, campaign: Campaign) -> bool:
        used = self.campaign_used.get(campaign.id, 0)
        return self.first_left > 0 and used < campaign.daily_limit

    def spend_first(self, campaign: Campaign) -> None:
        self.first_left -= 1
        self.campaign_used[campaign.id] = self.campaign_used.get(campaign.id, 0) + 1


@dataclass
class Plan:
    counts: dict[str, int]
    works: list[Work]

    def take(self, result: Work | str) -> bool:
        """Keep a Work; a string is the count key of the reason it was skipped."""
        if isinstance(result, str):
            self.counts[result] += 1
            return False
        self.works.append(result)
        return True


def _budget_for_today(db: Session, now: datetime) -> _Budget:
    start, end = day_bounds(now)
    rows = db.execute(
        select(Message.campaign_id, Message.step_number, func.count())
        .where(Message.created_at >= start, Message.created_at < end, Message.kind == COLD)
        .group_by(Message.campaign_id, Message.step_number)
    ).all()
    firsts_by_campaign = {
        campaign_id: n for campaign_id, step_number, n in rows if step_number == FIRST_STEP
    }
    follow_ups = sum(n for _, step_number, n in rows if step_number != FIRST_STEP)
    return _Budget(
        first_left=max(0, first_email_cap(db, now) - sum(firsts_by_campaign.values())),
        follow_up_left=max(0, FOLLOW_UP_DAILY_CAP - follow_ups),
        campaign_used=firsts_by_campaign,
    )


def _validator_discards(db: Session) -> dict[tuple[int, int], int]:
    rows = db.execute(
        select(Message.contact_id, Message.step_number, func.count())
        .where(
            Message.kind == COLD,
            Message.status == "discarded",
            Message.reason == VALIDATOR_REASON,
        )
        .group_by(Message.contact_id, Message.step_number)
    ).all()
    return {(contact_id, step_number): n for contact_id, step_number, n in rows}


def _steps(db: Session) -> dict[tuple[int, int, str], SequenceStep]:
    rows = db.execute(
        select(Sequence.campaign_id, SequenceStep).join(
            SequenceStep, SequenceStep.sequence_id == Sequence.id
        )
    ).all()
    return {(campaign_id, step.step, step.variant): step for campaign_id, step in rows}


def _first_step(
    steps: dict[tuple[int, int, str], SequenceStep], campaign_id: int, variant: str | None
) -> SequenceStep | None:
    """The contact's own variant when it has one, else the first variant the sequence defines."""
    for candidate in (variant, *VARIANTS):
        if candidate is not None and (found := steps.get((campaign_id, FIRST_STEP, candidate))):
            return found
    return None


def _sent_before(db: Session, contact_id: int, step_number: int) -> list[Message]:
    return list(
        db.scalars(
            select(Message)
            .where(
                Message.contact_id == contact_id,
                Message.kind == COLD,
                Message.status == "sent",
                Message.step_number < step_number,
            )
            .order_by(Message.step_number)
        )
    )


def _build_work(
    db: Session,
    run: _Run,
    *,
    outcome: str,
    contact: Contact,
    campaign: Campaign,
    step: SequenceStep,
    previous: list[Message],
    reply: Reply | None,
    prior_discards: int,
    redo: Message | None = None,
) -> Work | str:
    """The Work for this contact and step, or the count key of why there is none."""
    if run.footer is None:
        return NO_FOOTER
    if not (campaign.offer or "").strip():
        # Nothing says what the sender offers: an email written now would have to make it up.
        return NO_OFFER
    if contact.status != "ready":
        # A doubtful, pending or rejected contact is not written to. The SQL of
        # the first emails and follow-ups already excludes them; a redo reaches this point by id.
        return SUPPRESSED
    if contact.email is None:
        return SUPPRESSED
    if find_suppression(db, contact.email) is not None:
        return SUPPRESSED
    verdict = check_recipient(
        country=contact.country, email=contact.email, legal_basis=contact.legal_basis
    )
    if not verdict.ok:
        # Contacts reach `ready` only through the region check, so this is a row changed since.
        log.warning("drafting skipped contact_id=%d region=%s", contact.id, verdict.reason)
        return SUPPRESSED
    if not is_mailable(lead_state(db, contact.lead_id)):
        return LEAD_STATE
    lead = lead_context(db, contact.lead_id)
    if lead is None or not has_signal(lead):
        return NO_SIGNAL
    try:
        footer_text = footer_for_contact(
            run.footer, token=contact.unsubscribe_token, base_url=run.base_url
        )
    except FooterError:
        log.warning(
            "drafting skipped footer_version=%d: footer cannot be rendered", run.footer.version
        )
        return NO_FOOTER
    request = DraftRequest(
        message_id=0,  # filled in once the id is reserved (or from the row being redone)
        step_number=step.step,
        campaign_name=campaign.name,
        language=campaign.language,
        signature=campaign.signature or "",
        target_title=campaign.target_title,
        instructions=step.instructions,
        contact_name=contact.name,
        contact_job_title=contact.job_title,
        lead=lead,
        previous=tuple((message.subject, message.body) for message in previous),
        redo_note=redo.redo_note if redo else None,
        lesson_notes=lessons.active_texts(db, campaign.playbook, COLD),
        offer=campaign.offer or "",
        proof=campaign.proof or "",
    )
    return Work(
        outcome=outcome,
        contact_id=contact.id,
        campaign_id=campaign.id,
        step_id=step.id,
        mailbox_id=campaign.mailbox_id,
        request=request,
        footer_version=run.footer.version,
        footer_text=footer_text,
        display_name=db.get(Mailbox, campaign.mailbox_id).display_name,
        diagnostic_script_ready=campaign.diagnostic_script_ready,
        reply=reply,
        prior_discards=prior_discards,
        redo_id=redo.id if redo else None,
    )


def _plan_follow_ups(
    db: Session, run: _Run, plan: Plan, budget: _Budget, discards: dict[tuple[int, int], int]
) -> None:
    sent, current_step, next_step, later = (
        aliased(Message),
        aliased(SequenceStep),
        aliased(SequenceStep),
        aliased(Message),
    )
    rows = db.execute(
        select(sent, Contact, Campaign, next_step)
        .join(Contact, Contact.id == sent.contact_id)
        .join(Campaign, Campaign.id == sent.campaign_id)
        .join(current_step, current_step.id == sent.step_id)
        .join(
            next_step,
            and_(
                next_step.sequence_id == current_step.sequence_id,
                next_step.step == sent.step_number + 1,
                next_step.variant == current_step.variant,
            ),
        )
        .where(
            sent.status == "sent",
            sent.sent_at.is_not(None),
            Contact.status == "ready",
            Contact.sequence_stopped_at.is_(None),
            Campaign.status == ACTIVE,
            sent.kind == COLD,
            ~exists().where(
                later.contact_id == sent.contact_id,
                later.kind == COLD,
                later.step_number == sent.step_number + 1,
                later.status != "discarded",
            ),
        )
        .order_by(sent.sent_at, sent.id)
    ).all()
    today = review_date(run.now)
    for message, contact, campaign, step in rows:
        due = review_date(message.sent_at) + timedelta(days=step.wait_days)
        if due > today or discards.get((contact.id, step.step), 0) >= MAX_DRAFT_ATTEMPTS:
            continue
        if run.footer is None:
            plan.counts[NO_FOOTER] += 1
            continue
        if budget.follow_up_left <= 0:
            plan.counts[CAPPED] += 1
            continue
        previous = _sent_before(db, contact.id, step.step)
        reply = Reply(
            subject=REPLY_PREFIX + previous[0].subject,
            in_reply_to=message.message_id_smtp,
            thread_id=message.thread_id or message.message_id_smtp,
        )
        work = _build_work(
            db,
            run,
            outcome=FOLLOW_UPS,
            contact=contact,
            campaign=campaign,
            step=step,
            previous=previous,
            reply=reply,
            prior_discards=discards.get((contact.id, step.step), 0),
        )
        if plan.take(work):
            budget.follow_up_left -= 1


def _plan_first_emails(
    db: Session, run: _Run, plan: Plan, budget: _Budget, discards: dict[tuple[int, int], int]
) -> None:
    steps = _steps(db)
    rows = db.execute(
        select(Contact, Campaign)
        .join(Campaign, Campaign.id == Contact.campaign_id)
        .where(
            Contact.status == "ready",
            Contact.sequence_stopped_at.is_(None),
            Campaign.status == ACTIVE,
            ~exists().where(
                Message.contact_id == Contact.id,
                Message.kind == COLD,
                Message.step_number == FIRST_STEP,
                Message.status != "discarded",
            ),
        )
        .order_by(Contact.id)
    ).all()
    for contact, campaign in rows:
        step = _first_step(steps, campaign.id, contact.variant)
        prior = discards.get((contact.id, FIRST_STEP), 0)
        if step is None or prior >= MAX_DRAFT_ATTEMPTS:
            continue
        if run.footer is None:
            plan.counts[NO_FOOTER] += 1
            continue
        if not budget.first_allowed(campaign):
            plan.counts[CAPPED] += 1
            continue
        work = _build_work(
            db,
            run,
            outcome=FIRST,
            contact=contact,
            campaign=campaign,
            step=step,
            previous=[],
            reply=None,
            prior_discards=prior,
        )
        if plan.take(work):
            budget.spend_first(campaign)


def _plan_redos(db: Session, run: _Run, plan: Plan) -> None:
    """Drafts the owner sent back with a note. They are in place already, so no cap applies."""
    rows = db.execute(
        select(Message, Contact, Campaign, SequenceStep)
        .join(Contact, Contact.id == Message.contact_id)
        .join(Campaign, Campaign.id == Message.campaign_id)
        .join(SequenceStep, SequenceStep.id == Message.step_id)
        .where(Message.status == "draft", Message.redo_note.is_not(None))
        .order_by(Message.id)
    ).all()
    for message, contact, campaign, step in rows:
        if contact.sequence_stopped_at is not None:
            plan.counts[STOPPED] += 1
            continue
        previous = _sent_before(db, contact.id, message.step_number)
        reply = (
            Reply(REPLY_PREFIX + previous[0].subject, message.in_reply_to, message.thread_id)
            if previous
            else None
        )
        plan.take(
            _build_work(
                db,
                run,
                outcome=REDONE,
                contact=contact,
                campaign=campaign,
                step=step,
                previous=previous,
                reply=reply,
                prior_discards=0,
                redo=message,
            )
        )


def plan_work(db: Session, now: datetime, base_url: str) -> Plan:
    run = _Run(now=now, footer=current_footer(db, now), base_url=base_url)
    plan = Plan(counts=dict.fromkeys(COUNT_KEYS, 0), works=[])
    budget = _budget_for_today(db, now)
    discards = _validator_discards(db)
    _plan_follow_ups(db, run, plan, budget, discards)
    _plan_first_emails(db, run, plan, budget, discards)
    _plan_redos(db, run, plan)
    return plan

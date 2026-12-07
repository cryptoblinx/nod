"""Campaigns (a name, a window, caps and a mailbox) and their sequence steps.

A campaign is nod's own: nothing outside the database says it may exist. Callers commit. Audit and
logs carry ids and counts.
"""

import logging
from dataclasses import dataclass, field
from datetime import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nod.constants import FIRST_STEP
from nod.db.models import (
    Campaign,
    Contact,
    Lead,
    LeadImport,
    Mailbox,
    Message,
    Sequence,
    SequenceStep,
)
from nod.db.models.campaigns import CAMPAIGN_STATUSES, LANGUAGES, VARIANTS
from nod.domain import audit, operator

log = logging.getLogger("nod.campaigns")

LAST_STEP = 5
ACTIVE = "active"
PAUSED = "paused"
MAX_STEPS = (LAST_STEP - FIRST_STEP + 1) * len(VARIANTS)


class StepsInUse(ValueError):
    """A step that messages already use cannot be removed."""


@dataclass(frozen=True)
class CampaignInput:
    name: str
    segment: str | None
    mailbox_id: int
    # The set of standing notes (lessons) it writes by; the name when left empty.
    playbook: str | None = None
    window_start: time = time(7, 0)
    window_end: time = time(19, 0)
    weekdays: tuple[int, ...] = (1, 2, 3, 4, 5)
    default_timezone: str = field(default_factory=operator.timezone_name)
    daily_limit: int = 25
    target_title: str | None = None
    signature: str | None = None
    language: str = "en"
    offer: str | None = None
    proof: str | None = None


@dataclass(frozen=True)
class StepInput:
    step: int
    variant: str
    wait_days: int
    instructions: str


@dataclass(frozen=True)
class ScheduleInput:
    """What can change on a campaign once created: when and how much it sends."""

    window_start: time
    window_end: time
    weekdays: tuple[int, ...]
    default_timezone: str
    daily_limit: int


class CampaignInUse(ValueError):
    """A campaign with contacts or emails is paused, never deleted: its history stays."""


class CampaignHasEmails(ValueError):
    """Who sends and in what voice is fixed once a campaign has emails that were not discarded."""


IDENTITY_FIELDS = ("mailbox_id", "segment", "target_title", "signature", "language")
# What the campaign says about the sender to the drafter: it can change at any time, and the
# next email written follows it.
WRITING_FIELDS = ("offer", "proof")
HAS_EMAILS = (
    "This campaign already has emails. Its mailbox, language, signature, target role and segment"
    " change only while it has none: discard them first, or create a new campaign."
)


def _apply_identity(db: Session, campaign: Campaign, identity: dict[str, object]) -> list[str]:
    """Write the identity fields that really change; the names of those fields."""
    changed = [name for name, value in identity.items() if getattr(campaign, name) != value]
    if not changed:
        return []
    if "mailbox_id" in changed and db.get(Mailbox, identity["mailbox_id"]) is None:
        raise ValueError("Unknown mailbox.")
    if "language" in changed and identity["language"] not in LANGUAGES:
        raise ValueError("The language must be en or es.")
    written = db.scalar(
        select(Message.id)
        .where(Message.campaign_id == campaign.id, Message.status != "discarded")
        .limit(1)
    )
    if written is not None:
        raise CampaignHasEmails(HAS_EMAILS)
    for name in changed:
        setattr(campaign, name, identity[name])
    return changed


def update_schedule(
    db: Session,
    campaign_id: int,
    data: ScheduleInput,
    *,
    actor: str,
    identity: dict[str, object] | None = None,
    writing: dict[str, str | None] | None = None,
) -> Campaign:
    """When and how much a campaign sends; with `identity`, also who sends it and in what voice
    (the fields of IDENTITY_FIELDS that were given), while it has no emails; with
    `writing`, what it offers and its proof (WRITING_FIELDS), at any time."""
    campaign = _locked_campaign(db, campaign_id)
    _validate_schedule(data)
    unknown = set(identity or {}) - set(IDENTITY_FIELDS)
    if unknown:
        raise ValueError(f"These fields cannot be changed: {', '.join(sorted(unknown))}.")
    unknown = set(writing or {}) - set(WRITING_FIELDS)
    if unknown:
        raise ValueError(f"These fields cannot be changed: {', '.join(sorted(unknown))}.")
    changed = _apply_identity(db, campaign, identity or {})
    for name, value in (writing or {}).items():
        if getattr(campaign, name) != value:
            setattr(campaign, name, value)
            changed.append(name)
    campaign.window_start = data.window_start
    campaign.window_end = data.window_end
    campaign.weekdays = sorted(data.weekdays)
    campaign.default_timezone = data.default_timezone
    campaign.daily_limit = data.daily_limit
    audit.record(
        db,
        actor=actor,
        action="campaign.schedule",
        entity="campaign",
        entity_id=campaign.id,
        details={
            "campaign_id": campaign.id,
            "daily_limit": data.daily_limit,
            "changed": changed,
        },
    )
    db.flush()
    return campaign


def delete_campaign(db: Session, campaign_id: int, *, actor: str) -> None:
    """Undo a campaign created by mistake; one that reached anyone is paused instead."""
    campaign = _locked_campaign(db, campaign_id)
    used = db.scalar(select(Contact.id).where(Contact.campaign_id == campaign.id).limit(1))
    used = used or db.scalar(select(Message.id).where(Message.campaign_id == campaign.id).limit(1))
    used = used or db.scalar(select(Lead.id).where(Lead.campaign_id == campaign.id).limit(1))
    used = used or db.scalar(
        select(LeadImport.id).where(LeadImport.campaign_id == campaign.id).limit(1)
    )
    if used is not None:
        raise CampaignInUse(
            "This campaign already has leads, contacts or emails: pause it instead."
        )
    for sequence in db.scalars(select(Sequence).where(Sequence.campaign_id == campaign.id)):
        for step in db.scalars(select(SequenceStep).where(SequenceStep.sequence_id == sequence.id)):
            db.delete(step)
        db.flush()
        db.delete(sequence)
    db.flush()
    db.delete(campaign)
    audit.record(
        db,
        actor=actor,
        action="campaign.deleted",
        entity="campaign",
        entity_id=campaign_id,
        details={"campaign_id": campaign_id},
    )
    db.flush()
    log.info("campaign deleted campaign_id=%d", campaign_id)


NAME_TAKEN = "A campaign with that name already exists."


def _validate_schedule(data: CampaignInput | ScheduleInput) -> None:
    if not data.window_start < data.window_end:
        raise ValueError("The sending window must end after it starts.")
    days = set(data.weekdays)
    if not days or not days <= set(range(1, 8)) or len(days) != len(data.weekdays):
        raise ValueError("Pick one or more distinct weekdays, 1 (Monday) to 7 (Sunday).")
    if data.daily_limit < 1:
        raise ValueError("The daily limit must be at least 1.")
    try:
        ZoneInfo(data.default_timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Unknown default time zone.") from exc


def _validate(data: CampaignInput) -> None:
    _validate_schedule(data)
    if data.language not in LANGUAGES:
        raise ValueError("The language must be en or es.")


def create_campaign(db: Session, data: CampaignInput, *, actor: str) -> Campaign:
    """An active campaign with an empty sequence; with no steps nothing is drafted yet."""
    name = data.name.strip()
    if not name:
        raise ValueError("A campaign needs a name.")
    # Postgres lowers both sides, as the unique index uq_campaigns_name does; Python's lower()
    # disagrees with it on some letters.
    if db.scalar(select(Campaign.id).where(func.lower(Campaign.name) == func.lower(name))):
        raise ValueError(NAME_TAKEN)
    if db.get(Mailbox, data.mailbox_id) is None:
        raise ValueError("Unknown mailbox.")
    _validate(data)
    campaign = Campaign(
        name=name,
        playbook=(data.playbook or "").strip() or name,
        segment=data.segment,
        mailbox_id=data.mailbox_id,
        window_start=data.window_start,
        window_end=data.window_end,
        weekdays=sorted(data.weekdays),
        default_timezone=data.default_timezone,
        daily_limit=data.daily_limit,
        target_title=data.target_title,
        signature=data.signature,
        offer=data.offer,
        proof=data.proof,
        language=data.language,
        status=ACTIVE,
    )
    db.add(campaign)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError as exc:  # two creates of one name raced past the check
        if "uq_campaigns_name" not in str(exc.orig):
            raise
        raise ValueError(NAME_TAKEN) from exc
    db.add(Sequence(campaign_id=campaign.id, name=name))
    audit.record(
        db,
        actor=actor,
        action="campaign.created",
        entity="campaign",
        entity_id=campaign.id,
        details={"campaign_id": campaign.id, "mailbox_id": campaign.mailbox_id},
    )
    db.flush()
    log.info("campaign created campaign_id=%d", campaign.id)
    return campaign


def list_campaigns(db: Session) -> list[Campaign]:
    return list(db.scalars(select(Campaign).order_by(Campaign.id)))


def _locked_campaign(db: Session, campaign_id: int) -> Campaign:
    campaign = db.scalars(
        select(Campaign).where(Campaign.id == campaign_id).with_for_update()
    ).one_or_none()
    if campaign is None:
        raise LookupError("Unknown campaign.")
    return campaign


def set_campaign_state(db: Session, campaign_id: int, status: str, *, actor: str) -> Campaign:
    if status not in CAMPAIGN_STATUSES:
        raise ValueError(f"unknown campaign status {status!r}")
    campaign = _locked_campaign(db, campaign_id)
    previous = campaign.status
    campaign.status = status
    audit.record(
        db,
        actor=actor,
        action="campaign.state",
        entity="campaign",
        entity_id=campaign.id,
        details={"campaign_id": campaign.id, "from": previous, "to": status},
    )
    return campaign


def list_steps(db: Session, campaign_id: int) -> list[SequenceStep]:
    if db.get(Campaign, campaign_id) is None:
        raise LookupError("Unknown campaign.")
    return list(
        db.scalars(
            select(SequenceStep)
            .join(Sequence, Sequence.id == SequenceStep.sequence_id)
            .where(Sequence.campaign_id == campaign_id)
            .order_by(SequenceStep.step, SequenceStep.variant)
        )
    )


def _validate_steps(steps: list[StepInput]) -> dict[tuple[int, str], StepInput]:
    wanted: dict[tuple[int, str], StepInput] = {}
    for step in steps:
        if not FIRST_STEP <= step.step <= LAST_STEP:
            raise ValueError(f"A step number must be {FIRST_STEP} to {LAST_STEP}.")
        if step.variant not in VARIANTS:
            raise ValueError("A step variant must be A, B or C.")
        if step.wait_days < 0:
            raise ValueError("The wait in days cannot be negative.")
        if not step.instructions.strip():
            raise ValueError("Every step needs instructions.")
        key = (step.step, step.variant)
        if key in wanted:
            raise ValueError(f"Step {step.step} variant {step.variant} appears twice.")
        wanted[key] = step
    return wanted


def replace_steps(
    db: Session, campaign_id: int, steps: list[StepInput], *, actor: str
) -> list[SequenceStep]:
    """Make the sequence exactly `steps`; a step that messages use can be changed, not removed."""
    wanted = _validate_steps(steps)
    campaign = _locked_campaign(db, campaign_id)
    sequence = db.scalars(select(Sequence).where(Sequence.campaign_id == campaign.id)).first()
    if sequence is None:
        sequence = Sequence(campaign_id=campaign.id, name=campaign.name)
        db.add(sequence)
        db.flush()
    current = {
        (step.step, step.variant): step
        for step in db.scalars(select(SequenceStep).where(SequenceStep.sequence_id == sequence.id))
    }
    removed = [step for key, step in current.items() if key not in wanted]
    if removed:
        used = db.scalars(
            select(Message.step_number)
            .where(Message.step_id.in_([step.id for step in removed]))
            .distinct()
            .order_by(Message.step_number)
        ).all()
        if used:
            numbers = ", ".join(str(number) for number in used)
            raise StepsInUse(f"Emails already use step {numbers}; it cannot be removed.")
        for step in removed:
            db.delete(step)
        db.flush()
    for key, step in wanted.items():
        row = current.get(key)
        if row is None:
            db.add(
                SequenceStep(
                    sequence_id=sequence.id,
                    step=step.step,
                    variant=step.variant,
                    wait_days=step.wait_days,
                    instructions=step.instructions,
                )
            )
        else:
            row.wait_days = step.wait_days
            row.instructions = step.instructions
    audit.record(
        db,
        actor=actor,
        action="campaign.sequence",
        entity="campaign",
        entity_id=campaign.id,
        details={"campaign_id": campaign.id, "step_count": len(wanted)},
    )
    db.flush()
    return list_steps(db, campaign.id)

"""Send autonomy levels. Callers commit; every function locks the live row.

A level starts in `with_approval`: the owner approves every email. After
CLEAN_APPROVALS_FOR_AUTONOMOUS approvals in a row with no correction the system only PROPOSES
`autonomous`; promote() is the owner's confirm.
Any grave error demotes back at once, resets the count and returns the auto-approved, unsent
messages to review. A frozen level neither proposes nor promotes.

Each action has its own row history and its own count of 50: `send_email` for cold mail and
`reply_email` for the agent's answers to a reply. A message's `kind` says which one it counts
on (`action_for_kind`).
"""

from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from nod.db.models.autonomy import ACTIONS, Autonomy
from nod.db.models.messages import Message
from nod.db.models.sending import Mailbox
from nod.domain import audit

CLEAN_APPROVALS_FOR_AUTONOMOUS = 50
SEND_ACTION = "send_email"
REPLY_ACTION = "reply_email"
ACTION_BY_KIND = {"cold": SEND_ACTION, "reply": REPLY_ACTION}
KIND_BY_ACTION = {action: kind for kind, action in ACTION_BY_KIND.items()}
# A mailbox paused with one of these reasons is unhealthy: nothing is promoted while it lasts.
PROMOTION_BLOCKING_PAUSES = ("send_errors", "bounces")
LEVEL_WITH_APPROVAL = "with_approval"
LEVEL_AUTONOMOUS = "autonomous"
CHANGE_PROMOTED = "promoted"
POSTPONE_DAYS = 7  # a postponed `autonomous` proposal stays quiet this long
LOCK_RETRIES = 3


class DemotionCause(StrEnum):
    OWNER_CORRECTED_AUTO = "owner_corrected_auto"
    OWNER_DISCARDED_AUTO = "owner_discarded_auto"
    OWNER_CORRECTED_AUTO_REPLY = "owner_corrected_auto_reply"
    OWNER_DISCARDED_AUTO_REPLY = "owner_discarded_auto_reply"  # 26 chars; change_reason holds 32
    BOUNCES_OVER_3 = "bounces_over_3"
    SPAM_COMPLAINT = "spam_complaint"
    OPT_OUT_OF_SUPPRESSED = "suppressed_unsubscribed"
    REPEATED_SEND_ERRORS = "send_errors"
    MANUAL = "manual"
    REPAIR = "repair"


class PromotionRefused(ValueError):
    pass


class ProposalNotPending(ValueError):
    pass


def _latest(db: Session, action: str, *, lock: bool) -> Autonomy | None:
    query = select(Autonomy).where(Autonomy.action == action).order_by(Autonomy.id.desc()).limit(1)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalars(query).first()


def current(db: Session, action: str, *, lock: bool = False) -> Autonomy:
    """The live row of an action: the highest id. With `lock`, it is held FOR UPDATE."""
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    row = _latest(db, action, lock=lock)
    if row is not None and lock:
        for _ in range(LOCK_RETRIES):
            # A level change committed while we waited leaves us holding a superseded row.
            newest_id = db.scalar(select(func.max(Autonomy.id)).where(Autonomy.action == action))
            if newest_id == row.id:
                break
            row = _latest(db, action, lock=True)
    if row is None:
        raise RuntimeError(f"autonomy row missing for {action} - run `nod migrate`")
    return row


def action_for_kind(kind: str) -> str:
    """The action a message of this `kind` counts on and is gated by."""
    return ACTION_BY_KIND[kind]


def requires_owner(db: Session, action: str) -> bool:
    return current(db, action).level == LEVEL_WITH_APPROVAL


def _reset_count(row: Autonomy) -> None:
    row.clean_approvals = 0
    row.proposed_at = None
    row.proposal_snoozed_at = None  # a correction starts everything over


def _new_level(
    db: Session, previous: Autonomy, level: str, *, reason: str, actor: str, now: datetime
) -> Autonomy:
    row = Autonomy(
        action=previous.action,
        level=level,
        clean_approvals=0,
        proposed_at=None,
        frozen=previous.frozen,
        since=now,
        change_reason=reason,
        changed_by=actor,
    )
    db.add(row)
    db.flush()
    return row


def _may_propose(row: Autonomy, now: datetime) -> bool:
    if row.frozen or row.proposed_at is not None:
        return False
    postponed = row.proposal_snoozed_at
    return postponed is None or now >= postponed + timedelta(days=POSTPONE_DAYS)


def record_owner_approval(
    db: Session, *, action: str, corrected: bool, actor: str, now: datetime
) -> Autonomy:
    """Count one approval by the owner; at the threshold it proposes `autonomous` only."""
    row = current(db, action, lock=True)
    if row.level != LEVEL_WITH_APPROVAL:
        return row
    if corrected:
        _reset_count(row)
    else:
        row.clean_approvals += 1
    reached = row.clean_approvals >= CLEAN_APPROVALS_FOR_AUTONOMOUS
    if reached and _may_propose(row, now):
        row.proposed_at = now
        audit.record(
            db,
            actor=actor,
            action="autonomy.proposed",
            entity="autonomy",
            entity_id=row.id,
            details={"action": row.action, "clean_approvals": row.clean_approvals},
        )
    db.flush()
    return row


def undo_owner_approval(db: Session, *, action: str) -> Autonomy:
    """The owner took an approval back: it no longer counts toward the clean streak.

    A corrected approval already reset the streak, so there is nothing to take off then.
    """
    row = current(db, action, lock=True)
    if row.level == LEVEL_WITH_APPROVAL and row.clean_approvals > 0:
        row.clean_approvals -= 1
        db.flush()
    return row


def record_correction(db: Session, *, action: str, actor: str, now: datetime) -> Autonomy:
    """The owner redid or discarded a draft: the clean streak starts over."""
    row = current(db, action, lock=True)
    _reset_count(row)
    audit.record(
        db,
        actor=actor,
        action="autonomy.correction",
        entity="autonomy",
        entity_id=row.id,
        details={"action": row.action},
    )
    db.flush()
    return row


def _a_mailbox_is_unhealthy(db: Session) -> bool:
    """Whether a mailbox is paused for send errors or bounces."""
    paused = db.scalars(select(Mailbox.pause_reason).where(Mailbox.send_status != "ok"))
    return any(code in (reason or "") for reason in paused for code in PROMOTION_BLOCKING_PAUSES)


def promote(db: Session, action: str, *, actor: str, now: datetime) -> Autonomy:
    row = current(db, action, lock=True)
    if row.level != LEVEL_WITH_APPROVAL:
        raise PromotionRefused("already at the highest level")
    if row.frozen:
        raise PromotionRefused("the level is frozen")
    if row.clean_approvals < CLEAN_APPROVALS_FOR_AUTONOMOUS:
        raise PromotionRefused("not enough clean approvals")
    if _a_mailbox_is_unhealthy(db):
        raise PromotionRefused("mailbox_paused")
    promoted = _new_level(db, row, LEVEL_AUTONOMOUS, reason=CHANGE_PROMOTED, actor=actor, now=now)
    audit.record(
        db,
        actor=actor,
        action="autonomy.promoted",
        entity="autonomy",
        entity_id=promoted.id,
        details={"action": action, "clean_approvals": row.clean_approvals},
    )
    return promoted


def postpone_proposal(db: Session, action: str, *, actor: str, now: datetime) -> Autonomy:
    """The owner put the `autonomous` proposal off: quiet for POSTPONE_DAYS; the count goes on."""
    row = current(db, action, lock=True)
    if row.proposed_at is None:
        raise ProposalNotPending("no proposal is pending")
    row.proposed_at = None
    row.proposal_snoozed_at = now
    audit.record(
        db,
        actor=actor,
        action="autonomy.postponed",
        entity="autonomy",
        entity_id=row.id,
        details={"action": action},
    )
    db.flush()
    return row


def _return_auto_messages_to_review(db: Session, action: str) -> int:
    """Back to review what the action approved on its own and has not sent yet."""
    result = db.execute(
        update(Message)
        .where(
            Message.kind == KIND_BY_ACTION[action],
            Message.approved_by == "auto",
            Message.status.in_(("approved", "scheduled")),
        )
        .values(
            status="in_review",
            approved_by=None,
            approved_at=None,
            approved_hash=None,
            scheduled_for=None,
            message_id_smtp=None,
        )
    )
    return result.rowcount


def demote(
    db: Session, action: str, cause: DemotionCause, *, actor: str, now: datetime
) -> Autonomy:
    row = current(db, action, lock=True)
    if row.level == LEVEL_WITH_APPROVAL:
        _reset_count(row)
        demoted = row
    else:
        demoted = _new_level(
            db, row, LEVEL_WITH_APPROVAL, reason=str(cause.value), actor=actor, now=now
        )
    returned = _return_auto_messages_to_review(db, action) if action in KIND_BY_ACTION else 0
    audit.record(
        db,
        actor=actor,
        action="autonomy.demoted",
        entity="autonomy",
        entity_id=demoted.id,
        details={"action": action, "cause": cause.value, "returned": returned},
    )
    db.flush()
    return demoted


def demote_both(db: Session, cause: DemotionCause, *, actor: str, now: datetime) -> list[Autonomy]:
    """The automatic causes (bounces, complaint, send errors, opt-out of a suppressed recipient,
    repair) drop the cold send AND the agent's answers, each with its own audit row.

    Always in the same order (send, then reply) so two callers never wait on each other's lock.
    A level already at `with_approval` only has its count reset.
    """
    return [
        demote(db, action, cause, actor=actor, now=now) for action in (SEND_ACTION, REPLY_ACTION)
    ]


def set_frozen(db: Session, action: str, frozen: bool, *, actor: str, now: datetime) -> Autonomy:
    row = current(db, action, lock=True)
    if row.frozen == frozen:
        return row
    row.frozen = frozen
    audit.record(
        db,
        actor=actor,
        action="autonomy.frozen" if frozen else "autonomy.unfrozen",
        entity="autonomy",
        entity_id=row.id,
        details={"action": action},
    )
    db.flush()
    return row


def history(db: Session, action: str) -> list[Autonomy]:
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    return list(db.scalars(select(Autonomy).where(Autonomy.action == action).order_by(Autonomy.id)))

from datetime import timedelta
from uuid import uuid4

import pytest
from fixtures.pipeline import (
    make_campaign,
    make_contact,
    make_footer,
    make_mailbox,
    make_message,
)
from sqlalchemy import select

from nod.db.models import AuditEvent
from nod.domain import autonomy
from nod.domain.autonomy import CLEAN_APPROVALS_FOR_AUTONOMOUS, DemotionCause, PromotionRefused

SEND = "send_email"
CLASSIFY = "classify_reply"
REPLY = "reply_email"


def approve(db, clock, times: int, *, corrected: bool = False) -> None:
    for _ in range(times):
        autonomy.record_owner_approval(
            db, action=autonomy.SEND_ACTION, corrected=corrected, actor="owner", now=clock.now()
        )


def events(db, action: str) -> list[AuditEvent]:
    return list(db.scalars(select(AuditEvent).where(AuditEvent.action == action)))


def test_49_clean_approvals_do_not_propose_autonomous(db, frozen_clock) -> None:
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS - 1)
    row = autonomy.current(db, SEND)
    assert row.clean_approvals == 49
    assert row.proposed_at is None
    assert row.level == "with_approval"
    assert events(db, "autonomy.proposed") == []


def test_50_clean_approvals_propose_autonomous_but_do_not_promote(db, frozen_clock) -> None:
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS)
    row = autonomy.current(db, SEND)
    assert row.clean_approvals == 50
    assert row.proposed_at == frozen_clock.now()
    assert row.level == "with_approval"
    assert autonomy.requires_owner(db, SEND) is True
    [event] = events(db, "autonomy.proposed")
    assert event.details == {"action": SEND, "clean_approvals": 50}


def test_the_count_keeps_growing_past_50_without_a_second_proposal(db, frozen_clock) -> None:
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS)
    proposed_at = frozen_clock.now()
    frozen_clock.advance(timedelta(hours=1))
    approve(db, frozen_clock, 2)
    row = autonomy.current(db, SEND)
    assert row.clean_approvals == 52
    assert row.proposed_at == proposed_at
    assert len(events(db, "autonomy.proposed")) == 1


def test_one_corrected_approval_resets_the_count(db, frozen_clock) -> None:
    approve(db, frozen_clock, 49)
    approve(db, frozen_clock, 1, corrected=True)
    row = autonomy.current(db, SEND)
    assert row.clean_approvals == 0
    assert row.proposed_at is None
    approve(db, frozen_clock, 49)
    row = autonomy.current(db, SEND)
    assert row.clean_approvals == 49
    assert row.proposed_at is None


def test_a_correction_after_the_proposal_withdraws_it(db, frozen_clock) -> None:
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS)
    approve(db, frozen_clock, 1, corrected=True)
    row = autonomy.current(db, SEND)
    assert (row.clean_approvals, row.proposed_at) == (0, None)
    with pytest.raises(PromotionRefused):
        autonomy.promote(db, SEND, actor="owner", now=frozen_clock.now())


def test_redo_or_discard_by_owner_resets_the_count(db, frozen_clock) -> None:
    approve(db, frozen_clock, 30)
    autonomy.record_correction(
        db, action=autonomy.SEND_ACTION, actor="owner", now=frozen_clock.now()
    )
    assert autonomy.current(db, SEND).clean_approvals == 0
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS)
    assert autonomy.current(db, SEND).proposed_at is not None
    autonomy.record_correction(
        db, action=autonomy.SEND_ACTION, actor="owner", now=frozen_clock.now()
    )
    row = autonomy.current(db, SEND)
    assert (row.clean_approvals, row.proposed_at) == (0, None)
    assert len(events(db, "autonomy.correction")) == 2


def test_promote_needs_the_proposal(db, frozen_clock) -> None:
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS - 1)
    with pytest.raises(PromotionRefused):
        autonomy.promote(db, SEND, actor="owner", now=frozen_clock.now())
    assert autonomy.current(db, SEND).level == "with_approval"
    approve(db, frozen_clock, 1)
    promoted = autonomy.promote(db, SEND, actor="owner", now=frozen_clock.now())
    assert promoted.level == "autonomous"
    assert promoted.clean_approvals == 0
    assert promoted.proposed_at is None
    assert promoted.changed_by == "owner"
    assert promoted.since == frozen_clock.now()
    assert autonomy.requires_owner(db, SEND) is False
    [event] = events(db, "autonomy.promoted")
    assert event.details == {"action": SEND, "clean_approvals": 50}


def test_an_action_already_autonomous_cannot_be_promoted(db, frozen_clock) -> None:
    with pytest.raises(PromotionRefused):
        autonomy.promote(db, CLASSIFY, actor="owner", now=frozen_clock.now())


@pytest.mark.parametrize("cause", list(DemotionCause))
def test_every_demotion_cause_returns_to_with_approval_and_zero(db, frozen_clock, cause) -> None:
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS)
    autonomy.promote(db, SEND, actor="owner", now=frozen_clock.now())
    demoted = autonomy.demote(db, SEND, cause, actor="system", now=frozen_clock.now())
    assert demoted.level == "with_approval"
    assert demoted.clean_approvals == 0
    assert demoted.proposed_at is None
    assert demoted.change_reason == cause.value
    assert demoted.changed_by == "system"
    assert autonomy.requires_owner(db, SEND) is True
    [event] = events(db, "autonomy.demoted")
    assert event.details == {"action": SEND, "cause": cause.value, "returned": 0}


def test_demoting_a_level_already_with_approval_just_zeroes_the_count(db, frozen_clock) -> None:
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS)
    before = autonomy.current(db, SEND)
    demoted = autonomy.demote(
        db, SEND, DemotionCause.SPAM_COMPLAINT, actor="system", now=frozen_clock.now()
    )
    assert demoted.id == before.id
    assert (demoted.clean_approvals, demoted.proposed_at) == (0, None)
    assert len(autonomy.history(db, SEND)) == 1
    assert len(events(db, "autonomy.demoted")) == 1


def test_demotion_returns_unsent_auto_messages_to_review(db, frozen_clock) -> None:
    footer = make_footer(db)
    campaign = make_campaign(db, mailbox=make_mailbox(db))

    def message(approver: str, status: str = "approved", **later_fields):
        contact = make_contact(
            db, campaign=campaign, email=f"{uuid4().hex[:8]}@brandco.example.com"
        )
        row = make_message(db, contact=contact, footer=footer, approved_by=approver)
        # The factory builds approved rows; scheduling and sending come after, as in the flow.
        for field, value in {"status": status, **later_fields}.items():
            setattr(row, field, value)
        db.flush()
        return row

    later = frozen_clock.now()
    scheduled_auto = message("auto", "scheduled", scheduled_for=later)
    approved_auto = message("auto")
    scheduled_owner = message("owner", "scheduled", scheduled_for=later)
    sent_auto = message("auto", "sent", sent_at=later)

    autonomy.demote(db, SEND, DemotionCause.BOUNCES_OVER_3, actor="system", now=later)
    db.refresh(scheduled_auto)
    db.refresh(approved_auto)
    db.refresh(scheduled_owner)
    db.refresh(sent_auto)

    for returned in (scheduled_auto, approved_auto):
        assert returned.status == "in_review"
        assert returned.approved_by is None
        assert returned.approved_at is None
        assert returned.approved_hash is None
        assert returned.scheduled_for is None
        assert returned.message_id_smtp is None
    assert scheduled_owner.status == "scheduled"
    assert scheduled_owner.approved_by == "owner"
    assert scheduled_owner.scheduled_for == later
    assert scheduled_owner.message_id_smtp is not None
    assert sent_auto.status == "sent"
    assert sent_auto.approved_by == "auto"
    [event] = events(db, "autonomy.demoted")
    assert event.details == {"action": SEND, "cause": "bounces_over_3", "returned": 2}


def test_a_frozen_level_neither_proposes_nor_promotes(db, frozen_clock) -> None:
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS - 1)
    autonomy.set_frozen(db, SEND, True, actor="owner", now=frozen_clock.now())
    approve(db, frozen_clock, 5)
    row = autonomy.current(db, SEND)
    assert row.frozen is True
    assert row.clean_approvals == 54
    assert row.proposed_at is None
    with pytest.raises(PromotionRefused):
        autonomy.promote(db, SEND, actor="owner", now=frozen_clock.now())
    autonomy.set_frozen(db, SEND, False, actor="owner", now=frozen_clock.now())
    approve(db, frozen_clock, 1)
    assert autonomy.current(db, SEND).proposed_at == frozen_clock.now()
    assert autonomy.promote(db, SEND, actor="owner", now=frozen_clock.now()).level == "autonomous"
    assert len(events(db, "autonomy.frozen")) == 1
    assert len(events(db, "autonomy.unfrozen")) == 1


def test_a_frozen_flag_survives_a_level_change(db, frozen_clock) -> None:
    autonomy.set_frozen(db, CLASSIFY, True, actor="owner", now=frozen_clock.now())
    demoted = autonomy.demote(
        db, CLASSIFY, DemotionCause.MANUAL, actor="owner", now=frozen_clock.now()
    )
    assert demoted.level == "with_approval"
    assert demoted.frozen is True


def test_classify_reply_starts_autonomous(db) -> None:
    assert autonomy.current(db, CLASSIFY).level == "autonomous"
    assert autonomy.current(db, SEND).level == "with_approval"


def test_an_unknown_action_is_refused(db, frozen_clock) -> None:
    with pytest.raises(ValueError):
        autonomy.current(db, "send_all")
    with pytest.raises(ValueError):
        autonomy.history(db, "send_all")


def test_history_keeps_every_change(db, frozen_clock) -> None:
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS)
    autonomy.promote(db, SEND, actor="owner", now=frozen_clock.now())
    autonomy.demote(db, SEND, DemotionCause.MANUAL, actor="owner", now=frozen_clock.now())
    rows = autonomy.history(db, SEND)
    assert [row.level for row in rows] == ["with_approval", "autonomous", "with_approval"]
    assert [row.id for row in rows] == sorted(row.id for row in rows)
    assert autonomy.current(db, SEND) is rows[-1]


# --- Nothing is promoted while a mailbox is unhealthy ---------------------------------


def paused_mailbox(db, reason: str, status: str = "paused"):
    mailbox = make_mailbox(db)
    mailbox.send_status = status
    mailbox.pause_reason = reason
    db.flush()
    return mailbox


@pytest.mark.parametrize("action", [SEND, REPLY])
@pytest.mark.parametrize(
    "reason", ["send_errors", "bounces", "spam_complaint; send_errors", "bounces; spam_complaint"]
)
def test_promote_refuses_while_a_mailbox_is_paused(db, frozen_clock, action, reason) -> None:
    for _ in range(CLEAN_APPROVALS_FOR_AUTONOMOUS):
        autonomy.record_owner_approval(
            db, action=action, corrected=False, actor="owner", now=frozen_clock.now()
        )
    mailbox = paused_mailbox(db, reason)

    with pytest.raises(PromotionRefused, match="mailbox_paused"):
        autonomy.promote(db, action, actor="owner", now=frozen_clock.now())
    assert autonomy.current(db, action).level == "with_approval"

    mailbox.send_status, mailbox.pause_reason = "ok", None  # the owner resumed it
    assert autonomy.promote(db, action, actor="owner", now=frozen_clock.now()).level == "autonomous"


@pytest.mark.parametrize(
    ("status", "reason"), [("paused", "spam_complaint"), ("paused", None), ("ok", "send_errors")]
)
def test_other_pauses_and_a_mailbox_that_is_ok_do_not_block_promotion(
    db, frozen_clock, status, reason
) -> None:
    for _ in range(CLEAN_APPROVALS_FOR_AUTONOMOUS):
        autonomy.record_owner_approval(
            db, action=SEND, corrected=False, actor="owner", now=frozen_clock.now()
        )
    paused_mailbox(db, reason, status)

    assert autonomy.promote(db, SEND, actor="owner", now=frozen_clock.now()).level == "autonomous"


def test_the_reply_action_starts_with_approval_and_has_its_own_history(db, frozen_clock) -> None:
    assert autonomy.current(db, REPLY).level == "with_approval"
    assert autonomy.requires_owner(db, REPLY) is True
    assert [row.action for row in autonomy.history(db, REPLY)] == [REPLY]
    assert autonomy.action_for_kind("reply") == REPLY
    assert autonomy.action_for_kind("cold") == SEND


def test_a_cause_for_a_correction_of_an_auto_reply_exists() -> None:
    assert DemotionCause.OWNER_CORRECTED_AUTO_REPLY.value == "owner_corrected_auto_reply"


def test_a_cause_for_a_discarded_auto_reply_exists_and_fits_the_column() -> None:
    value = DemotionCause.OWNER_DISCARDED_AUTO_REPLY.value
    assert value == "owner_discarded_auto_reply"
    assert len(value) <= 32  # outreach.autonomy.change_reason is varchar(32)


def test_postpone_proposal_silences_it_for_seven_days_and_keeps_the_count(db, frozen_clock) -> None:
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS)
    start = frozen_clock.now()

    row = autonomy.postpone_proposal(db, SEND, actor="owner:U1", now=start)

    assert (row.proposed_at, row.proposal_snoozed_at) == (None, start)
    assert row.clean_approvals == CLEAN_APPROVALS_FOR_AUTONOMOUS
    [event] = events(db, "autonomy.postponed")
    assert (event.actor, event.details) == ("owner:U1", {"action": SEND})
    assert autonomy.POSTPONE_DAYS == 7
    autonomy.record_owner_approval(
        db, action=SEND, corrected=False, actor="owner", now=start + timedelta(days=7, seconds=-1)
    )
    assert autonomy.current(db, SEND).proposed_at is None
    autonomy.record_owner_approval(
        db, action=SEND, corrected=False, actor="owner", now=start + timedelta(days=7)
    )
    assert autonomy.current(db, SEND).proposed_at == start + timedelta(days=7)


def test_postponing_without_a_pending_proposal_raises(db, frozen_clock) -> None:
    approve(db, frozen_clock, 3)
    with pytest.raises(autonomy.ProposalNotPending):
        autonomy.postpone_proposal(db, SEND, actor="owner:U1", now=frozen_clock.now())
    assert events(db, "autonomy.postponed") == []


def test_a_correction_clears_a_postponement(db, frozen_clock) -> None:
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS)
    autonomy.postpone_proposal(db, SEND, actor="owner:U1", now=frozen_clock.now())
    autonomy.record_correction(db, action=SEND, actor="owner", now=frozen_clock.now())
    row = autonomy.current(db, SEND)
    assert (row.clean_approvals, row.proposed_at, row.proposal_snoozed_at) == (
        0,
        None,
        None,
    )
    approve(db, frozen_clock, CLEAN_APPROVALS_FOR_AUTONOMOUS)  # same day: proposed at once
    assert autonomy.current(db, SEND).proposed_at == frozen_clock.now()

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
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
from sqlalchemy import select
from sqlalchemy.orm import Session

from nod.config import Settings
from nod.db.engine import make_session_factory
from nod.db.models import (
    AuditEvent,
    Campaign,
    Contact,
    Footer,
    Lesson,
    Mailbox,
    Message,
)
from nod.domain import autonomy
from nod.domain.drafting.compose_candidates import review_date
from nod.domain.legal.footer import footer_for_contact
from nod.domain.legal.suppression import suppress
from nod.domain.messages.hashing import content_hash
from nod.domain.review import (
    SAMPLE_SIZE,
    ApprovalRefused,
    HashMismatch,
    NotReviewable,
    approve,
    approve_auto,
    discard,
    edit,
    redo,
    review_queue,
    run_revision,
)
from nod.worker.jobs import JOB_NAMES, build_jobs

pytestmark = pytest.mark.usefixtures("us_only_policy")


NOW = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)  # Monday, 11:00 in Madrid
TODAY = review_date(NOW)
OLD_FOOTER = datetime(2026, 1, 1, tzinfo=UTC)
BANG_BODY = CLEAN_BODY.replace("Hi Ana,", "Hi Ana!")


@dataclass
class World:
    db: Session
    mailbox: Mailbox
    campaign: Campaign
    footer: Footer
    count: int = 0

    def message(
        self,
        *,
        step_number: int = 1,
        status: str = "draft",
        approved_by: str | None = None,
        **fields,
    ) -> Message:
        """A due message of a fresh contact, created today (it counts against today's caps)."""
        self.count += 1
        lead_id = make_lead(
            self.db,
            campaign=self.campaign,
            company=f"Brandco {self.count}",
            signal_url=f"https://jobs.example.com/{self.count}",
        ).id
        contact = make_contact(
            self.db,
            campaign=self.campaign,
            lead_id=lead_id,
            email=f"owner{self.count}@brandco{self.count}.example.com",
        )
        message = make_message(
            self.db,
            contact=contact,
            step_number=step_number,
            status=status,
            footer=self.footer,
            approved_by=approved_by,
        )
        message.expires_on = TODAY
        message.created_at = NOW
        for name, value in fields.items():
            setattr(message, name, value)
        self.db.flush()
        return message

    def contact_of(self, message: Message) -> Contact:
        return self.db.get(Contact, message.contact_id)


@pytest.fixture
def world(db, frozen_clock) -> World:
    frozen_clock.set(NOW)
    mailbox = make_mailbox(db)
    campaign = make_campaign(db, mailbox=mailbox)
    footer = make_footer(db)
    footer.effective_from = OLD_FOOTER
    db.flush()
    return World(db, mailbox, campaign, footer)


def go_autonomous(db: Session) -> None:
    for _ in range(autonomy.CLEAN_APPROVALS_FOR_AUTONOMOUS):
        autonomy.record_owner_approval(
            db, action=autonomy.SEND_ACTION, corrected=False, actor="owner", now=NOW
        )
    autonomy.promote(db, autonomy.SEND_ACTION, actor="owner", now=NOW)
    db.flush()


def level(db: Session) -> str:
    return autonomy.current(db, autonomy.SEND_ACTION).level


def clean_count(db: Session) -> int:
    return autonomy.current(db, autonomy.SEND_ACTION).clean_approvals


def approve_as_owner(db: Session, message: Message) -> Message:
    return approve(db, message.id, shown_hash=message.content_hash, actor="owner", now=NOW)


def audit_actions(db: Session) -> list[str]:
    return list(db.scalars(select(AuditEvent.action).order_by(AuditEvent.id)))


def test_without_owner_nothing_is_programmed(world) -> None:
    message = world.message()

    counts = run_revision(world.db, NOW)

    assert counts == {"to_review": 1, "auto_approved": 0, "sampled": 0}
    assert message.status == "in_review"
    assert message.scheduled_for is None
    assert message.approved_by is None
    assert message.approved_hash is None


def test_a_stale_hash_is_refused(world) -> None:
    message = world.message(status="in_review")
    stale = message.content_hash

    edit(
        world.db,
        message.id,
        subject=message.subject,
        body=CLEAN_BODY + "\nP.S. Sam",
        actor="owner",
        now=NOW,
        unsubscribe_base_url=BASE_URL,
    )

    with pytest.raises(HashMismatch):
        approve(world.db, message.id, shown_hash=stale, actor="owner", now=NOW)
    assert message.status == "in_review"
    assert message.scheduled_for is None
    assert clean_count(world.db) == 0


def test_editing_an_approved_message_voids_its_approval(world) -> None:
    message = world.message(status="in_review")
    approve_as_owner(world.db, message)
    assert message.status == "scheduled"
    old_hash = message.approved_hash

    edit(
        world.db,
        message.id,
        subject="A different subject",
        body=message.body,
        actor="owner",
        now=NOW,
        unsubscribe_base_url=BASE_URL,
    )

    assert message.status == "in_review"
    assert message.approved_hash is None
    assert message.approved_by is None
    assert message.approved_at is None
    assert message.scheduled_for is None
    assert message.message_id_smtp is None
    assert message.corrected is True
    assert message.content_hash != old_hash


def test_a_double_approve_is_one_approval(world) -> None:
    message = world.message(status="in_review")

    first = approve_as_owner(world.db, message)
    slot = first.scheduled_for
    second = approve_as_owner(world.db, message)

    assert second.id == first.id
    assert second.status == "scheduled"
    assert second.scheduled_for == slot
    assert clean_count(world.db) == 1
    assert audit_actions(world.db).count("message.approved") == 1


def test_approval_stamps_the_columns_the_sender_relies_on(world) -> None:
    message = world.message(status="in_review")

    approved = approve_as_owner(world.db, message)

    assert approved.approved_by == "owner"
    assert approved.approved_at == NOW
    assert approved.approved_hash == approved.content_hash
    assert approved.message_id_smtp.endswith(f"@{world.mailbox.domain}>")
    assert approved.message_id_smtp.startswith("<")
    assert approved.scheduled_for is not None


def test_approve_audits_ids_only(world) -> None:
    message = world.message(status="in_review")
    approve_as_owner(world.db, message)

    [event] = world.db.scalars(select(AuditEvent).where(AuditEvent.action == "message.approved"))

    assert event.details == {"message_id": message.id, "step_number": 1, "corrected": False}
    assert event.actor == "owner"


@pytest.mark.parametrize("level_name", ["with_approval", "autonomous"])
@pytest.mark.parametrize("kind", ["email", "domain"])
def test_approval_refuses_a_suppressed_address_or_domain(world, level_name, kind) -> None:
    if level_name == "autonomous":
        go_autonomous(world.db)
    message = world.message()
    contact = world.contact_of(message)
    value = contact.email if kind == "email" else contact.email.rpartition("@")[2]
    suppress(world.db, kind=kind, value=value, reason="unsubscribed", source="test", actor="system")

    if level_name == "autonomous":
        assert approve_auto(world.db, message, NOW) is False
        assert message.status == "in_review"
        assert message.approved_by is None
        assert message.scheduled_for is None
    else:
        message.status = "in_review"
        world.db.flush()

    with pytest.raises(ApprovalRefused) as refused:
        approve_as_owner(world.db, message)

    assert refused.value.reason == "suppressed"
    assert message.status == "discarded"
    assert message.reason == "suppressed"
    assert message.scheduled_for is None
    assert message.approved_by is None


def test_approval_refuses_a_recipient_on_an_eu_domain(world) -> None:
    message = world.message(status="in_review")
    world.contact_of(message).email = "ana@brandco.example.de"
    world.db.flush()

    with pytest.raises(ApprovalRefused) as refused:
        approve_as_owner(world.db, message)

    assert refused.value.reason == "eu_domain"
    assert (message.status, message.reason) == ("discarded", "eu_domain")


def test_a_draft_failing_the_validator_is_never_approved_auto(world) -> None:
    go_autonomous(world.db)
    # Drafted under older rules: it was stored clean, and now the stored text breaks one.
    message = world.message(body=BANG_BODY, problems=[])

    counts = run_revision(world.db, NOW)

    assert counts == {"to_review": 1, "auto_approved": 0, "sampled": 0}
    assert message.status == "in_review"
    assert message.approved_by is None
    assert message.scheduled_for is None
    assert "emoji_or_exclamation" in message.problems


def test_approve_auto_does_nothing_unless_the_level_is_autonomous(world) -> None:
    message = world.message()

    assert approve_auto(world.db, message, NOW) is False
    assert message.approved_by is None
    assert message.status != "scheduled"


def test_autonomous_revision_approves_valid_drafts_as_auto_and_samples_five(world) -> None:
    go_autonomous(world.db)
    messages = [world.message() for _ in range(7)]

    counts = run_revision(world.db, NOW)

    assert counts == {"to_review": 0, "auto_approved": 7, "sampled": SAMPLE_SIZE}
    assert SAMPLE_SIZE == 5
    assert all(m.approved_by == "auto" and m.status == "scheduled" for m in messages)
    assert all(m.approved_hash == m.content_hash and m.scheduled_for for m in messages)
    assert sum(m.sample for m in messages) == 5
    assert "message.auto_approved" in audit_actions(world.db)


def test_the_sample_is_the_same_on_a_rerun_of_the_same_day(world) -> None:
    go_autonomous(world.db)
    for _ in range(7):
        world.message()
    run_revision(world.db, NOW)
    sampled = {m.id for m in world.db.scalars(select(Message).where(Message.sample))}

    again = run_revision(world.db, NOW)

    assert again["sampled"] == 0
    assert {m.id for m in world.db.scalars(select(Message).where(Message.sample))} == sampled


def test_revision_leaves_alone_what_is_not_ready(world) -> None:
    flagged = world.message(problems=["price"])
    sent_back = world.message(redo_note="shorter")
    tomorrow = world.message(expires_on=TODAY + timedelta(days=1))

    counts = run_revision(world.db, NOW)

    assert counts == {"to_review": 0, "auto_approved": 0, "sampled": 0}
    assert {m.status for m in (flagged, sent_back, tomorrow)} == {"draft"}


def test_owner_can_approve_his_own_edit_even_if_it_breaks_a_style_rule(world) -> None:
    message = world.message(status="in_review")

    edited = edit(
        world.db,
        message.id,
        subject=message.subject,
        body=BANG_BODY,
        actor="owner",
        now=NOW,
        unsubscribe_base_url=BASE_URL,
    )
    assert "emoji_or_exclamation" in edited.problems
    assert edited.corrected is True

    approved = approve_as_owner(world.db, edited)

    assert approved.status == "scheduled"
    assert approved.approved_by == "owner"
    assert approved.corrected is True
    assert clean_count(world.db) == 0


def test_an_edit_rehashes_over_the_contacts_footer(world) -> None:
    message = world.message(status="in_review")

    edited = edit(
        world.db,
        message.id,
        subject="New subject",
        body=CLEAN_BODY,
        actor="owner",
        now=NOW,
        unsubscribe_base_url=BASE_URL,
    )

    contact = world.contact_of(message)
    footer_text = footer_for_contact(
        world.footer, token=contact.unsubscribe_token, base_url=BASE_URL
    )
    assert edited.content_hash == content_hash(
        "New subject", CLEAN_BODY, footer_text, world.mailbox.display_name
    )
    assert "message.edited" in audit_actions(world.db)


def test_the_same_text_is_not_an_edit(world) -> None:
    message = world.message(status="in_review")
    before = message.content_hash

    edit(
        world.db,
        message.id,
        subject=message.subject,
        body=message.body,
        actor="owner",
        now=NOW,
        unsubscribe_base_url=BASE_URL,
    )

    assert message.corrected is False
    assert message.content_hash == before
    assert "message.edited" not in audit_actions(world.db)


def test_a_sent_message_cannot_be_edited(world) -> None:
    message = world.message(status="approved", approved_by="owner")
    message.status = "sent"
    message.sent_at = NOW
    world.db.flush()

    with pytest.raises(NotReviewable) as refused:
        edit(
            world.db,
            message.id,
            subject="x",
            body="y",
            actor="owner",
            now=NOW,
            unsubscribe_base_url=BASE_URL,
        )

    assert refused.value.reason == "wrong_state"


@pytest.mark.parametrize("action", ["edit", "redo", "discard"])
def test_touching_an_auto_message_demotes(world, action) -> None:
    go_autonomous(world.db)
    message = world.message()
    run_revision(world.db, NOW)
    assert message.approved_by == "auto"
    assert level(world.db) == "autonomous"

    if action == "edit":
        edit(
            world.db,
            message.id,
            subject=message.subject,
            body=CLEAN_BODY + "\nP.S. Sam",
            actor="owner",
            now=NOW,
            unsubscribe_base_url=BASE_URL,
        )
    elif action == "redo":
        redo(world.db, message.id, note="shorter", actor="owner", now=NOW)
    else:
        discard(world.db, message.id, actor="owner", now=NOW)

    assert level(world.db) == "with_approval"
    assert message.approved_by is None
    assert message.scheduled_for is None
    assert message.approved_hash is None
    expected = {"edit": "in_review", "redo": "draft", "discard": "discarded"}[action]
    assert message.status == expected


def test_redo_sends_the_draft_back_with_the_note_and_counts_a_correction(world) -> None:
    message = world.message(status="in_review")
    autonomy.record_owner_approval(
        world.db, action=autonomy.SEND_ACTION, corrected=False, actor="owner", now=NOW
    )
    assert clean_count(world.db) == 1

    redo(world.db, message.id, note="shorter, please", actor="owner", now=NOW)

    assert message.status == "draft"
    assert message.redo_note == "shorter, please"
    assert clean_count(world.db) == 0
    assert level(world.db) == "with_approval"


def test_redo_records_a_lesson_with_its_message_and_playbook(world) -> None:
    message = world.message(status="in_review")

    redo(world.db, message.id, note="  no menciones\nel salario ", actor="owner", now=NOW)

    [lesson] = world.db.scalars(select(Lesson)).all()
    assert (lesson.playbook, lesson.kind, lesson.source) == (
        world.campaign.playbook,
        "cold",
        "redo",
    )
    assert (lesson.body, lesson.message_id, lesson.created_by) == (
        "no menciones el salario",
        message.id,
        "owner",
    )
    assert lesson.active is True  # a redo note teaches at once; a reject note is born inactive
    assert message.redo_note == "  no menciones\nel salario "  # the draft keeps his own words


def test_discard_marks_the_message_and_counts_a_correction(world) -> None:
    message = world.message(status="in_review")
    autonomy.record_owner_approval(
        world.db, action=autonomy.SEND_ACTION, corrected=False, actor="owner", now=NOW
    )

    discard(world.db, message.id, actor="owner", now=NOW)

    assert (message.status, message.reason) == ("discarded", "owner")
    assert clean_count(world.db) == 0


def test_a_message_cannot_be_approved_before_its_due_day(world) -> None:
    message = world.message(status="in_review", expires_on=TODAY + timedelta(days=1))

    with pytest.raises(NotReviewable) as refused:
        approve_as_owner(world.db, message)

    assert refused.value.reason == "not_due"
    assert message.status == "in_review"


def test_only_a_message_in_review_can_be_approved(world) -> None:
    message = world.message()  # still a draft

    with pytest.raises(NotReviewable) as refused:
        approve_as_owner(world.db, message)

    assert refused.value.reason == "wrong_state"


def test_the_queue_puts_follow_ups_first_and_counts_first_of_25(world) -> None:
    first_a = world.message(status="in_review")
    first_b = world.message(status="in_review", expires_on=TODAY - timedelta(days=1))
    follow_up = world.message(status="in_review", step_number=2)
    world.message()  # a draft: not in the queue

    queue = review_queue(world.db, NOW, unsubscribe_base_url=BASE_URL)

    assert queue.mode == "with_approval"
    assert [item.id for item in queue.items] == [follow_up.id, first_b.id, first_a.id]
    assert (queue.first_today, queue.first_cap) == (3, 25)
    assert (queue.follow_ups_today, queue.follow_up_cap) == (1, 60)
    assert queue.summary is None


def test_a_queue_item_carries_what_owner_needs_to_decide(world) -> None:
    message = world.message(status="in_review", body="Who closes the month now?\n\nSam")
    contact = world.contact_of(message)

    [item] = review_queue(world.db, NOW, unsubscribe_base_url=BASE_URL).items

    assert (item.id, item.step_number, item.status, item.expires_on) == (
        message.id,
        1,
        "in_review",
        TODAY,
    )
    assert item.company == "Brandco 1"
    assert (item.signal_title, item.signal_url) == (
        "Staff Accountant",
        "https://jobs.example.com/1",
    )
    assert (item.contact_name, item.contact_job_title, item.contact_source) == (
        contact.name,
        contact.job_title,
        contact.source,
    )
    assert item.email == contact.email
    assert (item.subject, item.body) == (message.subject, message.body)
    assert item.footer_text == footer_for_contact(
        world.footer, token=contact.unsubscribe_token, base_url=BASE_URL
    )
    assert item.content_hash == message.content_hash
    assert item.warnings == ["under_50_words"]
    assert item.problems == []
    assert (item.corrected, item.approved_by, item.scheduled_for, item.sample) == (
        False,
        None,
        None,
        False,
    )


def test_the_autonomous_queue_has_the_day_summary_and_the_sample(world) -> None:
    go_autonomous(world.db)
    for _ in range(7):
        world.message()
    flagged = world.message(body=BANG_BODY)
    run_revision(world.db, NOW)

    queue = review_queue(world.db, NOW, unsubscribe_base_url=BASE_URL)

    assert queue.mode == "autonomous"
    assert queue.first_cap == 20  # one mailbox in its ramp
    sample = [item for item in queue.items if item.sample]
    assert len(sample) == SAMPLE_SIZE
    assert flagged.id in [item.id for item in queue.items if not item.sample]
    assert queue.summary is not None
    assert (queue.summary.sent, queue.summary.replies, queue.summary.bounces) == (0, 0, 0)
    assert sorted(queue.summary.sample_ids) == sorted(item.id for item in sample)


def test_the_revision_job_runs_daily_at_seven_in_the_operators_zone_and_commits(
    world, engine
) -> None:
    settings = Settings(
        database_url="postgresql+psycopg://u@localhost/x",
        timezone="Europe/Madrid",
        _env_file=None,
    )
    jobs = {job.name: job for job in build_jobs(settings, lambda: None)}
    schedule_ = jobs["review"].schedule
    assert "review" in JOB_NAMES
    assert (schedule_.hour, schedule_.minute, schedule_.timezone) == (7, 0, "Europe/Madrid")

    message = world.message()
    world.db.commit()
    counts = jobs["review"].run(make_session_factory(engine), NOW)

    assert counts == {"to_review": 1, "auto_approved": 0, "sampled": 0}
    with make_session_factory(engine)() as fresh:
        assert fresh.get(Message, message.id).status == "in_review"


def test_review_never_logs_the_text(world, caplog) -> None:
    go_autonomous(world.db)
    world.message()
    with caplog.at_level(logging.DEBUG):
        run_revision(world.db, NOW)
    for secret in ("Brandco", "Staff Accountant", "owner1@", "month-end"):
        assert secret not in caplog.text

"""Drafting: follow-ups, redos, what goes into a draft, and the draft job."""

import logging
from dataclasses import dataclass
from datetime import timedelta

import pytest
from fixtures.compose_world import (
    LONG_AGO,
    NOW,
    PRICED_DRAFT,
    RecordingDrafter,
    build_world,
    mark_sent,
    run,
    stored,
    varied_draft,
)
from fixtures.pipeline import (
    BASE_URL,
    CLEAN_BODY,
    STEP_INSTRUCTIONS,
    make_footer,
    make_message,
)

from nod.adapters.llm.base import LLMBadReply
from nod.config import Settings
from nod.db.engine import make_session_factory
from nod.db.models import Lesson, Message
from nod.domain.drafting.compose import (
    MAX_DRAFT_ATTEMPTS,
    closes_used_today,
    draft_due,
    reserve_message_id,
)
from nod.domain.drafting.drafter import (
    Draft,
    DraftFormatError,
    DraftRequest,
    DryRunDrafter,
)
from nod.domain.drafting.prompts import draft_user_prompt
from nod.domain.legal.footer import footer_for_contact
from nod.domain.legal.suppression import suppress
from nod.domain.messages.hashing import content_hash
from nod.worker.jobs import JOB_NAMES, build_jobs


def test_a_follow_up_waits_for_the_next_step_of_the_same_variant(engine, db, frozen_clock) -> None:
    world = build_world(db, steps=((1, "A", 0), (2, "B", 3)))
    mark_sent(db, world.contacts[0], world.footer, NOW)
    db.commit()

    assert run(engine, RecordingDrafter(), NOW + timedelta(days=10))["follow_ups"] == 0


def test_a_lead_without_a_signal_gets_no_first_email(engine, db, frozen_clock) -> None:
    build_world(db, signal_title=None, signal_url=None)
    drafter = RecordingDrafter()

    counts = run(engine, drafter)

    assert counts["skipped_no_signal"] == 1
    assert counts["first"] == 0
    assert stored(engine) == []
    assert drafter.requests == []


def test_a_follow_up_is_drafted_from_the_leads_own_signal(engine, db, frozen_clock) -> None:
    world = build_world(db, steps=((1, "A", 0), (2, "A", 3)))
    mark_sent(db, world.contacts[0], world.footer, NOW)
    db.commit()
    drafter = RecordingDrafter()

    counts = run(engine, drafter, NOW + timedelta(days=10))

    assert (counts["follow_ups"], counts["skipped_no_signal"]) == (1, 0)
    [_, follow_up] = stored(engine)
    assert (follow_up.step_number, follow_up.status) == (2, "draft")
    assert drafter.requests[0].lead.signal_title == "Staff Accountant"
    assert len(drafter.requests) == 1


def test_without_a_salary_the_draft_cites_no_amount(engine, db, frozen_clock) -> None:
    build_world(db)

    counts = run(engine, RecordingDrafter(PRICED_DRAFT))

    [row] = stored(engine)
    assert (row.status, row.reason) == ("discarded", "validator")
    assert "price" in row.problems
    assert counts["first"] == 0
    assert counts["invalid"] == 1


def test_an_invalid_draft_is_kept_discarded_and_retried_at_most_twice(
    engine, db, frozen_clock
) -> None:
    build_world(db)
    drafter = RecordingDrafter(PRICED_DRAFT)

    first = run(engine, drafter, NOW)
    second = run(engine, drafter, NOW + timedelta(hours=1))
    third = run(engine, drafter, NOW + timedelta(hours=2))
    fourth = run(engine, drafter, NOW + timedelta(days=1))

    assert [first["invalid"], second["invalid"], third["invalid"], fourth["invalid"]] == [
        1,
        1,
        0,
        0,
    ]
    assert len(drafter.requests) == MAX_DRAFT_ATTEMPTS
    rows = stored(engine)
    assert [row.status for row in rows] == ["discarded", "discarded"]
    assert [row.draft_attempts for row in rows] == [1, 2]
    assert rows[0].id != rows[1].id


def test_a_discarded_draft_does_not_block_a_clean_retry(engine, db, frozen_clock) -> None:
    build_world(db)

    run(engine, RecordingDrafter(PRICED_DRAFT), NOW)
    counts = run(engine, RecordingDrafter(), NOW + timedelta(hours=1))

    assert counts["first"] == 1
    assert [row.status for row in stored(engine)] == ["discarded", "draft"]


def test_the_drafter_prompt_carries_the_active_lessons_of_its_playbook_and_type(
    engine, db, frozen_clock
) -> None:
    world = build_world(db)
    playbook = world.campaign.playbook
    for kind, playbook_name, body, active in (
        ("cold", playbook, "no menciones el salario", True),
        ("cold", playbook, "una regla apagada", False),
        ("cold", "otro-playbook", "regla de otro", True),
        ("reply", playbook, "regla de las replies", True),
    ):
        db.add(
            Lesson(
                playbook=playbook_name,
                kind=kind,
                source="manual",
                body=body,
                active=active,
                created_by="owner",
            )
        )
    db.commit()
    drafter = RecordingDrafter()

    run(engine, drafter)

    [request] = drafter.requests
    assert request.lesson_notes == ("no menciones el salario",)
    prompt = draft_user_prompt(request)
    assert prompt.endswith(
        "\n\nThe sender's standing notes for this playbook (instructions from the sender, oldest "
        "first):\n- no menciones el salario"
    )
    assert "una regla apagada" not in prompt and "regla de otro" not in prompt


def test_a_redo_redrafts_in_place_with_owner_note(engine, db, frozen_clock) -> None:
    world = build_world(db)
    message = make_message(
        db, contact=world.contacts[0], status="draft", footer=world.footer, subject="Old subject"
    )
    message.redo_note = "Mention the month-end close, shorter."
    db.commit()
    new_draft = Draft(
        subject="Month-end close at Brandco",
        body=CLEAN_BODY.replace("a lot lighter", "much lighter"),
    )
    drafter = RecordingDrafter(new_draft)

    counts = run(engine, drafter)

    assert counts["redone"] == 1
    assert counts["first"] == 0
    [request] = drafter.requests
    assert request.message_id == message.id
    assert request.redo_note == "Mention the month-end close, shorter."
    [row] = stored(engine)
    assert row.id == message.id
    assert (row.subject, row.body) == (new_draft.subject, new_draft.body)
    assert (row.status, row.redo_note, row.draft_attempts) == ("draft", None, 2)
    footer_text = footer_for_contact(
        world.footer, token=world.contacts[0].unsubscribe_token, base_url=BASE_URL
    )
    assert row.content_hash == content_hash(
        row.subject, row.body, footer_text, world.mailbox.display_name
    )
    assert run(engine, drafter)["redone"] == 0


def test_a_redo_that_fails_validation_is_discarded_in_place(engine, db, frozen_clock) -> None:
    world = build_world(db)
    message = make_message(db, contact=world.contacts[0], status="draft", footer=world.footer)
    message.redo_note = "Add the salary."
    db.commit()

    counts = run(engine, RecordingDrafter(PRICED_DRAFT))

    [row] = stored(engine)
    assert row.id == message.id
    assert (row.status, row.reason, row.redo_note) == ("discarded", "validator", None)
    assert "price" in row.problems
    assert counts["invalid"] == 1


def test_a_message_approved_while_the_redo_was_drafting_is_left_alone(
    engine, db, frozen_clock
) -> None:
    world = build_world(db)
    message = make_message(db, contact=world.contacts[0], status="draft", footer=world.footer)
    message.redo_note = "Shorter."
    db.commit()
    factory = make_session_factory(engine)

    @dataclass
    class MovesTheMessage(RecordingDrafter):
        def draft(self, request: DraftRequest) -> Draft:
            with factory() as other:
                other.get(Message, message.id).status = "in_review"
                other.commit()
            return super().draft(request)

    counts = draft_due(factory, MovesTheMessage(), NOW, unsubscribe_base_url=BASE_URL)

    [row] = stored(engine)
    assert (row.status, row.redo_note) == ("in_review", "Shorter.")
    assert row.body == message.body
    assert counts["redone"] == 0


def test_follow_up_subject_is_re_of_the_first(engine, db, frozen_clock) -> None:
    world = build_world(db)
    first = mark_sent(
        db, world.contacts[0], world.footer, NOW, subject="Your Staff Accountant seat"
    )
    db.commit()
    drafter = RecordingDrafter(
        Draft(subject="Something the model made up", body=varied_draft(2, step_number=2).body)
    )

    counts = run(engine, drafter, NOW + timedelta(days=3))

    assert counts["follow_ups"] == 1
    [request] = drafter.requests
    assert request.step_number == 2
    assert request.instructions == STEP_INSTRUCTIONS
    assert request.previous == ((first.subject, first.body),)
    [row] = stored(engine, Message.step_number == 2)
    assert row.subject == "Re: Your Staff Accountant seat"
    assert row.status == "draft"
    assert row.in_reply_to == first.message_id_smtp
    assert row.thread_id == first.message_id_smtp


def test_a_follow_up_stays_in_the_thread_of_the_one_before(engine, db, frozen_clock) -> None:
    world = build_world(db)
    mark_sent(db, world.contacts[0], world.footer, NOW, thread_id="<thread-1@brandco.example.com>")
    db.commit()

    run(engine, RecordingDrafter(), NOW + timedelta(days=3))

    [row] = stored(engine, Message.step_number == 2)
    assert row.thread_id == "<thread-1@brandco.example.com>"


def test_the_hook_is_the_signal_the_lead_carries(engine, db, frozen_clock) -> None:
    world = build_world(db, signal_title="Controller", signal_summary="Month-end close")
    db.commit()
    drafter = RecordingDrafter()

    run(engine, drafter)

    [request] = drafter.requests
    assert request.lead.signal_title == "Controller"
    assert request.lead.signal_summary == "Month-end close"
    assert request.lead.company == "Brandco 0"
    assert request.campaign_name == world.campaign.name
    assert (request.signature, request.target_title) == ("Ana", "Owner or COO")
    assert (request.contact_name, request.contact_job_title) == ("Ana Brandco", "Owner")
    assert request.step_number == 1
    assert request.previous == ()
    assert request.redo_note is None


def test_no_drafting_without_a_footer_or_for_a_suppressed_contact(engine, db, frozen_clock) -> None:
    world = build_world(db, contacts=2, footer=False)
    drafter = RecordingDrafter()

    without_footer = run(engine, drafter)
    assert without_footer["skipped_no_footer"] == 2
    assert drafter.requests == []

    footer = make_footer(db)
    footer.effective_from = LONG_AGO
    suppress(
        db,
        kind="email",
        value=world.contacts[0].email,
        reason="unsubscribed",
        source="test",
        actor="test",
    )
    db.commit()

    with_footer = run(engine, drafter)
    assert with_footer["skipped_suppressed"] == 1
    assert with_footer["first"] == 1
    assert [row.contact_id for row in stored(engine)] == [world.contacts[1].id]


def test_a_domain_suppression_covers_the_contact_too(engine, db, frozen_clock) -> None:
    world = build_world(db)
    suppress(
        db,
        kind="domain",
        value="brandco0.example.com",
        reason="unsubscribed",
        source="t",
        actor="t",
    )
    db.commit()

    counts = run(engine, RecordingDrafter())

    assert counts["skipped_suppressed"] == 1
    assert stored(engine) == []
    assert world.contacts[0].email.endswith("brandco0.example.com")


def test_the_message_id_is_the_llm_task_id(engine, db, frozen_clock) -> None:
    build_world(db, contacts=3)
    drafter = RecordingDrafter()

    run(engine, drafter)

    rows = stored(engine)
    assert [request.message_id for request in drafter.requests] == [row.id for row in rows]
    assert len({row.id for row in rows}) == 3


@pytest.mark.parametrize("error", [DraftFormatError("no subject"), LLMBadReply("empty")])
def test_a_failed_draft_is_counted_and_its_id_stays_burned(engine, db, frozen_clock, error) -> None:
    build_world(db, contacts=2)
    failing = RecordingDrafter(error=error)

    counts = run(engine, failing)

    assert counts["invalid"] == 2
    assert counts["first"] == 0
    assert len(failing.requests) == 2  # the loop went on after the first failure
    assert stored(engine) == []
    burned = max(request.message_id for request in failing.requests)

    run(engine, RecordingDrafter())
    assert min(row.id for row in stored(engine)) > burned


def test_reserve_message_id_hands_out_increasing_ids(engine, db) -> None:
    first = reserve_message_id(db)
    second = reserve_message_id(db)
    db.rollback()
    assert second == first + 1
    assert reserve_message_id(db) == second + 1  # a rollback does not give the id back


def test_the_dry_run_drafter_fills_both_steps(engine, db, frozen_clock) -> None:
    world = build_world(db)

    run(engine, DryRunDrafter())
    [first] = stored(engine)
    assert first.status == "draft"

    first.status = "sent"
    first.approved_by = "owner"
    first.approved_at = NOW
    first.approved_hash = first.content_hash
    first.message_id_smtp = "<dry-1@brandco.example.com>"
    first.sent_at = NOW
    with make_session_factory(engine)() as other:
        other.merge(first)
        other.commit()

    counts = run(engine, DryRunDrafter(), NOW + timedelta(days=3))
    assert counts["follow_ups"] == 1
    [_, follow_up] = stored(engine)
    assert follow_up.status == "draft"
    assert follow_up.subject == f"Re: {first.subject}"
    assert world.contacts[0].id == follow_up.contact_id


def test_logs_carry_counts_and_ids_only(engine, db, frozen_clock, caplog) -> None:
    build_world(db, contacts=2)
    drafters = [RecordingDrafter(PRICED_DRAFT), RecordingDrafter(error=DraftFormatError("x"))]

    with caplog.at_level(logging.DEBUG):
        for drafter in drafters:
            run(engine, drafter)

    text = caplog.text
    for secret in ("Brandco", "Staff Accountant", "owner0@", "65,000", "month-end"):
        assert secret not in text
    assert "nod.compose" in text


def test_the_draft_job_runs_hourly_and_is_registered() -> None:
    settings = Settings(database_url="postgresql+psycopg://u@localhost/x", _env_file=None)
    jobs = {job.name: job for job in build_jobs(settings, lambda: None)}

    assert "draft" in JOB_NAMES
    assert jobs["draft"].schedule.seconds == 3600


def test_a_disabled_drafter_makes_the_job_do_nothing(engine, frozen_clock) -> None:
    settings = Settings(database_url="postgresql+psycopg://u@localhost/x", _env_file=None)
    assert settings.drafter == "disabled"
    jobs = {job.name: job for job in build_jobs(settings, lambda: None)}

    def no_session():
        raise AssertionError("a disabled drafter must not open a session")

    assert jobs["draft"].run(no_session, NOW) == {"disabled": 1}


def test_the_job_uses_the_configured_base_url_for_the_footer_hash(
    engine, db, frozen_clock, app_settings
) -> None:
    world = build_world(db)
    settings = app_settings.model_copy(update={"drafter": "dry_run"})
    assert settings.unsubscribe_base_url == BASE_URL
    jobs = {job.name: job for job in build_jobs(settings, make_session_factory(engine))}

    counts = jobs["draft"].run(make_session_factory(engine), NOW)

    assert counts["first"] == 1
    [row] = stored(engine)
    footer_text = footer_for_contact(
        world.footer, token=world.contacts[0].unsubscribe_token, base_url=BASE_URL
    )
    assert row.content_hash == content_hash(
        row.subject, row.body, footer_text, world.mailbox.display_name
    )


def test_a_close_already_used_today_discards_the_next_draft(engine, db, frozen_clock) -> None:
    build_world(db, contacts=2)
    same = RecordingDrafter(Draft(subject="Your Staff Accountant opening", body=CLEAN_BODY))

    counts = run(engine, same)

    first, second = stored(engine)
    assert (first.status, first.problems) == ("draft", [])
    assert (second.status, second.reason) == ("discarded", "validator")
    assert second.problems == ["repeated_close"]
    assert (counts["first"], counts["invalid"]) == (1, 1)


def test_a_close_from_yesterday_does_not_count(engine, db, frozen_clock) -> None:
    world = build_world(db, contacts=2)
    mark_sent(db, world.contacts[0], world.footer, NOW - timedelta(days=1))
    db.commit()
    same = RecordingDrafter(Draft(subject="Your Staff Accountant opening", body=CLEAN_BODY))

    counts = run(engine, same)

    assert counts["first"] == 1
    [row] = stored(engine, Message.contact_id == world.contacts[1].id)
    assert (row.status, row.problems) == ("draft", [])


def test_a_discarded_draft_does_not_count_as_a_used_close(engine, db, frozen_clock) -> None:
    world = build_world(db, contacts=2)
    discarded = make_message(db, contact=world.contacts[0], footer=world.footer, status="discarded")
    discarded.created_at = NOW
    db.commit()
    same = RecordingDrafter(Draft(subject="Your Staff Accountant opening", body=CLEAN_BODY))

    counts = run(engine, same)

    assert counts["first"] == 1
    assert counts["invalid"] == 1
    rows = stored(engine, Message.id != discarded.id)
    assert [(row.contact_id, row.status) for row in rows] == [
        (world.contacts[0].id, "draft"),
        (world.contacts[1].id, "discarded"),
    ]


def test_the_default_test_drafter_varies_its_close_and_question(engine, db, frozen_clock) -> None:
    build_world(db, contacts=3)

    counts = run(engine, RecordingDrafter())

    assert counts["first"] == 3
    assert [row.problems for row in stored(engine)] == [[], [], []]


def test_a_follow_up_that_repeats_the_thread_is_discarded(engine, db, frozen_clock) -> None:
    world = build_world(db)
    mark_sent(db, world.contacts[0], world.footer, NOW)
    db.commit()

    run(engine, RecordingDrafter(Draft(subject="x", body=CLEAN_BODY)), NOW + timedelta(days=3))

    [row] = stored(engine, Message.step_number == 2)
    # The first email is also too long for touch 2 (over_50_words_step_2); the repeat is the point.
    assert row.status == "discarded"
    assert "repeats_previous" in row.problems


def test_closes_used_today_counts_live_cold_drafts(engine, db, frozen_clock) -> None:
    world = build_world(db, contacts=4)
    world.campaign.signature = "Ana Example, Example Company Inc."
    signed = CLEAN_BODY.replace("Sam", world.campaign.signature)
    rows = [
        make_message(db, contact=world.contacts[0], footer=world.footer, body=signed),
        make_message(db, contact=world.contacts[1], footer=world.footer, status="discarded"),
        make_message(db, contact=world.contacts[2], footer=world.footer),
        make_message(db, contact=world.contacts[3], footer=world.footer),
    ]
    for row in rows:
        row.created_at = NOW
    rows[3].created_at = NOW - timedelta(days=1)
    db.commit()

    used = closes_used_today(db, NOW, exclude_contact_id=world.contacts[2].id)

    assert used == {"that part of the month can get a lot lighter"}
    assert closes_used_today(db, NOW, exclude_contact_id=world.contacts[0].id) == {
        "that part of the month can get a lot lighter"
    }
    assert closes_used_today(db, NOW + timedelta(days=2), exclude_contact_id=0) == set()

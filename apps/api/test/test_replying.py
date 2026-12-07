"""The agent that answers replies: who it answers, who it hands over, what it stores."""

import logging
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from fixtures.compose_world import RecordingDrafter
from fixtures.pipeline import FOOTER_ADDRESS, FOOTER_COMPANY
from fixtures.reply_world import (
    ANSWER_BODY,
    NAME,
    answer_for,
    answers,
    contact_row,
    promote_replies,
    reply_row,
    run_replies,
    scene,
    sent_body,
    signing_for,
    with_assistant,
)
from fixtures.send_world import NOW, World
from sqlalchemy import select

from nod.db.models import AuditEvent, Contact, Message
from nod.domain import autonomy, review
from nod.domain.drafting.drafter import Draft, DraftFormatError
from nod.domain.legal.suppression import suppress
from nod.domain.messages.hashing import content_hash
from nod.domain.messages.signature import (
    PRESENTATION_LINE,
    SignatureParts,
    presentation_line,
    render_signature,
)
from nod.domain.replying import MAX_AGENT_TURNS, draft_replies

ANSWER = Draft(subject="", body=ANSWER_BODY)
LINE = (
    "Nora, AI agent on Alex's team. Alex reads every thread; reply 'Alex' to reach them directly."
)
BLOCK = f"{LINE}\nAna\n{FOOTER_COMPANY}\n{FOOTER_ADDRESS}"


@pytest.fixture
def agent_world(world: World) -> World:
    return with_assistant(world)


def drafter() -> RecordingDrafter:
    return RecordingDrafter(draft_to_return=ANSWER)


def audit_actions(world: World, action: str) -> list[AuditEvent]:
    with world.factory() as fresh:
        return list(fresh.scalars(select(AuditEvent).where(AuditEvent.action == action)))


def test_the_presentation_line_is_the_fixed_text_of_the_design() -> None:
    assert presentation_line("Nora", "Alex") == LINE
    assert PRESENTATION_LINE.format(name="Nora", owner="Alex") == LINE


def test_the_signature_block_is_line_signature_company_and_address() -> None:
    parts = SignatureParts(signature="Ana", company=FOOTER_COMPANY, postal_address=FOOTER_ADDRESS)
    assert render_signature("Nora", "Alex", parts) == BLOCK


# --- presentation -------------------------------------------------------------------------------


def test_no_agent_reply_leaves_without_owner_in_with_approval(agent_world: World) -> None:
    on = scene(agent_world)
    _, counts = run_replies(agent_world, drafter())

    [answer] = answers(agent_world)
    assert counts["drafted"] == 1
    assert (answer.status, answer.approved_by) == ("in_review", None)
    assert agent_world.tick()["sent"] == 0

    # Even an answer stamped `auto` by something else is sent back at the guard.
    forged = answer_for(agent_world, scene(agent_world), approved_by="auto")
    counts = agent_world.tick()
    assert (counts["sent"], counts["to_review"]) == (0, 1)
    stored = agent_world.stored(forged)
    assert (stored.status, stored.reason) == ("in_review", "autonomy")
    assert agent_world.emls() == []
    assert on.reply.id  # the first thread is still waiting for the owner


@pytest.mark.parametrize(
    "text",
    [
        "Can we hop on a call this week?",
        "Let's set up a MEETING",
        "What is your pricing?",
        "How much does it cost",
        "Send me the price first.",
        "I have a complaint about your emails",
        "Is there a contract involved?",
        "I'd like to complain.",
    ],
)
def test_a_handoff_trigger_is_never_answered_auto_even_in_autonomous(
    agent_world: World, text: str
) -> None:
    promote_replies(agent_world)
    on = scene(agent_world, text=text)

    model, counts = run_replies(agent_world, drafter())

    assert model.requests == []  # the model is never asked
    assert answers(agent_world) == []
    assert counts["handoff"] == 1
    assert reply_row(agent_world, on).classification == "wants_human"
    assert contact_row(agent_world, on).agent_stopped_at == NOW
    [event] = audit_actions(agent_world, "reply.handoff")
    assert event.details == {
        "reply_id": on.reply.id,
        "message_id": on.cold.id,
        "contact_id": on.contact.id,
        "reason": "body",
    }


GMAIL_ATTRIBUTION = "On Mon, Nov 2, 2026 at 9:00 AM Sam Sender <sam@send.example.com> wrote:"
OUTLOOK_MARKER = "-----Original Message-----"


def test_a_trigger_in_the_quoted_part_of_a_reply_is_not_a_trigger(agent_world: World) -> None:
    on = scene(
        agent_world,
        text=f"Sounds good, go on.\n\n{GMAIL_ATTRIBUTION}\n> Happy to jump on a call\n> any time",
    )

    model, counts = run_replies(agent_world, drafter())

    assert counts["handoff"] == 0
    assert counts["drafted"] == 1
    assert len(model.requests) == 1
    assert reply_row(agent_world, on).classification == "interested"


@pytest.mark.parametrize(
    "text",
    [
        # Gmail, answered below the quote: the question is the prospect's own words.
        f"Thanks for reaching out.\n\n{GMAIL_ATTRIBUTION}\n> Hi Ana, I noticed your opening.\n"
        "> Stop these emails: https://outreach.example.com/u/x\n\n"
        "What would this cost us per month?",
        # Outlook with its quote prefix, answered below the original.
        f"Hi Sam,\n\n{OUTLOOK_MARKER}\n> From: Sam Sender\n> Hi Ana, I noticed your opening.\n\n"
        "Can we get on a call next week?",
        # A contract question below a quote with no greeting above it.
        f"{GMAIL_ATTRIBUTION}\n> Hi Ana\n\nWho signs the contract on your side?",
    ],
)
def test_a_trigger_written_below_the_quote_goes_to_owner(agent_world: World, text: str) -> None:
    promote_replies(agent_world)
    on = scene(agent_world, text=text)

    model, counts = run_replies(agent_world, drafter())

    assert model.requests == []  # a pricing, call or contract question is never auto-answered
    assert answers(agent_world) == []
    assert counts["handoff"] == 1
    assert reply_row(agent_world, on).classification == "wants_human"


def test_the_drafter_reads_what_was_written_below_the_quote(agent_world: World) -> None:
    scene(
        agent_world,
        text=f"Thanks.\n\n{GMAIL_ATTRIBUTION}\n> Hi Ana, I noticed your opening.\n\n"
        "What does onboarding look like?",
    )

    model, _ = run_replies(agent_world, drafter())

    [request] = model.requests
    prospect = request.thread[1][1]
    assert prospect == "Thanks.\n\nWhat does onboarding look like?"
    assert "I noticed your opening" not in prospect


@pytest.mark.parametrize(
    "classification", ["wants_human", "uncertain", "not_interested", "out_of_office"]
)
def test_only_an_interested_reply_is_answered(agent_world: World, classification: str) -> None:
    scene(agent_world, classification=classification)

    model, counts = run_replies(agent_world, drafter())

    assert model.requests == []
    assert answers(agent_world) == []
    assert counts["drafted"] == 0


def test_the_third_turn_of_a_thread_goes_to_owner(agent_world: World) -> None:
    on = scene(agent_world)
    answer_for(agent_world, on, step_number=1, status="sent", approved_by="owner")
    answer_for(agent_world, on, step_number=2, status="sent", approved_by="owner")
    third = scene(agent_world, contact=on.contact, text="Great, and what comes after that?")
    assert MAX_AGENT_TURNS == 2

    model, counts = run_replies(agent_world, drafter())

    assert model.requests == []
    assert counts["handoff"] == 1
    assert reply_row(agent_world, third).classification == "wants_human"
    assert contact_row(agent_world, third).agent_stopped_at == NOW
    assert len(answers(agent_world)) == 2
    [event] = audit_actions(agent_world, "reply.handoff")
    assert event.details["reason"] == "turns"


def test_the_second_turn_is_still_the_agents(agent_world: World) -> None:
    on = scene(agent_world)
    answer_for(agent_world, on, step_number=1, status="sent", approved_by="owner")
    scene(agent_world, contact=on.contact, text="Thanks. How long does it usually take?")

    _, counts = run_replies(agent_world, drafter())

    assert counts["drafted"] == 1
    assert [m.step_number for m in answers(agent_world)] == [1, 2]


def test_every_agent_reply_carries_the_presentation_line_inside_the_hash(
    agent_world: World,
) -> None:
    on = scene(agent_world)
    run_replies(agent_world, drafter())

    [answer] = answers(agent_world)
    name = agent_world.mailbox.display_name
    assert answer.content_hash == content_hash(answer.subject, answer.body, BLOCK, name)
    # The line is part of what is hashed: without it the hash is another one.
    without_line = BLOCK.removeprefix(LINE + "\n")
    assert answer.content_hash != content_hash(answer.subject, answer.body, without_line, name)
    assert LINE not in answer.body  # code appends it; the model never writes it
    assert on.reply.id


def test_the_model_never_writes_the_line_even_if_it_tries(agent_world: World) -> None:
    scene(agent_world)
    wrote_it = Draft(subject="", body=f"{ANSWER_BODY}\n\nNora")
    run_replies(agent_world, RecordingDrafter(draft_to_return=wrote_it))

    [answer] = answers(agent_world)
    name = agent_world.mailbox.display_name
    assert answer.content_hash == content_hash(answer.subject, answer.body, BLOCK, name)


# --- what is stored ------------------------------------------------------------------------


def test_a_stored_answer_has_the_thread_ids_and_goes_straight_to_review(
    agent_world: World,
) -> None:
    on = scene(agent_world)

    model, counts = run_replies(agent_world, drafter())

    [answer] = answers(agent_world)
    assert counts["drafted"] == 1
    assert answer.kind == "reply"
    assert answer.step_id is None
    assert answer.step_number == 1
    assert (answer.status, answer.reason, answer.problems) == ("in_review", None, [])
    assert answer.in_reply_to == on.reply.message_id_smtp
    assert answer.thread_id == on.cold.message_id_smtp
    assert answer.subject == f"Re: {on.cold.subject}"
    assert answer.campaign_id == agent_world.campaign.id
    assert answer.mailbox_id == agent_world.mailbox.id
    assert answer.contact_id == on.contact.id
    assert answer.footer_version == agent_world.footer.version
    assert answer.expires_on == NOW.astimezone(ZoneInfo("Europe/Madrid")).date()
    assert answer.message_id_smtp is None  # minted at approval
    assert len(model.requests) == 1


def test_the_subject_is_the_threads_even_when_the_model_proposes_another(
    agent_world: World,
) -> None:
    on = scene(agent_world)
    proposed = Draft(subject="Something else entirely", body=ANSWER_BODY)
    run_replies(agent_world, RecordingDrafter(draft_to_return=proposed))

    [answer] = answers(agent_world)
    assert answer.subject == f"Re: {on.cold.subject}"


def test_a_subject_that_already_starts_with_re_is_not_doubled(agent_world: World) -> None:
    on = scene(agent_world)
    agent_world.sql(
        "UPDATE outreach.messages SET subject = :subject WHERE id = :id",
        subject="RE: Your Staff Accountant opening",
        id=on.cold.id,
    )

    run_replies(agent_world, drafter())

    [answer] = answers(agent_world)
    assert answer.subject == "Re: Your Staff Accountant opening"


def test_the_request_carries_the_thread_with_the_quotes_cut(agent_world: World) -> None:
    on = scene(
        agent_world,
        text=f"Yes, send me the details.\n\n{GMAIL_ATTRIBUTION}\n> Hi Ana, I noticed",
    )

    model, _ = run_replies(agent_world, drafter())

    [request] = model.requests
    assert request.kind == "reply"
    assert request.step_number == 1
    assert request.signature == "Ana"
    authors = [author for author, _ in request.thread]
    assert authors == ["us", "prospect"]
    assert request.thread[0][1].startswith(f"Subject: {on.cold.subject}")
    assert request.thread[1][1] == "Yes, send me the details."
    assert request.message_id > 0  # the reserved id is the model call's task id


def test_the_thread_has_what_the_assistant_already_said(agent_world: World) -> None:
    on = scene(agent_world, received_before=timedelta(hours=3))
    answer_for(agent_world, on, step_number=1, status="sent", approved_by="owner")
    scene(
        agent_world,
        contact=on.contact,
        text="Thanks. How long does it usually take?",
        received_before=timedelta(minutes=30),
    )

    model, _ = run_replies(agent_world, drafter())

    [request] = model.requests
    assert [author for author, _ in request.thread] == ["us", "prospect", "assistant", "prospect"]
    assert request.step_number == 2


def test_a_price_in_the_answer_is_stopped_by_the_validator(agent_world: World) -> None:
    scene(agent_world)
    priced = Draft(subject="", body=f"{ANSWER_BODY} It starts at $3,000.")

    _, counts = run_replies(agent_world, RecordingDrafter(draft_to_return=priced))

    [answer] = answers(agent_world)
    assert counts["invalid"] == 1
    assert (answer.status, answer.reason) == ("discarded", "validator")
    assert "price" in answer.problems


def test_a_link_in_the_answer_is_stopped_whatever_the_turn(agent_world: World) -> None:
    on = scene(agent_world)
    answer_for(agent_world, on, step_number=1, status="sent", approved_by="owner")
    scene(agent_world, contact=on.contact, text="Thanks. How long does it take?")
    linked = Draft(subject="", body=f"{ANSWER_BODY} See https://example.com/more")

    run_replies(agent_world, RecordingDrafter(draft_to_return=linked))

    second = answers(agent_world)[-1]
    assert (second.step_number, second.status) == (2, "discarded")
    assert "link" in second.problems


def test_an_answer_needs_no_question(agent_world: World) -> None:
    scene(agent_world)
    statement = Draft(subject="", body="Glad it helps. The next step is a short chat with Alex.")

    run_replies(agent_world, RecordingDrafter(draft_to_return=statement))

    [answer] = answers(agent_world)
    assert answer.status == "in_review"
    assert answer.problems == []


def test_the_validator_gives_up_after_two_attempts(agent_world: World) -> None:
    scene(agent_world)
    priced = Draft(subject="", body=f"{ANSWER_BODY} It starts at $3,000.")
    model = RecordingDrafter(draft_to_return=priced)

    run_replies(agent_world, model)
    run_replies(agent_world, model)
    _, counts = run_replies(agent_world, model)

    assert len(model.requests) == 2
    assert counts["skipped_declined"] == 1
    assert len(answers(agent_world)) == 2


def test_a_model_failure_stores_nothing_and_logs_the_type_only(agent_world: World, caplog) -> None:
    scene(agent_world)
    broken = RecordingDrafter(error=DraftFormatError("model said hello@secret.example.com"))

    with caplog.at_level(logging.DEBUG, logger="nod"):
        _, counts = run_replies(agent_world, broken)

    assert counts["invalid"] == 1
    assert answers(agent_world) == []
    assert "secret.example.com" not in caplog.text


# --- who is eligible -----------------------------------------------------------------------


def test_an_answer_waiting_for_owner_is_not_drafted_twice(agent_world: World) -> None:
    scene(agent_world)
    model = drafter()

    run_replies(agent_world, model)
    _, counts = run_replies(agent_world, model)

    assert len(model.requests) == 1
    assert counts["skipped_pending"] == 1
    assert len(answers(agent_world)) == 1


def test_an_answer_owner_discarded_is_never_drafted_again(agent_world: World) -> None:
    scene(agent_world)
    model = drafter()
    run_replies(agent_world, model)
    [answer] = answers(agent_world)
    agent_world.sql(
        "UPDATE outreach.messages SET status = 'discarded', reason = 'owner' WHERE id = :id",
        id=answer.id,
    )

    _, counts = run_replies(agent_world, model)

    assert len(model.requests) == 1
    assert counts["skipped_declined"] == 1


def test_a_redo_is_drafted_again_with_the_note_and_goes_back_to_review(
    agent_world: World,
) -> None:
    scene(agent_world)
    model = drafter()
    run_replies(agent_world, model)
    [answer] = answers(agent_world)
    agent_world.sql(
        "UPDATE outreach.messages SET status = 'draft', redo_note = :note WHERE id = :id",
        note="shorter, and ask about the team size",
        id=answer.id,
    )

    _, counts = run_replies(agent_world, model)

    [redone] = answers(agent_world)
    assert counts["redone"] == 1
    assert model.requests[-1].redo_note == "shorter, and ask about the team size"
    assert model.requests[-1].message_id == answer.id
    assert (redone.id, redone.status, redone.redo_note) == (answer.id, "in_review", None)
    assert redone.draft_attempts == 2


@pytest.mark.parametrize(
    ("change", "key"),
    [
        ("UPDATE outreach.contacts SET agent_stopped_at = now()", "drafted"),
        ("UPDATE outreach.replies SET handled_at = now(), handled_by = 'owner'", "drafted"),
        ("UPDATE outreach.campaigns SET status = 'paused'", "drafted"),
        ("UPDATE outreach.contacts SET status = 'risky'", "drafted"),
        ("UPDATE outreach.leads SET status = 'meeting'", "skipped_lead_state"),
        ("UPDATE outreach.leads SET status = 'discarded'", "skipped_lead_state"),
    ],
)
def test_nobody_is_answered_who_the_agent_should_not_write_to(
    agent_world: World, change: str, key: str
) -> None:
    scene(agent_world)
    agent_world.sql(change)

    model, counts = run_replies(agent_world, drafter())

    assert model.requests == []
    assert counts["drafted"] == 0
    assert counts.get(key, 0) == (0 if key == "drafted" else 1)


def test_a_suppressed_contact_is_not_answered(agent_world: World) -> None:
    on = scene(agent_world)
    suppress(
        agent_world.db,
        kind="email",
        value=on.contact.email,
        reason="unsubscribed",
        source="test",
        actor="owner",
    )
    agent_world.db.commit()

    model, counts = run_replies(agent_world, drafter())

    assert model.requests == []
    assert counts["skipped_suppressed"] == 1


def test_a_lead_that_replied_is_answered_but_a_cold_one_still_is_not_mailed(
    agent_world: World,
) -> None:
    scene(agent_world, lead_status="contacted")

    _, counts = run_replies(agent_world, drafter())

    assert counts["drafted"] == 1


def test_a_frozen_level_drafts_nothing(agent_world: World) -> None:
    scene(agent_world)
    autonomy.set_frozen(agent_world.db, autonomy.REPLY_ACTION, True, actor="owner", now=NOW)
    agent_world.db.commit()

    model, counts = run_replies(agent_world, drafter())

    assert model.requests == []
    assert counts["skipped_frozen"] == 1


def test_only_the_latest_reply_of_a_contact_is_answered(agent_world: World) -> None:
    on = scene(agent_world, received_before=timedelta(hours=3))
    scene(
        agent_world,
        contact=on.contact,
        text="Following up on my note.",
        received_before=timedelta(hours=1),
    )

    model, counts = run_replies(agent_world, drafter())

    assert counts["drafted"] == 1
    assert len(model.requests) == 1
    [answer] = answers(agent_world)
    assert answer.in_reply_to != on.reply.message_id_smtp


def test_without_a_footer_in_force_nothing_is_drafted(agent_world: World) -> None:
    scene(agent_world)
    agent_world.sql("UPDATE outreach.footers SET effective_from = now() + interval '2 years'")

    model, counts = run_replies(agent_world, drafter())

    assert model.requests == []
    assert counts["skipped_no_footer"] == 1


# --- autonomous ----------------------------------------------------------------------------------


def test_in_autonomous_a_clean_answer_is_approved_on_its_own_and_scheduled(
    agent_world: World,
) -> None:
    promote_replies(agent_world)
    scene(agent_world)

    _, counts = run_replies(agent_world, drafter())

    [answer] = answers(agent_world)
    assert counts["auto_approved"] == 1
    assert (answer.status, answer.approved_by) == ("scheduled", "auto")
    assert answer.approved_hash == answer.content_hash
    assert answer.message_id_smtp is not None
    assert answer.scheduled_for == NOW  # inside the window: it goes out at once


def test_in_autonomous_an_answer_that_fails_the_validator_is_not_sent(agent_world: World) -> None:
    promote_replies(agent_world)
    scene(agent_world)
    priced = Draft(subject="", body=f"{ANSWER_BODY} It starts at $3,000.")

    run_replies(agent_world, RecordingDrafter(draft_to_return=priced))

    [answer] = answers(agent_world)
    assert answer.status == "discarded"
    assert agent_world.tick()["sent"] == 0


def test_the_cold_level_does_not_approve_an_answer(agent_world: World) -> None:
    # Cold mail in `autonomous` says nothing about the agent's answers.
    for _ in range(autonomy.CLEAN_APPROVALS_FOR_AUTONOMOUS):
        autonomy.record_owner_approval(
            agent_world.db, action=autonomy.SEND_ACTION, corrected=False, actor="owner", now=NOW
        )
    autonomy.promote(agent_world.db, autonomy.SEND_ACTION, actor="owner", now=NOW)
    agent_world.db.commit()
    scene(agent_world)

    run_replies(agent_world, drafter())

    [answer] = answers(agent_world)
    assert (answer.status, answer.approved_by) == ("in_review", None)


# --- the job -------------------------------------------------------------------------------


def test_without_an_assistant_name_the_job_does_nothing(agent_world: World, caplog) -> None:
    scene(agent_world)
    opened: list[int] = []

    def factory():
        opened.append(1)
        raise AssertionError("no session may be opened without an assistant name")

    model = drafter()
    with caplog.at_level(logging.INFO, logger="nod.replying"):
        for name in (None, "", "   "):
            counts = draft_replies(factory, NOW, model, signing_for(name))
            assert counts["disabled"] == 1
            assert counts["drafted"] == 0

    assert opened == []
    assert model.requests == []
    assert answers(agent_world) == []
    assert caplog.text.count("reply agent disabled reason=no_assistant_name") == 3  # one per run


def test_the_logs_never_carry_the_text_of_a_reply_or_an_answer(agent_world: World, caplog) -> None:
    scene(agent_world, text="Tell me more about month-end pricing please")
    scene(agent_world, text="Zebra-quartz is what interests me")
    secrets = ("pricing please", "zebra-quartz", "month-end close takes")

    with caplog.at_level(logging.DEBUG, logger="nod"):
        run_replies(agent_world, drafter())

    for secret in secrets:
        assert secret not in caplog.text.lower()
    audits = [str(e.details) for e in audit_actions(agent_world, "reply.handoff")]
    assert all("pricing" not in line for line in audits)
    assert NAME not in str(audits)


def test_the_contact_the_agent_left_stays_left(agent_world: World) -> None:
    on = scene(agent_world, text="Can we talk on a call?")
    run_replies(agent_world, drafter())
    again = scene(agent_world, contact=on.contact, text="Sure, tell me more about it.")

    model, _ = run_replies(agent_world, drafter())

    assert model.requests == []
    assert reply_row(agent_world, again).classification == "interested"
    with agent_world.factory() as fresh:
        assert fresh.get(Contact, on.contact.id).agent_stopped_at is not None
        assert fresh.scalars(select(Message).where(Message.kind == "reply")).first() is None


def test_an_answer_drafted_in_autonomous_goes_out_with_the_line_the_hash_covers(
    agent_world: World,
) -> None:
    promote_replies(agent_world)
    on = scene(agent_world)
    run_replies(agent_world, drafter())

    counts = agent_world.tick()

    [answer] = answers(agent_world)
    assert (counts["sent"], answer.status) == (1, "sent")
    assert len(agent_world.emls()) == 1
    assert LINE in sent_body(agent_world)
    row = reply_row(agent_world, on)
    assert (row.handled_at, row.handled_by) == (NOW, "agent")


def test_an_answer_drafted_with_owner_approval_waits_and_then_goes_out(
    agent_world: World,
) -> None:
    scene(agent_world)
    run_replies(agent_world, drafter())
    [answer] = answers(agent_world)

    approved = review.approve(
        agent_world.db, answer.id, shown_hash=answer.content_hash, actor="owner", now=NOW
    )
    agent_world.db.commit()
    counts = agent_world.tick()

    assert approved.approved_by == "owner"
    assert counts["sent"] == 1
    assert LINE in sent_body(agent_world)

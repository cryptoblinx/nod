"""End to end: the dry-run chain leaves no mail text or lead data in logs or audit."""

import json
from pathlib import Path

from fixtures.pipeline import (
    BASE_URL,
    make_campaign,
    make_footer,
    make_lead,
    make_mailbox,
)
from fixtures.send_world import NOW, RAMP_START
from sqlalchemy import select

from nod.adapters.calls import CallRecorder
from nod.adapters.contacts import DryRunContactProvider
from nod.adapters.mail_reader import IncomingMail
from nod.adapters.verifier import DryRunVerifier
from nod.db.engine import make_session_factory
from nod.db.models import (
    AuditEvent,
    Contact,
    Lead,
    Message,
    Reply,
    Suppression,
)
from nod.domain.contacts_search import search_contacts
from nod.domain.drafting.compose import draft_due
from nod.domain.drafting.drafter import DryRunDrafter
from nod.domain.inbox import handle_incoming
from nod.domain.intake import take_leads
from nod.domain.review import approve, run_revision
from nod.domain.sending.send import send_due
from nod.logging_setup import setup_logging

BODY_SENTENCE = "Who is covering that work until the seat is filled"


def log_text(root: Path) -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in sorted(root.rglob("*.log*")))


def test_the_whole_dry_run_chain_logs_no_mail_text_or_lead_data(
    engine, db, tmp_path, clean_root_logger, frozen_clock, app_settings
) -> None:
    setup_logging(tmp_path, "worker")
    frozen_clock.set(NOW)
    mailbox = make_mailbox(db, ramp_start=RAMP_START)
    campaign = make_campaign(db, mailbox=mailbox, steps=((1, "A", 0),))
    make_lead(db, campaign=campaign)  # Brandco Accounting, Staff Accountant
    make_footer(db)
    db.commit()
    factory = make_session_factory(engine)
    settings = app_settings.model_copy(update={"dryrun_outbox": tmp_path / "outbox"})

    with factory() as session:
        assert take_leads(session, NOW)["created"] == 1
        session.commit()
    found = search_contacts(
        factory,
        DryRunContactProvider(),
        NOW,
        daily_cap=30,
        verifier=DryRunVerifier(),
        recorder=CallRecorder(factory),
    )
    assert found["found"] == 1
    assert draft_due(factory, DryRunDrafter(), NOW, unsubscribe_base_url=BASE_URL)["first"] == 1
    with factory() as session:
        assert run_revision(session, NOW)["to_review"] == 1
        session.commit()
    # The owner approves what waits in review, against the hash of the text they saw.
    with factory() as session:
        for message in session.scalars(select(Message).where(Message.status == "in_review")):
            approve(session, message.id, shown_hash=message.content_hash, actor="owner", now=NOW)
        session.commit()
    assert send_due(factory, settings=settings)["sent"] == 1
    with factory() as session:
        message = session.scalars(select(Message)).one()
        contact = session.get(Contact, message.contact_id)
        assert message.status == "sent"
        assert message.approved_by == "owner"
        subject = message.subject
        optout = IncomingMail(
            message_id_smtp="<optout-1@dry-run.invalid>",
            in_reply_to=message.message_id_smtp,
            from_address=contact.email,
            subject=f"Re: {subject}",
            text="Please unsubscribe me from this list.",
            received=NOW,
            ack_token="",
        )
        assert handle_incoming(session, optout, "unsubscribe", NOW) is not None
        session.commit()

    with factory() as session:
        assert session.scalars(select(Reply)).one().classification == "unsubscribe"
        assert session.scalars(select(Suppression)).all()
        lead = session.scalars(select(Lead)).one()
        assert (lead.status, lead.status_reason) == ("discarded", "unsubscribed")
        audit_text = json.dumps(list(session.scalars(select(AuditEvent.details))))
        audit_actions = set(session.scalars(select(AuditEvent.action)))
    logs = log_text(tmp_path)
    assert "nod.send" in logs  # the chain really logged, so the checks below can fail
    assert {"message.approved", "message.sent", "reply.received"} <= audit_actions

    needles = [
        "Brandco Accounting",
        "@dry-run.invalid",
        "Staff Accountant",
        subject,
        BODY_SENTENCE,
        "brandco",
    ]
    for haystack_name, haystack in (("log", logs), ("audit", audit_text)):
        for needle in needles:
            assert needle.lower() not in haystack.lower(), (
                f"{needle!r} leaked into the {haystack_name}"
            )

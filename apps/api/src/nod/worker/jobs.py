"""The jobs the worker runs. Each opens its own session(s) from the factory it is given."""

import logging
from collections.abc import Callable
from datetime import datetime

from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from nod.adapters.calls import CallRecorder
from nod.adapters.classifier import ReplyClassifier, build_classifier
from nod.adapters.contacts import ContactProvider, build_contact_provider
from nod.adapters.mail_reader import IncomingMail, MailReader, SentMail
from nod.adapters.verifier import DisabledVerifier, EmailVerifier, build_verifier
from nod.config import Settings
from nod.db.models import Mailbox
from nod.domain import operator
from nod.domain.contacts import FREE_PROVIDERS
from nod.domain.contacts_search import search_contacts
from nod.domain.drafting.compose import draft_due
from nod.domain.drafting.drafter import DisabledDrafter, Drafter, build_drafter
from nod.domain.health import check_health
from nod.domain.inbox import (
    SENT_ACTOR,
    handle_incoming,
    handle_sent,
    message_hash,
    record_mail_failure,
)
from nod.domain.intake import take_leads
from nod.domain.lead_import_contacts import apply_sheet_contacts
from nod.domain.mailboxes import reading_mailbox
from nod.domain.messages.assistant import ReplySigning
from nod.domain.replying import draft_replies
from nod.domain.review import run_revision
from nod.domain.sending.send import resolve_uncertain, send_due, sweep_stuck
from nod.worker.readers import MailboxReader, MailboxReaders
from nod.worker.scheduler import DailyAt, Every, Job, JobIncomplete, SessionFactory

log = logging.getLogger("nod.worker")

TAKE_LEADS_SECONDS = 3600
SEARCH_CONTACTS_SECONDS = 3600
DRAFT_SECONDS = 3600
REPLY_SECONDS = 300
SEND_SECONDS = 30
UNCERTAIN_SECONDS = 600
INBOX_SECONDS = 180
SENT_SECONDS = 180
SENT_ATTEMPTS = 3  # a sent mail that fails this many runs in a row is parked
INBOX_DEFERRALS = 5  # an incoming mail deferred this many runs in a row is parked next
DEFERRED_CAP = "deferred_cap"  # the audit's error code for such a mail
MAILBOX_FAILED = "mailbox_failed"  # a run that could not read one of several mailboxes
HEALTH_SECONDS = 3600
REVIEW_HOUR = 7
# What a run of the readers reports when there is no mailbox to read.
INBOX_EMPTY = {"received": 0, "stored": 0, "failed": 0, "deferred": 0}
SENT_EMPTY = {"received": 0, "attended": 0, "failed": 0}


def _take_leads(
    session_factory: SessionFactory,
    now: datetime,
    verifier: EmailVerifier,
    recorder: CallRecorder,
    test_recipients: tuple[str, ...],
) -> dict[str, int]:
    with session_factory() as db:
        counts = take_leads(db, now)
        db.commit()
        # The person a sheet row brought fills the lead's pending contact before any provider
        # is asked (the contact search runs after this job).
        sheet = apply_sheet_contacts(
            db, now, verifier=verifier, recorder=recorder, test_recipients=test_recipients
        )
        db.commit()
    return {**counts, "sheet_contacts": sheet["added"], "sheet_refused": sheet["refused"]}


def _search_contacts(
    session_factory: SessionFactory,
    now: datetime,
    provider: ContactProvider,
    daily_cap: int,
    verifier: EmailVerifier,
    recorder: CallRecorder,
) -> dict[str, int]:
    if isinstance(verifier, DisabledVerifier) and provider.name not in FREE_PROVIDERS:
        # No candidate could become ready, so a paid provider must not be asked.
        log.info("contact search skipped reason=verifier_disabled")
        return {"found": 0, "rejected": 0, "none": 0, "capped": 0}
    # No session is open here: the search opens a short one per step, never during a lookup.
    return search_contacts(
        session_factory, provider, now, daily_cap=daily_cap, verifier=verifier, recorder=recorder
    )


def _draft(
    session_factory: SessionFactory, now: datetime, drafter: Drafter, unsubscribe_base_url: str
) -> dict[str, int]:
    if isinstance(drafter, DisabledDrafter):
        return {"disabled": 1}
    return draft_due(session_factory, drafter, now, unsubscribe_base_url=unsubscribe_base_url)


def _answer(
    session_factory: SessionFactory, now: datetime, drafter: Drafter, signing: ReplySigning
) -> dict[str, int]:
    return draft_replies(session_factory, now, drafter, signing)


def _revision(session_factory: SessionFactory, now: datetime) -> dict[str, int]:
    with session_factory() as db:
        counts = run_revision(db, now)
        db.commit()
    return counts


def _inbox(
    session_factory: SessionFactory,
    now: datetime,
    reader: MailReader,
    classifier: ReplyClassifier,
    deferrals: dict[str, int] | None = None,
) -> dict[str, int]:
    """Handle each mail in its own transaction, so one failure loses no other mail.

    The reader is told a mail is done only after its commit: a crash in between reads
    it again, and `handle_incoming` stores a mail it has seen as a no-op. A mail that fails for
    its own reasons is parked, so it does not block the queue. A failure of the database (or of
    writing the audit row that records the parking) says nothing about the mail: it stays
    unconfirmed, is counted `deferred`, and the rest of the batch waits for the next tick.

    `deferrals` counts, per mail hash and in memory, the runs in a row that deferred it. A mail
    deferred `INBOX_DEFERRALS` times is parked the next time it fails (`mail.rejected` with the
    code `deferred_cap`): a statement timeout fails the same mail every run, and opt-outs behind
    it must not wait for ever. A restart starts the counts again.
    """
    deferrals = {} if deferrals is None else deferrals
    mails = reader.fetch_new()
    junk_bounces = getattr(reader, "fetch_junk_bounces", None)
    if junk_bounces is not None:  # a bounce filed as junk still stops the sequence
        mails = mails + junk_bounces()
    skipped = getattr(reader, "skipped_last_fetch", 0)
    if skipped:  # items the reader passed over for good (unreadable); it logged their hashes
        log.warning("inbox items skipped by the reader count=%d", skipped)
    stored = failed = deferred = 0
    for mail in mails:
        try:
            classification = classifier.classify(mail)  # a model call: no transaction is open
            with session_factory() as db:
                handled = handle_incoming(db, mail, classification, now)
                db.commit()
        except Exception as exc:
            # The type only: a database error's text can carry the mail's content.
            error = type(exc).__name__
            key = message_hash(mail.message_id_smtp)
            if _is_transient(exc) and deferrals.get(key, 0) < INBOX_DEFERRALS:
                log.warning("incoming mail deferred hash=%s error=%s", key, error)
                deferrals[key] = deferrals.get(key, 0) + 1
                deferred += 1
                break
            if _is_transient(exc):
                log.error("incoming mail deferred too often hash=%s error=%s", key, error)
                error = DEFERRED_CAP
            else:
                log.warning("incoming mail not handled error=%s", error)
            if not _park_incoming(session_factory, reader, mail, error):
                deferred += 1
                break
            deferrals.pop(key, None)
            failed += 1
            continue
        deferrals.pop(message_hash(mail.message_id_smtp), None)
        _settle(reader.ack, mail.ack_token, "ack")
        if handled is not None:
            stored += 1
    return {"received": len(mails), "stored": stored, "failed": failed, "deferred": deferred}


def _is_transient(exc: Exception) -> bool:
    """A failure of the database connection or server, not of the mail; a pool with no
    free connection is one too."""
    if isinstance(exc, OperationalError | InterfaceError | PoolTimeout):
        return True
    return isinstance(exc, DBAPIError) and exc.connection_invalidated


def _park_incoming(
    session_factory: SessionFactory, reader: MailReader, mail: IncomingMail, error: str
) -> bool:
    """Park a mail that failed and leave a trail: the audit row is committed on its own.

    False when the trail could not be written: the mail is then left unconfirmed, not parked.
    """
    try:
        with session_factory() as db:
            record_mail_failure(
                db, action="mail.rejected", message_id=mail.message_id_smtp, error=error
            )
            db.commit()
    except Exception as exc:
        log.error(
            "mail.rejected not audited hash=%s error=%s",
            message_hash(mail.message_id_smtp),
            type(exc).__name__,
        )
        return False
    _settle(reader.reject, mail.ack_token, "reject")
    return True


def _reported(counts: dict[str, int]) -> dict[str, int]:
    """A run of the inbox that deferred a mail is a failed run: the job's last run says so
    (`job_runs.last_ok` false, error `deferred`), and `run-job` exits 1."""
    if counts.get("deferred"):
        raise JobIncomplete("deferred", counts)
    return counts


def _settle(action: Callable[[str], None], token: str, name: str) -> None:
    """Tell the reader what became of a mail; a failure here only means it is read again."""
    try:
        action(token)
    except Exception as exc:
        log.warning("mail %s failed error=%s", name, type(exc).__name__)


def _skip_sent(session_factory: SessionFactory, mail: SentMail, error: str) -> None:
    with session_factory() as db:
        record_mail_failure(
            db,
            action="mail.sent_skipped",
            message_id=mail.message_id_smtp,
            error=error,
            actor=SENT_ACTOR,
        )
        db.commit()


def _each_mailbox(
    readers: MailboxReaders,
    run: Callable[[MailboxReader], dict[str, int]],
    empty: dict[str, int],
) -> dict[str, int]:
    """Run `run` for every mailbox's reader and add up what each did.

    A mailbox that cannot be read (its provider refuses, the network fails) must not stop the
    others: it is logged by id and error type, the rest are read, and the run is then reported as
    failed (`mailbox_failed`) with the counts of what was done. With a single reader its error is
    raised as it is, so the job's last error still names it.
    """
    current = readers.current()
    counts = dict(empty)
    failed = 0
    for entry in current:
        try:
            done = run(entry)
        except Exception as exc:
            if len(current) == 1:
                raise
            # The id and the type only: an error's text can carry an address.
            log.warning(
                "mailbox not read mailbox_id=%s error=%s", entry.mailbox_id, type(exc).__name__
            )
            failed += 1
            continue
        for key, value in done.items():
            counts[key] = counts.get(key, 0) + value
    if failed:
        raise JobIncomplete(MAILBOX_FAILED, {**counts, "mailboxes_failed": failed})
    return counts


def _sent(
    session_factory: SessionFactory,
    now: datetime,
    reader: MailReader,
    failures: dict[str, int],
    handled: set[str],
    mailbox_id: int | None = None,
) -> dict[str, int]:
    """Read what the owner sent by hand; each answered reply is attended, the agent leaves its
    thread.

    Each mail is handled in its own transaction. The cursor stops at the last mail before the first
    one that failed, so the mails behind it are read again; `handled` holds the hashes of those
    already dealt with, and they are not handled twice (a recipient-paired mail would attend the
    next older reply the second time). A mail that has failed `SENT_ATTEMPTS` runs in a row
    is parked, audited as `mail.sent_skipped`, and counts as dealt with. The failure counts and the
    `handled` set live in memory per worker process; an entry is dropped only when the cursor has
    passed its mail. A restart resets both: three more tries, and a re-read of the batch.

    `mailbox_id` is the mailbox whose Sent folder the reader reads and whose cursor is kept;
    without it, the reading mailbox (the dry-run folder).
    """
    with session_factory() as db:
        mailbox = reading_mailbox(db) if mailbox_id is None else db.get(Mailbox, mailbox_id)
        if mailbox is None:
            return {"received": 0, "attended": 0, "failed": 0}
        mailbox_id, cursor = mailbox.id, mailbox.sent_cursor
    mails, end_cursor = reader.fetch_sent_since(cursor)
    attended = failed = 0
    keep, blocked = cursor, False
    passed: list[str] = []
    for mail in mails:
        key = message_hash(mail.message_id_smtp)
        try:
            if key in handled:
                pass
            elif failures.get(key, 0) >= SENT_ATTEMPTS:
                _skip_sent(session_factory, mail, "RepeatedFailure")
                handled.add(key)
            else:
                with session_factory() as db:
                    attended += int(handle_sent(db, mail, now))
                    db.commit()
                handled.add(key)
        except Exception as exc:
            log.warning("sent mail not handled error=%s", type(exc).__name__)
            failures[key] = failures.get(key, 0) + 1
            failed += 1
            blocked = True
            continue
        if not blocked:
            keep = mail.cursor
            passed.append(key)
    if not blocked:
        keep = end_cursor  # also passes over files the reader could not parse
    if keep != cursor:
        with session_factory() as db:
            db.get(Mailbox, mailbox_id).sent_cursor = keep
            db.commit()
    for key in passed:  # the cursor is past these mails for good
        handled.discard(key)
        failures.pop(key, None)
    return {"received": len(mails), "attended": attended, "failed": failed}


def _uncertain(
    session_factory: SessionFactory, now: datetime, settings: Settings
) -> dict[str, int]:
    """Sweep what has sat `sending` too long into `uncertain`, then ask the sender about all."""
    with session_factory() as db:
        swept = sweep_stuck(db, now)
        db.commit()
    return {"swept": swept, **resolve_uncertain(session_factory, settings=settings)}


def _health(session_factory: SessionFactory, now: datetime) -> dict[str, int]:
    with session_factory() as db:
        counts = check_health(db, now)
        db.commit()
    return counts


def build_jobs(settings: Settings, session_factory: SessionFactory) -> list[Job]:
    """Every registered job, in the order a tick runs them (the order of JOB_NAMES).

    The inbox and the Sent folder come before sending, so an opt-out read in a tick is honoured
    by the sends of that same tick.
    """
    operator.configure(settings)
    recorder = CallRecorder(session_factory)
    provider = build_contact_provider(settings, recorder=recorder)
    daily_cap = settings.contact_search_daily_cap
    verifier = build_verifier(settings)
    drafter = build_drafter(settings, session_factory)
    unsubscribe_base_url = settings.unsubscribe_base_url
    jobs = [
        Job(
            "take_leads",
            Every(TAKE_LEADS_SECONDS),
            lambda factory, now: _take_leads(
                factory, now, verifier, recorder, settings.test_recipients
            ),
        ),
        Job(
            "find_contacts",
            Every(SEARCH_CONTACTS_SECONDS),
            lambda factory, now: _search_contacts(
                factory, now, provider, daily_cap, verifier, recorder
            ),
        ),
        Job(
            "draft",
            Every(DRAFT_SECONDS),
            lambda factory, now: _draft(factory, now, drafter, unsubscribe_base_url),
        ),
        Job("review", DailyAt(REVIEW_HOUR, 0, settings.timezone), _revision),
    ]
    if settings.mail_reader != "disabled":
        # One reader per mailbox of the provider (or the one dry-run folder), each with its own
        # cursors and its own memory of what failed.
        readers = MailboxReaders(settings, session_factory)
        classifier = build_classifier(settings, session_factory)
        jobs.append(
            Job(
                "inbox",
                Every(INBOX_SECONDS),
                lambda factory, now: _reported(
                    _each_mailbox(
                        readers,
                        lambda entry: _inbox(
                            factory, now, entry.reader, classifier, entry.inbox_deferrals
                        ),
                        INBOX_EMPTY,
                    )
                ),
            )
        )
        jobs.append(
            Job(
                "read_sent",
                Every(SENT_SECONDS),
                lambda factory, now: _each_mailbox(
                    readers,
                    lambda entry: _sent(
                        factory,
                        now,
                        entry.reader,
                        entry.sent_failures,
                        entry.sent_handled,
                        entry.mailbox_id,
                    ),
                    SENT_EMPTY,
                ),
            )
        )
    jobs += [
        Job(
            "send",
            Every(SEND_SECONDS),
            lambda factory, now: send_due(factory, settings=settings),
        ),
        Job(
            "resolve_uncertain",
            Every(UNCERTAIN_SECONDS),
            lambda factory, now: _uncertain(factory, now, settings),
        ),
        Job("health", Every(HEALTH_SECONDS), _health),
    ]
    signing = settings.reply_signing
    if settings.drafter != "disabled" and signing.configured:
        # The agent that answers replies runs only with a drafter and a name to sign with.
        jobs.append(
            Job(
                "answer",
                Every(REPLY_SECONDS),
                lambda factory, now: _answer(factory, now, drafter, signing),
            )
        )
    return jobs


JOB_NAMES = (
    "take_leads",
    "find_contacts",
    "draft",
    "review",
    "inbox",
    "read_sent",
    "send",
    "resolve_uncertain",
    "health",
    "answer",
)

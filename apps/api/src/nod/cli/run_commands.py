import argparse
import json
import logging
import signal
import threading
from collections.abc import Callable
from contextlib import suppress
from types import FrameType
from typing import Any
from urllib.parse import urlsplit

import uvicorn
from sqlalchemy import select
from sqlalchemy.orm import Session

from nod import __version__, clock
from nod.api.app import create_app
from nod.cli.errors import CliError
from nod.config import LOOPBACK_HOSTS, Settings, get_settings
from nod.db.engine import make_engine, make_session_factory
from nod.db.models import Mailbox
from nod.domain.legal.postal import postal_problem
from nod.domain.sending.mode import NOT_PUBLIC_HOST, unsubscribe_base_problem
from nod.domain.sending.send import recover_stuck
from nod.logging_setup import setup_logging
from nod.worker.jobs import JOB_NAMES, build_jobs
from nod.worker.main import run
from nod.worker.scheduler import run_job

log = logging.getLogger("nod.cli")
RENAMED_JOBS = {"sent": "read_sent", "uncertain": "resolve_uncertain"}
# SIGBREAK is Windows-only (Ctrl+Break); the other two exist on every platform.
STOP_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, name)
)


def warn_if_unsubscribe_is_loopback(settings: Settings) -> bool:
    """One warning at start-up while the footer's opt-out link would point at this machine."""
    host = urlsplit(settings.unsubscribe_base_url).hostname or ""
    if host.lower() not in LOOPBACK_HOSTS:
        return False
    log.warning(
        "unsubscribe_base_url points at a loopback host; set NOD_UNSUBSCRIBE_BASE_URL to the public"
        " address before any live sending"
    )
    return True


def refuse_live_with_unsafe_base(
    settings: Settings, session_factory: Callable[[], Session]
) -> None:
    """Refuse to start while a mailbox is `live` and the opt-out link could not work: loopback,
    not https, or on a host other than NOD_PUBLIC_HOST.

    The mailbox ids only go into the message: no address, no URL.
    """
    problem = unsubscribe_base_problem(settings.unsubscribe_base_url, settings.public_host)
    if problem is None:
        return
    with session_factory() as db:
        live_ids = list(db.scalars(select(Mailbox.id).where(Mailbox.send_mode == "live")))
    if not live_ids:
        return
    why = (
        "is not on NOD_PUBLIC_HOST; set it to https:// plus that host"
        if problem == NOT_PUBLIC_HOST
        else "is loopback or not https; set it to the public https address"
    )
    raise CliError(
        f"mailbox(es) {', '.join(map(str, live_ids))} are live but NOD_UNSUBSCRIBE_BASE_URL"
        f" {why} before starting"
    )


def refuse_live_without_signing_and_address(
    settings: Settings, session_factory: Callable[[], Session]
) -> None:
    """Refuse to start while a mailbox is `live` and the postal address is missing or a
    placeholder, the owner has no name, or a live mailbox has no assistant name.

    The message names the mailbox ids and the variable to set; never an address or a name.
    """
    address_missing = postal_problem(settings.postal_address) is not None
    signing = settings.reply_signing
    with session_factory() as db:
        live = list(
            db.execute(select(Mailbox.id, Mailbox.address).where(Mailbox.send_mode == "live"))
        )
    if not live:
        return
    if address_missing:
        ids, variable = [row.id for row in live], "NOD_POSTAL_ADDRESS"
        why = "is missing or still holds a placeholder; set the real street and ZIP"
    elif signing.owner_name is None:
        ids, variable = [row.id for row in live], "NOD_OWNER_NAME"
        why = "is not set; the reply agent names the person it works for"
    else:
        ids = [row.id for row in live if signing.name_for(row.address) is None]
        variable = "NOD_ASSISTANT_NAME"
        why = "has no name for them; set a name for every live mailbox"
    if ids:
        raise CliError(
            f"mailbox(es) {', '.join(map(str, ids))} are live but {variable} {why} before starting"
        )


def register(sub: argparse._SubParsersAction) -> None:
    sub.add_parser("serve", help="Run the API and web app on 127.0.0.1:8400").set_defaults(
        handler=serve
    )
    sub.add_parser("worker", help="Run the background worker").set_defaults(handler=worker)
    run_job_parser = sub.add_parser("run-job", help="Run one worker job once and print its counts")
    run_job_parser.add_argument("name", help=f"One of: {', '.join(JOB_NAMES)}")
    run_job_parser.set_defaults(handler=run_one_job)


def refuse_unsafe_live(settings: Settings, session_factory: Callable[[], Session]) -> None:
    """Every start-up refusal for a live mailbox, in order: the opt-out link, then the address
    and the assistant names."""
    refuse_live_with_unsafe_base(settings, session_factory)
    refuse_live_without_signing_and_address(settings, session_factory)


def _refuse_unsafe_live(settings: Settings) -> None:
    engine = make_engine(settings.database_url)
    try:
        refuse_unsafe_live(settings, make_session_factory(engine))
    finally:
        engine.dispose()


def serve(_args: argparse.Namespace) -> int:
    settings = get_settings()
    setup_logging(settings.log_dir, "api")
    warn_if_unsubscribe_is_loopback(settings)
    _refuse_unsafe_live(settings)
    uvicorn.run(
        create_app(settings),
        host=settings.bind_host,
        port=settings.bind_port,
        log_config=None,
        proxy_headers=False,
        server_header=False,
    )
    return 0


def _install_stop_handlers(stop: threading.Event) -> dict[int, Any]:
    """Make the stop signals set `stop`, so the loop ends after its current slice."""

    def request_stop(_signum: int, _frame: FrameType | None) -> None:
        stop.set()

    return {sig: signal.signal(sig, request_stop) for sig in STOP_SIGNALS}


def _restore_handlers(previous: dict[int, Any]) -> None:
    for sig, handler in previous.items():
        signal.signal(sig, signal.SIG_DFL if handler is None else handler)


def _recover_stuck_sends(session_factory: Any) -> None:
    """A message left `sending` by a stopped worker must never be sent again: mark it uncertain.

    A failure here is logged and the worker still starts: such messages are only ever claimed from
    `scheduled`, so leaving them as they are cannot cause a second send.
    """
    try:
        with session_factory() as db:
            count = recover_stuck(db, clock.now())
            db.commit()
    except Exception:
        log.exception("could not recover stuck messages")
        return
    log.info("Recovered %d stuck message(s)", count)


def worker(_args: argparse.Namespace) -> int:
    settings = get_settings()
    setup_logging(settings.log_dir, "worker")
    warn_if_unsubscribe_is_loopback(settings)
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)
    try:
        refuse_unsafe_live(settings, session_factory)
    except Exception:
        engine.dispose()
        raise
    stop = threading.Event()
    log.info("Worker %s started", __version__)
    previous = _install_stop_handlers(stop)
    try:
        _recover_stuck_sends(session_factory)
        # Fallback only: the stop handlers normally turn Ctrl+C into a clean stop before it raises.
        with suppress(KeyboardInterrupt):
            run(
                session_factory,
                version=__version__,
                beat_seconds=settings.worker_beat_seconds,
                stop=stop,
                jobs=build_jobs(settings, session_factory),
            )
    finally:
        _restore_handlers(previous)
        log.info("Worker stopping")
        engine.dispose()
    return 0


def unknown_job_message(name: str) -> str:
    """The refusal for a job name nobody registered, with the new name of a renamed one."""
    renamed = RENAMED_JOBS.get(name)
    hint = f"; did you mean {renamed}?" if renamed else ""
    return f"unknown job {name!r}{hint} known jobs: {', '.join(JOB_NAMES)}"


def run_one_job(args: argparse.Namespace) -> int:
    """Run one job now, whatever its schedule; print its counts as JSON. 1 if it failed."""
    if args.name not in JOB_NAMES:
        raise CliError(unknown_job_message(args.name))
    settings = get_settings()
    # Logs go to run-job.log and to stderr through the scrubbing formatter; stdout stays the JSON.
    setup_logging(settings.log_dir, "run-job")
    engine = make_engine(settings.database_url)
    try:
        session_factory = make_session_factory(engine)
        refuse_unsafe_live(settings, session_factory)
        job = next((j for j in build_jobs(settings, session_factory) if j.name == args.name), None)
        if job is None:
            raise CliError(f"job {args.name!r} is not enabled by this configuration")
        outcome = run_job(session_factory, job, clock.now())
    finally:
        engine.dispose()
    print(json.dumps(outcome.counts))
    return 0 if outcome.ok else 1

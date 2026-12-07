"""The send-path world: one mailbox, one campaign, one footer, due approved messages.

Shared by the send, inbox and health tests; `world` is registered in conftest.py.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from fixtures.pipeline import (
    make_campaign,
    make_contact,
    make_footer,
    make_lead,
    make_mailbox,
    make_message,
)
from nod.config import Settings
from nod.db.engine import make_session_factory
from nod.db.models import (
    AuditEvent,
    Campaign,
    Contact,
    Footer,
    Mailbox,
    Message,
    SendCounter,
)
from nod.domain import autonomy, control
from nod.domain.sending.send import (
    send_due,
)

NOW = datetime(2026, 11, 3, 18, 0, tzinfo=UTC)  # Tuesday 12:00 in Chicago
CHICAGO = ZoneInfo("America/Chicago")
LOCAL_DAY = date(2026, 11, 3)
RAMP_START = date(2026, 9, 1)  # more than 28 days before NOW, so the cap is the mailbox limit


@dataclass
class World:
    db: Session
    engine: object
    mailbox: Mailbox
    campaign: Campaign
    footer: Footer
    settings: Settings
    count: int = 0

    @property
    def factory(self):
        return make_session_factory(self.engine)

    def message(
        self,
        *,
        step_number: int = 1,
        status: str = "scheduled",
        approved_by: str = "owner",
        **fields,
    ) -> Message:
        """A due, approved message of a fresh contact."""
        self.count += 1
        lead_id = make_lead(self.db, campaign=self.campaign, company=f"Brandco {self.count}").id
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
            footer=self.footer,
            approved_by=approved_by,
        )
        message.status = status  # the factory inserts it "approved"; scheduling is set here
        message.scheduled_for = NOW - timedelta(minutes=100 - self.count)
        for name, value in fields.items():
            setattr(message, name, value)
        self.db.commit()
        return message

    def contact_of(self, message: Message) -> Contact:
        return self.db.get(Contact, message.contact_id)

    def sql(self, statement: str, **params) -> None:
        self.db.execute(text(statement), params)
        self.db.commit()

    def tick(self, **kwargs) -> dict[str, int]:
        return send_due(self.factory, settings=self.settings, **kwargs)

    def stored(self, message: Message) -> Message:
        with self.factory() as fresh:
            return fresh.get(Message, message.id)

    def mailbox_row(self) -> Mailbox:
        with self.factory() as fresh:
            return fresh.get(Mailbox, self.mailbox.id)

    def counter(self, local_day: date = LOCAL_DAY) -> int:
        with self.factory() as fresh:
            return (
                fresh.scalar(
                    select(SendCounter.sent).where(
                        SendCounter.mailbox_id == self.mailbox.id,
                        SendCounter.local_date == local_day,
                    )
                )
                or 0
            )

    def set_counter(self, value: int) -> None:
        self.db.add(SendCounter(mailbox_id=self.mailbox.id, local_date=LOCAL_DAY, sent=value))
        self.db.commit()

    def open_gate(self) -> None:
        for item in control.list_gate_items(self.db):
            control.set_gate_item(self.db, item.code, done=True, note="checked", actor="owner")
        self.db.commit()

    def emls(self) -> list[Path]:
        outbox = self.settings.dryrun_outbox
        return sorted(outbox.glob("*.eml")) if outbox.exists() else []

    def audit_actions(self) -> list[str]:
        with self.factory() as fresh:
            return list(fresh.scalars(select(AuditEvent.action).order_by(AuditEvent.id)))


@pytest.fixture
def world(engine, db, frozen_clock, app_settings, tmp_path) -> World:
    frozen_clock.set(NOW)
    mailbox = make_mailbox(db, ramp_start=RAMP_START)
    campaign = make_campaign(db, mailbox=mailbox)
    footer = make_footer(db)
    db.commit()
    settings = app_settings.model_copy(update={"dryrun_outbox": tmp_path / "outbox"})
    return World(db, engine, mailbox, campaign, footer, settings)


def go_autonomous(db: Session) -> None:
    for _ in range(autonomy.CLEAN_APPROVALS_FOR_AUTONOMOUS):
        autonomy.record_owner_approval(
            db, action=autonomy.SEND_ACTION, corrected=False, actor="owner", now=NOW
        )
    autonomy.promote(db, autonomy.SEND_ACTION, actor="owner", now=NOW)
    db.commit()


def run_in_threads(count: int, target: Callable[[], object]) -> list[object]:
    barrier = threading.Barrier(count)
    results: list[object] = [None] * count
    errors: list[BaseException] = []

    def runner(index: int) -> None:
        try:
            barrier.wait(timeout=10)
            results[index] = target()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=runner, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads), "a worker thread hung"
    if errors:
        raise errors[0]
    return results


@dataclass
class ScriptedSender:
    """Answers every send with `result` (raising it when it is an exception)."""

    result: object
    sent: int = 0

    def send(self, email):
        self.sent += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def find_sent(self, probe):
        return None


def scripted(sender: ScriptedSender):
    return lambda _mode, *, gate_complete, outbox, settings=None, mailbox=None: sender

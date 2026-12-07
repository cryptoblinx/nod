"""Global pause and the live-sending gate. Callers commit."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from nod import clock
from nod.config import Settings
from nod.db.models.control import AppSettings, GateItem
from nod.domain import audit
from nod.domain.legal.footer import current_footer
from nod.domain.legal.postal import footer_address_problem, postal_problem

NOTE_REQUIRED = "Add a note saying how this was confirmed."
# G3 is the item that confirms the footer carries the sender's real postal address.
POSTAL_GATE_CODE = "G3"
POSTAL_ADDRESS_BLOCKER = "postal_address"
FOOTER_ADDRESS_BLOCKER = "footer_address"


class GateNoteRequired(ValueError):
    pass


class UnknownGateItem(KeyError):
    pass


class GateBlocked(ValueError):
    """An item cannot be ticked yet; `code` says what is missing, never the configured value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def check_gate_blocker(
    code: str, *, done: bool, settings: Settings, db: Session | None = None
) -> None:
    """G3 cannot be ticked while NOD_POSTAL_ADDRESS is missing or a placeholder, nor
    while the footer in force carries an address that is not a full one.

    Unticking is never blocked. Raises GateBlocked("postal_address") or ("footer_address").
    """
    if code != POSTAL_GATE_CODE or not done:
        return
    if postal_problem(settings.postal_address) is not None:
        raise GateBlocked(POSTAL_ADDRESS_BLOCKER)
    footer = None if db is None else current_footer(db, clock.now())
    if footer is not None and footer_address_problem(footer.postal_address) is not None:
        raise GateBlocked(FOOTER_ADDRESS_BLOCKER)


def get_app_settings(db: Session) -> AppSettings:
    row = db.get(AppSettings, 1)
    if row is None:
        raise RuntimeError("settings row missing - run `nod migrate`")
    return row


def set_global_pause(db: Session, *, paused: bool, reason: str | None, actor: str) -> AppSettings:
    row = get_app_settings(db)
    if row.global_pause == paused:
        return row
    row.global_pause = paused
    row.global_pause_reason = (reason or "").strip() or None if paused else None
    row.updated_at = clock.now()
    audit.record(
        db,
        actor=actor,
        action="control.global_pause" if paused else "control.global_resume",
        entity="settings",
        entity_id=1,
        details={"reason": row.global_pause_reason} if paused else {},
    )
    return row


def list_gate_items(db: Session) -> list[GateItem]:
    return list(db.scalars(select(GateItem).order_by(GateItem.position)))


def all_done(items: Sequence[GateItem]) -> bool:
    """The one rule that unlocks live sending: a non-empty gate with every item done."""
    return bool(items) and all(item.done for item in items)


def gate_complete(db: Session) -> bool:
    return all_done(list_gate_items(db))


def set_gate_item(db: Session, code: str, *, done: bool, note: str | None, actor: str) -> GateItem:
    item = db.get(GateItem, code)
    if item is None:
        raise UnknownGateItem(code)
    cleaned = (note or "").strip() or None
    if done and cleaned is None:
        raise GateNoteRequired(NOTE_REQUIRED)
    item.done = done
    item.done_at = clock.now() if done else None
    item.note = cleaned if done else None
    audit.record(
        db,
        actor=actor,
        action="gate.checked" if done else "gate.unchecked",
        entity="gate_item",
        entity_id=code,
        details={"note": item.note} if done else {},
    )
    return item

"""Audit trail. record() adds to the caller's transaction; the caller commits."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from nod import clock
from nod.db.models.audit import AuditEvent

MAX_PAGE_SIZE = 200
# A detail key is refused when its lowercased name contains any of these fragments, at any depth.
# Only key names are inspected, never values.
FORBIDDEN_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "pwd",
    "token",
    "secret",
    "body",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "body",
    "subject",
    "body",
    "email",
)


@dataclass(frozen=True)
class AuditPage:
    items: list[AuditEvent]
    total: int
    limit: int
    offset: int


def _secret_shaped_keys(value: Any) -> set[str]:
    """Return the key names, at any depth of dicts and lists, that look like secrets or bodies."""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, nested in value.items():
            name = str(key)
            if any(fragment in name.lower() for fragment in FORBIDDEN_KEY_FRAGMENTS):
                found.add(name)
            found |= _secret_shaped_keys(nested)
    elif isinstance(value, list | tuple):
        for item in value:
            found |= _secret_shaped_keys(item)
    return found


def record(
    db: Session,
    *,
    actor: str,
    action: str,
    entity: str | None = None,
    entity_id: str | int | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    details = dict(details or {})
    forbidden = _secret_shaped_keys(details)
    if forbidden:
        raise ValueError(f"audit details must not contain {sorted(forbidden)}")
    event = AuditEvent(
        at=clock.now(),
        actor=actor,
        action=action,
        entity=entity,
        entity_id=None if entity_id is None else str(entity_id),
        details=details,
    )
    db.add(event)
    db.flush()
    return event


def list_events(
    db: Session,
    *,
    action: str | None = None,
    actor: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> AuditPage:
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    offset = max(0, offset)
    query = select(AuditEvent)
    if action:
        query = query.where(AuditEvent.action == action)
    if actor:
        query = query.where(AuditEvent.actor == actor)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(
        query.order_by(AuditEvent.at.desc(), AuditEvent.id.desc()).limit(limit).offset(offset)
    ).all()
    return AuditPage(items=list(items), total=total, limit=limit, offset=offset)

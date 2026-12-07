"""Suppression list: who must never be written to again. Callers commit."""

from dataclasses import dataclass

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from nod.db.models import Suppression
from nod.domain import audit
from nod.domain.legal.addresses import (
    MAX_ADDRESS_LENGTH,
    is_valid_address,
    is_valid_domain,
)

FREE_MAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "yahoo.com",
        "icloud.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
    }
)


@dataclass(frozen=True)
class SuppressionHit:
    kind: str
    suppression_id: int


def normalize_email(value: str) -> str:
    return value.strip().lower()


def email_domain(email: str) -> str:
    """The part after the "@", without a trailing root dot (`firm.de.` is `firm.de`)."""
    return normalize_email(email).rpartition("@")[2].rstrip(".")


def _domain_and_parents(domain: str) -> list[str]:
    """`eu.brandco.example.com` -> itself, `brandco.example.com`, `example.com`, `com`."""
    labels = domain.split(".")
    return [".".join(labels[i:]) for i in range(len(labels))]


def find_suppression(db: Session, email: str) -> SuppressionHit | None:
    """The suppression row that covers this address: the exact email, or its domain or a parent."""
    address = normalize_email(email)
    domains = _domain_and_parents(email_domain(address))
    row = db.scalars(
        select(Suppression)
        .where(
            or_(
                and_(Suppression.kind == "email", Suppression.value == address),
                and_(Suppression.kind == "domain", Suppression.value.in_(domains)),
            )
        )
        .order_by(Suppression.id)
        .limit(1)
    ).first()
    return None if row is None else SuppressionHit(row.kind, row.id)


def suppress(
    db: Session, *, kind: str, value: str, reason: str, source: str, actor: str
) -> Suppression:
    """Add a row; asking twice for the same (kind, value) keeps the first one."""
    normalized = normalize_email(value)
    inserted = db.scalar(
        insert(Suppression)
        .values(kind=kind, value=normalized, reason=reason, source=source)
        .on_conflict_do_nothing(index_elements=["kind", "value"])
        .returning(Suppression.id)
    )
    row = db.scalars(
        select(Suppression).where(Suppression.kind == kind, Suppression.value == normalized)
    ).one()
    if inserted is not None:
        audit.record(
            db,
            actor=actor,
            action="suppression.added",
            entity="suppression",
            entity_id=row.id,
            details={"suppression_id": row.id, "kind": kind, "reason": reason, "source": source},
        )
    return row


def suppress_opt_out(
    db: Session, email: str, *, reason: str, source: str, actor: str
) -> list[Suppression]:
    """Suppress the address and, unless it is a free-mail provider, its whole domain."""
    address = normalize_email(email)
    rows = [suppress(db, kind="email", value=address, reason=reason, source=source, actor=actor)]
    domain = email_domain(address)
    if domain and domain not in FREE_MAIL_DOMAINS:
        rows.append(
            suppress(db, kind="domain", value=domain, reason=reason, source=source, actor=actor)
        )
    return rows


MAX_VALUE_LENGTH = MAX_ADDRESS_LENGTH
MAX_IMPORT_LINES = 5000
MANUAL_REASON = "manual"
WEB_SOURCE = "web"


@dataclass(frozen=True)
class SuppressionPage:
    items: list[Suppression]
    total: int


@dataclass(frozen=True)
class ImportResult:
    added: int
    existing: int
    invalid: int


class TooManyLines(ValueError):
    pass


def classify(raw: str) -> tuple[str, str] | None:
    """`(kind, normalized value)`: an email when it has an "@", else a domain; None if neither."""
    value = normalize_email(raw)
    if not value or len(value) > MAX_VALUE_LENGTH:
        return None
    if "@" in value:
        return ("email", value) if is_valid_address(value) else None
    return ("domain", value) if is_valid_domain(value) else None


def _exists(db: Session, kind: str, value: str) -> bool:
    return (
        db.scalar(
            select(Suppression.id).where(Suppression.kind == kind, Suppression.value == value)
        )
        is not None
    )


def add_manual(db: Session, value: str, *, actor: str) -> Suppression:
    """The owner's own entry. ValueError when the value is neither an email nor a domain."""
    classified = classify(value)
    if classified is None:
        raise ValueError("Enter a valid email address or domain.")
    return suppress(
        db,
        kind=classified[0],
        value=classified[1],
        reason=MANUAL_REASON,
        source=WEB_SOURCE,
        actor=actor,
    )


def import_values(db: Session, text: str, *, actor: str) -> ImportResult:
    """One value per line (trimmed; blank lines ignored). The audit keeps counts, never a value."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) > MAX_IMPORT_LINES:
        raise TooManyLines(f"Import at most {MAX_IMPORT_LINES} lines at a time.")
    added = existing = invalid = 0
    for line in lines:
        classified = classify(line)
        if classified is None:
            invalid += 1
        elif _exists(db, *classified):
            existing += 1
        else:
            suppress(
                db,
                kind=classified[0],
                value=classified[1],
                reason=MANUAL_REASON,
                source=WEB_SOURCE,
                actor=actor,
            )
            added += 1
    audit.record(
        db,
        actor=actor,
        action="suppression.imported",
        entity="suppression",
        details={"added": added, "existing": existing, "invalid": invalid},
    )
    return ImportResult(added=added, existing=existing, invalid=invalid)


def search(db: Session, q: str | None, *, limit: int, offset: int) -> SuppressionPage:
    """Rows whose value contains the fragment (any case; `%` and `_` are literal), newest first."""
    query = select(Suppression)
    fragment = (q or "").strip()
    if fragment:
        query = query.where(Suppression.value.icontains(fragment, autoescape=True))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(query.order_by(Suppression.id.desc()).limit(limit).offset(offset)).all()
    return SuppressionPage(items=list(items), total=total)

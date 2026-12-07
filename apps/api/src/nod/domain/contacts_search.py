"""The hourly search for each pending contact's decision-maker.

Nothing that waits on the network runs inside a database transaction. For each contact: a short
read-only transaction screens the candidates against the rules, the provider and the verifier work
with no session open, and a short transaction locks the row, re-checks it is still to be asked and
writes the verdicts. Every step commits itself.

Logs carry ids, codes and counts, never an address.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from nod.adapters.calls import CallRecorder
from nod.adapters.contacts import (
    ContactProvider,
    FoundContact,
    ProviderUnavailable,
    SiteUnreachable,
)
from nod.adapters.verifier import DisabledVerifier, EmailVerifier, Verification
from nod.db.models import Campaign, Contact
from nod.domain import operator
from nod.domain.contacts import (
    DOUBTFUL,
    EXHAUSTED_REASON,
    FREE_PROVIDERS,
    MANUAL,
    MAX_SEARCH_ATTEMPTS,
    NO_DECISION_MAKER_REASON,
    PARKED_REASONS,
    PENDING,
    READY,
    SITE_UNREACHABLE_REASON,
    apply_verdict,
    check_candidate,
)
from nod.domain.contacts_verification import run_verifier
from nod.domain.drafting.drafter import LeadContext
from nod.domain.leads import lead_context

log = logging.getLogger("nod.contacts")

SessionFactory = Callable[[], Session]
# A verdict after which the remaining candidates are not tried: deliverable, or catch-all (the
# owner).
STOPPING_VERDICTS = (Verification.DELIVERABLE, Verification.CATCH_ALL)


def _cap_day_bounds(now: datetime) -> tuple[datetime, datetime]:
    zone = operator.day_zone()
    local_day: date = now.astimezone(zone).date()
    start = datetime.combine(local_day, time.min, tzinfo=zone)
    end = datetime.combine(local_day + timedelta(days=1), time.min, tzinfo=zone)
    return start, end


def _provider_lookups_today(db: Session, now: datetime) -> int:
    """Contacts a provider was asked about today: filled, waiting on the owner or parked."""
    start, end = _cap_day_bounds(now)
    asked = or_(
        and_(Contact.status.in_((READY, DOUBTFUL)), Contact.source != MANUAL),
        and_(
            Contact.status == PENDING,
            Contact.rejection_reason.in_((*PARKED_REASONS, EXHAUSTED_REASON)),
        ),
    )
    return (
        db.scalar(
            select(func.count())
            .select_from(Contact)
            .where(asked, Contact.updated_at >= start, Contact.updated_at < end)
        )
        or 0
    )


def _pending_not_asked_today(db: Session, now: datetime) -> list[Contact]:
    """Pending contacts to ask, never-asked first and then the parked ones, each by age.

    Left out: contacts parked today (ask once a day, not hourly) and exhausted ones (never again).
    """
    start, _ = _cap_day_bounds(now)
    return list(
        db.scalars(
            select(Contact)
            .where(
                Contact.status == PENDING,
                or_(
                    Contact.rejection_reason.is_(None),
                    and_(Contact.rejection_reason.in_(PARKED_REASONS), Contact.updated_at < start),
                ),
            )
            .order_by(Contact.rejection_reason.is_not(None), Contact.id)
        )
    )


def _count_attempt(
    db: Session, contact: Contact, now: datetime, *, reason: str | None = None
) -> None:
    """One more asked lookup; the last allowed one that left the contact pending ends the search.

    Plain UPDATEs with an explicit `updated_at`: assigning the clock value the row already holds
    would not count as a change, and the column's onupdate would stamp the database clock instead.
    The increment happens in SQL; `reason` parks the contact for the day. Exhaustion is guarded by
    the pending state, so a contact that just became ready is never marked.
    """
    values: dict[str, object] = {
        "search_attempts": Contact.search_attempts + 1,
        "updated_at": now,
    }
    if reason is not None:
        values["rejection_reason"] = reason
    db.execute(update(Contact).where(Contact.id == contact.id).values(**values))
    db.execute(
        update(Contact)
        .where(
            Contact.id == contact.id,
            Contact.status == PENDING,
            Contact.search_attempts >= MAX_SEARCH_ATTEMPTS,
        )
        .values(rejection_reason=EXHAUSTED_REASON)
    )
    db.refresh(contact)


@dataclass(frozen=True)
class _Lookup:
    """What one provider lookup needs, read in a short transaction so none is open during it."""

    contact_id: int
    lead: LeadContext
    target_title: str | None


@dataclass(frozen=True)
class _Checked:
    """A candidate that passed the rules and has its verdict (`verified` False: no verifier)."""

    found: FoundContact
    verdict: Verification
    verified: bool


def _plan_lookups(
    db: Session, now: datetime, daily_cap: int, *, paid: bool, counts: dict[str, int]
) -> list[_Lookup]:
    """The contacts to ask in this run: never-asked first, as many as the day's cap still allows."""
    pending = _pending_not_asked_today(db, now)
    remaining = daily_cap - _provider_lookups_today(db, now)
    title_by_campaign: dict[int, str | None] = {}
    plan: list[_Lookup] = []
    for index, contact in enumerate(pending):
        if remaining <= 0 or (paid and len(plan) >= remaining):
            counts["capped"] = len(pending) - index
            break
        lead = lead_context(db, contact.lead_id)
        if lead is None:
            counts["none"] += 1
            continue
        if contact.campaign_id not in title_by_campaign:
            campaign = db.get(Campaign, contact.campaign_id)
            title_by_campaign[contact.campaign_id] = campaign.target_title if campaign else None
        plan.append(_Lookup(contact.id, lead, title_by_campaign[contact.campaign_id]))
    return plan


def _screen(
    session_factory: SessionFactory, contact_id: int, candidates: list[FoundContact]
) -> list[tuple[FoundContact, str]]:
    """The candidates no rule refuses (region, source, suppression, duplicate) with their
    normalized address, in a read-only transaction."""
    allowed: list[tuple[FoundContact, str]] = []
    with session_factory() as db:
        for candidate in candidates:
            try:
                email = check_candidate(db, candidate, own_id=contact_id)
            except ValueError:  # a refused rule (ContactRejected) or an address of a bad shape
                continue
            allowed.append((candidate, email))
        db.rollback()
    return allowed


def _verify(
    screened: list[tuple[FoundContact, str]], verifier: EmailVerifier, recorder: CallRecorder
) -> list[_Checked]:
    """Ask the verifier about each candidate in order, with no session open.

    Stops at the first deliverable or catch-all one. Without a verifier nothing is asked and the
    first candidate stands for all of them. Each verifier call leaves one recorded row.
    """
    checked: list[_Checked] = []
    for candidate, email in screened:
        if isinstance(verifier, DisabledVerifier):
            return [_Checked(candidate, Verification.UNKNOWN, verified=False)]
        verdict = run_verifier(verifier, recorder, email)
        checked.append(_Checked(candidate, verdict, verified=True))
        if verdict in STOPPING_VERDICTS:
            break
    return checked


def _lock_if_still_to_ask(db: Session, contact_id: int, now: datetime) -> Contact | None:
    """The contact, locked, when it is still pending and not asked today; else None.

    Another worker or the owner may have touched it while the provider and the verifier were
    working.
    """
    contact = db.get(Contact, contact_id, with_for_update=True, populate_existing=True)
    if contact is None or contact.status != PENDING:
        return None
    if contact.rejection_reason is None:
        return contact
    start, _ = _cap_day_bounds(now)
    if contact.rejection_reason in PARKED_REASONS and contact.updated_at < start:
        return contact
    return None


def _write_verdicts(
    db: Session, contact: Contact, checked: list[_Checked], *, actor: str, now: datetime
) -> tuple[bool, bool]:
    """Write the verdicts under the lock. Returns (found, reached_a_verdict).

    The rules are checked again here: an address may have been taken or suppressed meanwhile.
    """
    reached = False
    for item in checked:
        try:
            email = check_candidate(db, item.found, own_id=contact.id)
        except ValueError:
            continue
        reached = True
        state = apply_verdict(
            db,
            contact,
            item.found,
            email,
            item.verdict,
            verified=item.verified,
            actor=actor,
            now=now,
        )
        if state != PENDING:
            return True, True
    return False, reached


def _apply_lookup(
    session_factory: SessionFactory,
    lookup: _Lookup,
    checked: list[_Checked],
    *,
    had_candidates: bool,
    reason: str | None,
    provider: ContactProvider,
    now: datetime,
    counts: dict[str, int],
) -> bool:
    """Apply a lookup in one short transaction that only writes. False when the contact moved on."""
    with session_factory() as db:
        contact = _lock_if_still_to_ask(db, lookup.contact_id, now)
        if contact is None:
            return False
        found, reached = _write_verdicts(
            db, contact, checked, actor=f"provider:{provider.name}", now=now
        )
        counts["found" if found else "rejected" if had_candidates else "none"] += 1
        if provider.name not in FREE_PROVIDERS or reached:
            unusable = None if found or reached else (reason or NO_DECISION_MAKER_REASON)
            _count_attempt(db, contact, now, reason=unusable)
        db.commit()
    return True


def search_contacts(
    session_factory: SessionFactory,
    provider: ContactProvider,
    now: datetime,
    *,
    daily_cap: int,
    verifier: EmailVerifier,
    recorder: CallRecorder,
) -> dict[str, int]:
    """Ask the provider for each pending contact's decision-maker, never-asked first, then by age.

    No database transaction is open while the provider or the verifier work (they read the web and
    call a model or a service). One short transaction plans the run; per contact, the provider and
    the verifier run with no session, and one short transaction locks the row, re-checks it is
    still to be asked and writes the verdicts. The caller must not hold a transaction either.

    Every candidate goes through the verifier, in order, stopping at the first
    deliverable or catch-all one. A lookup of a paid provider (anything but `manual` and
    `disabled`) counts toward the cap on this date of the operator's time zone and toward the
    contact's attempts
    whatever it returns; contacts left untouched because the cap was reached are `capped`. A lookup
    that finds nobody usable parks the contact for the day as `no_decision_maker`, and one whose
    site could not be read at all as `site_unreachable`; a rejected or undeliverable candidate
    leaves it parked as well. A parked contact is asked again the next day (after the
    never-asked ones) until it has failed three times (`verification_exhausted`). A doubtful
    candidate counts as found. A provider that is unavailable (our model provider is down) ends the
    run:
    that contact and the rest stay untouched and nothing is counted.
    """
    counts = {"found": 0, "rejected": 0, "none": 0, "capped": 0}
    paid = provider.name not in FREE_PROVIDERS
    with session_factory() as db:
        plan = _plan_lookups(db, now, daily_cap, paid=paid, counts=counts)
        db.rollback()  # read-only: end the transaction before the first lookup
    for lookup in plan:
        reason = None
        try:
            candidates = provider.find(lookup.lead, lookup.target_title)
        except ProviderUnavailable:
            log.warning("contact search aborted reason=provider_unavailable")
            break
        except SiteUnreachable:
            candidates, reason = [], SITE_UNREACHABLE_REASON
        screened = _screen(session_factory, lookup.contact_id, candidates) if candidates else []
        checked = _verify(screened, verifier, recorder)
        if not _apply_lookup(
            session_factory,
            lookup,
            checked,
            had_candidates=bool(candidates),
            reason=reason,
            provider=provider,
            now=now,
            counts=counts,
        ):
            log.info("contact skipped contact_id=%d reason=changed_meanwhile", lookup.contact_id)
    log.info(
        "contact search provider=%s found=%d rejected=%d none=%d capped=%d",
        provider.name,
        counts["found"],
        counts["rejected"],
        counts["none"],
        counts["capped"],
    )
    return counts

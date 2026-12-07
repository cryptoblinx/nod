"""The owner's own leads, uploaded as a sheet from the panel: what each row is worth, and saving it.

Saving a sheet creates nod's own leads (`leads`, status `qualified`, origin `import`) in the chosen
campaign; nod's intake then gives each one its contact. Only job postings are taken:
each row is a company with the posting that is the reason to write to it.

The preview and the save run the same judgement, so what is saved is what the preview showed
unless something changed in between. A company that is already a lead (same dedupe key, or the
same posting) does not enter, whatever state that lead is in: a discarded one is never revived or
mailed again. The preview says in which state the lead is. Callers commit.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from nod.db.models import Campaign, Contact, Lead, LeadImport, LeadImportRow
from nod.db.models.imports import MAX_FILENAME
from nod.domain import audit, operator
from nod.domain.leads import dedupe_key
from nod.domain.legal.addresses import InvalidAddress, normalize_address
from nod.domain.legal.region import CAN_SPAM_BASIS, check_recipient, country_reason
from nod.domain.legal.suppression import find_suppression
from nod.domain.us_timezones import STATE_TIMEZONES

NEW_LEAD = "new_lead"
ALREADY_A_LEAD = "already_a_lead"
ALREADY_IMPORTED = "already_imported"
REPEATED_IN_SHEET = "repeated_in_sheet"
US = "US"
QUALIFIED = "qualified"
IMPORT_ORIGIN = "import"
DISCARDED = "discarded"
# Column -> the longest text a row may carry in it.
MAX_LENGTHS = {
    "company": 200,
    "reason": 1000,
    "link": 500,
    "posting_title": 200,
    "website": 300,
    "city": 120,
    "state": 120,
    "person": 200,
    "job_title": 200,
}
LINK = re.compile(r"^https?://[^\s/.]+(\.[^\s/.]+)+(/\S*)?$", re.IGNORECASE)
SCHEME = re.compile(r"^https?://", re.IGNORECASE)
COMPANY_SUFFIXES = frozenset("llc inc pc pllc llp ltd co corp cpa cpas".split())
NOT_ALPHANUMERIC = re.compile(r"[^a-z0-9]+")


class ImportRefused(ValueError):
    """The sheet cannot be saved; the message says why in words for the owner."""


@dataclass(frozen=True)
class JudgedRow:
    sheet_row: int
    company: str | None
    # The two-letter state of a row in the United States; None anywhere else.
    us_state: str | None
    reason: str | None
    link: str | None
    posting_title: str | None
    website: str | None
    city: str | None
    person: str | None
    job_title: str | None
    email: str | None
    verdict: str
    # For `already_a_lead`: the state the lead is in.
    detail: str | None = None
    # The row's country (its own, or the operator's default) and its region as the lead
    # keeps it: the state in the United States, the sheet's own text anywhere else.
    country: str = US
    region: str | None = None


@dataclass(frozen=True)
class _KnownLeads:
    """The state of the leads nod already has, by the two ways a row can match one."""

    by_key: dict[str, str]
    by_link: dict[str, str]
    # By the name key of every lead with one of the sheet's company names, whatever key
    # it was saved under: a sheet without the website still finds the lead saved with it.
    by_name: dict[str, str]


# --- identity of a company ------------------------------------------------------------------------


def _domain(website: str | None) -> str | None:
    """The host of a website in lower case without `www.`; None when there is none."""
    text = (website or "").strip().lower()
    if not text:
        return None
    try:
        host = urlsplit(text if "://" in text else "//" + text).hostname
    except ValueError:
        return None
    return (host or "").removeprefix("www.").rstrip(".") or None


def _name_key(company: str) -> str:
    """The name without accents, punctuation or a trailing LLC, Inc or CPA."""
    plain = "".join(
        c for c in unicodedata.normalize("NFKD", company.lower()) if not unicodedata.combining(c)
    )
    words = NOT_ALPHANUMERIC.sub(" ", plain).split()
    core = list(words)
    while core and core[-1] in COMPANY_SUFFIXES:
        core.pop()
    # A name that is nothing but suffixes ("LLC") keeps them: an empty key would match anything.
    return " ".join(core or words)


def _lead_state(status: str, reason: str | None) -> str:
    return f"{status}: {reason}" if status == DISCARDED and reason else status


def _known_leads(
    db: Session, keys: list[str], links: list[str], companies: list[str]
) -> _KnownLeads:
    by_key: dict[str, str] = {}
    by_link: dict[str, str] = {}
    by_name: dict[str, str] = {}
    if companies:
        found = db.execute(
            select(Lead.company, Lead.region, Lead.status, Lead.status_reason).where(
                func.lower(Lead.company).in_({name.lower() for name in companies})
            )
        ).all()
        for company, lead_region, status, reason in found:
            name_key = dedupe_key(company, lead_region, None)
            by_name.setdefault(name_key, _lead_state(status, reason))
    if keys:
        found = db.execute(
            select(Lead.dedupe_key, Lead.status, Lead.status_reason).where(
                Lead.dedupe_key.in_(keys)
            )
        ).all()
        by_key = {key: _lead_state(status, reason) for key, status, reason in found}
    if links:
        found = db.execute(
            select(Lead.signal_url, Lead.status, Lead.status_reason).where(
                Lead.signal_url.in_(links)
            )
        ).all()
        for url, status, reason in found:
            by_link.setdefault(url, _lead_state(status, reason))
    return _KnownLeads(by_key, by_link, by_name)


# --- one row --------------------------------------------------------------------------------------


def _lower_scheme(url: str | None) -> str | None:
    """`HTTPS://x.com` as `https://x.com`: the stored link's CHECK asks for a lower-case scheme."""
    return None if url is None else SCHEME.sub(lambda found: found.group(0).lower(), url)


def _clean_web(website: str | None) -> tuple[str | None, bool]:
    """The website with a scheme, and whether it is usable (no website is fine)."""
    if website is None:
        return None, True
    with_scheme = _lower_scheme(website) if SCHEME.match(website) else f"https://{website}"
    return with_scheme, LINK.match(with_scheme) is not None


def _email_verdict(db: Session, row: dict[str, Any], country: str) -> tuple[str | None, str | None]:
    """The normalized address and why it is refused, if it is. No address: (None, None)."""
    raw = row.get("email")
    if raw is None:
        return None, None
    if row.get("person") is None:
        return raw, "email_without_person"
    try:
        email = normalize_address(raw)
    except InvalidAddress:
        return raw, "invalid_email"
    if not check_recipient(country=country, email=email, legal_basis=CAN_SPAM_BASIS).ok:
        return email, "eu_email"
    if find_suppression(db, email) is not None:
        return email, "suppressed_email"
    return email, None


def _country_of(row: dict[str, Any]) -> str | None:
    """The row's two-letter country in upper case, the operator's default when the row
    names none, or None when what it names is not a two-letter code."""
    raw = (row.get("country") or "").strip().upper()
    if not raw:
        return operator.default_country()
    return raw if len(raw) == 2 and raw.isascii() and raw.isalpha() else None


def _field_verdict(
    row: dict[str, Any], country: str | None, us_state: str | None, web_ok: bool
) -> str | None:
    """The first broken rule of the row's own fields, before anything is compared."""
    if row.get("company") is None:
        return "no_company"
    if country is None:
        return "invalid_country"
    if country_reason(country) is not None:
        return "country_not_allowed"
    if country == US and us_state is None:
        return "no_region"
    if country == US and us_state not in STATE_TIMEZONES:
        return "outside_us"
    if row.get("reason") is None:
        return "no_reason"
    if row.get("link") is None:
        return "no_link"
    if any(len(row.get(column) or "") > limit for column, limit in MAX_LENGTHS.items()):
        return "too_long"
    if LINK.match(row["link"]) is None:
        return "invalid_link"
    if not web_ok:
        return "invalid_website"
    return None


def _prepare(db: Session, row: dict[str, Any]) -> dict[str, Any]:
    """The row with what the judgement needs: state, website, address and first verdict."""
    country = _country_of(row)
    state = (row.get("state") or "").strip() or None
    # In the United States the region is the state code; elsewhere, the sheet's own text.
    us_state = state.upper() if state and country == US else None
    region = us_state if country == US else state
    website, web_ok = _clean_web(row.get("website"))
    email, email_problem = _email_verdict(db, row, country or operator.default_country())
    verdict = _field_verdict(row, country, us_state, web_ok) or email_problem
    key = dedupe_key(row["company"], region, website) if verdict is None else None
    name_key = dedupe_key(row["company"], region, None) if verdict is None else None
    return {
        "row": row,
        "country": country or operator.default_country(),
        "region": region,
        "name_key": name_key,
        "us_state": us_state,
        "website": website,
        "email": email,
        "verdict": verdict,
        "key": key,
    }


def judge_rows(db: Session, rows: list[dict[str, Any]]) -> list[JudgedRow]:
    """What the import would do with each row of a sheet (`read_sheet`), in the sheet's order."""
    rows = [{**row, "link": _lower_scheme(row.get("link"))} for row in rows]
    prepared = [_prepare(db, row) for row in rows]
    links = [row["link"] for row in rows if row["link"]]
    keys = [key for p in prepared for key in (p["key"], p["name_key"]) if key]
    companies = [p["row"]["company"] for p in prepared if p["name_key"]]
    known = _known_leads(db, keys, links, companies)
    imported = set(db.scalars(select(LeadImportRow.link).where(LeadImportRow.link.in_(links))))
    addresses = [str(row["email"]).strip().lower() for row in rows if row.get("email")]
    taken = set(db.scalars(select(Contact.email).where(Contact.email.in_(addresses))))
    seen_links: set[str] = set()
    seen_domains: set[str] = set()
    seen_names: set[tuple[str, str]] = set()
    judged: list[JudgedRow] = []
    for item in prepared:
        row, us_state, website, email = (
            item["row"],
            item["us_state"],
            item["website"],
            item["email"],
        )
        verdict = item["verdict"]
        detail = None
        if verdict is None:
            link = row["link"]
            domain = _domain(website)
            name = (_name_key(row["company"]), (item["region"] or "").casefold())
            lead_state = (
                known.by_key.get(item["key"])
                or known.by_key.get(item["name_key"])
                or known.by_name.get(item["name_key"])
                or known.by_link.get(link)
            )
            if lead_state is not None:
                verdict, detail = ALREADY_A_LEAD, lead_state
            elif email is not None and email in taken:
                verdict = "duplicate_email"
            elif link in seen_links or domain in seen_domains or name in seen_names:
                verdict = REPEATED_IN_SHEET
            elif link in imported:
                verdict = ALREADY_IMPORTED
            else:
                verdict = NEW_LEAD
                seen_links.add(link)
                seen_names.add(name)
                if domain:
                    seen_domains.add(domain)
                if email is not None:
                    taken.add(email)
        judged.append(
            JudgedRow(
                sheet_row=row["sheet_row"],
                company=row.get("company"),
                us_state=us_state,
                reason=row.get("reason"),
                link=row.get("link"),
                posting_title=row.get("posting_title"),
                website=website,
                city=row.get("city"),
                person=row.get("person"),
                job_title=row.get("job_title"),
                email=email,
                verdict=verdict,
                detail=detail,
                country=item["country"],
                region=item["region"],
            )
        )
    return judged


# --- saving ---------------------------------------------------------------------------------------


def require_campaign(db: Session, campaign_id: int) -> Campaign:
    """The nod campaign a sheet's leads go to; LookupError when unknown."""
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise LookupError(f"campaign {campaign_id} does not exist")
    return campaign


def _lead_for(db: Session, campaign: Campaign, row: JudgedRow, now: datetime) -> tuple[UUID, bool]:
    """The lead of this row's company and whether this call created it. A lead that already
    exists is left exactly as it is, discarded or not."""
    key = dedupe_key(row.company or "", row.region, row.website)
    created = db.scalar(
        insert(Lead)
        .values(
            campaign_id=campaign.id,
            company=row.company,
            website=row.website,
            country=row.country,
            region=row.region,
            city=row.city,
            status=QUALIFIED,
            signal_title=row.posting_title,
            signal_url=row.link,
            signal_summary=row.reason,
            origin=IMPORT_ORIGIN,
            dedupe_key=key,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=[Lead.dedupe_key])
        .returning(Lead.id)
    )
    if created is not None:
        return created, True
    return db.scalars(select(Lead.id).where(Lead.dedupe_key == key)).one(), False


def save_import(
    db: Session,
    *,
    campaign_id: int,
    filename: str,
    judged: list[JudgedRow],
    actor: str,
    now: datetime,
) -> LeadImport:
    """Store the sheet and make a lead of every row that enters. LookupError for an unknown
    campaign, ImportRefused when no row can be saved.

    A row whose company turned out to be a lead already (another sheet landed after the preview)
    keeps its place in the sheet pointing at that lead and creates nothing."""
    campaign = require_campaign(db, campaign_id)
    entering = [row for row in judged if row.verdict == NEW_LEAD]
    if not entering:
        raise ImportRefused("No row of this sheet can be imported.")
    sheet = LeadImport(
        campaign_id=campaign.id,
        filename=filename[:MAX_FILENAME],
        sheet_rows=len(judged),
        saved_rows=0,
        created_by=actor,
        created_at=now,
    )
    db.add(sheet)
    db.flush()
    stored = created = 0
    for row in entering:
        # The row first, the lead after: when the posting was saved a moment ago from another
        # sheet (or by a second click on Confirm) the row is not stored, and a lead made
        # before it would be left with no row of any sheet. ON CONFLICT keeps the rest of
        # the sheet going.
        row_id = db.scalar(
            insert(LeadImportRow)
            .values(
                import_id=sheet.id,
                sheet_row=row.sheet_row,
                company=row.company,
                country=row.country,
                us_state=row.us_state,
                reason=row.reason,
                link=row.link,
                posting_title=row.posting_title,
                website=row.website,
                city=row.city,
                person=row.person,
                job_title=row.job_title,
                email=row.email,
            )
            .on_conflict_do_nothing(index_elements=[LeadImportRow.link])
            .returning(LeadImportRow.id)
        )
        if row_id is None:
            continue
        lead_id, is_new = _lead_for(db, campaign, row, now)
        db.execute(update(LeadImportRow).where(LeadImportRow.id == row_id).values(lead_id=lead_id))
        stored += 1
        created += is_new
    if not stored:
        raise ImportRefused("Every row of this sheet was already imported.")
    sheet.saved_rows = stored
    audit.record(
        db,
        actor=actor,
        action="import.created",
        entity="lead_import",
        entity_id=sheet.id,
        details={
            "import_id": sheet.id,
            "campaign_id": campaign.id,
            "sheet_rows": sheet.sheet_rows,
            "saved_rows": sheet.saved_rows,
            "leads_created": created,
        },
    )
    db.flush()
    return sheet

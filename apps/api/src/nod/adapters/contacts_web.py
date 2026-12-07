"""`web_team`: finds the decision-maker on the company's own team page, with a cheap model.

The provider reads up to four of the company's team-like pages through the guarded reader, asks the
cheap-tier model which person fits the campaign's target role, and returns candidate
addresses: the ones the page publishes first, then the usual name patterns on the company domain.
It never says an address works: `domain.contacts.search_contacts` verifies each candidate in order.

One model call per page, so each contact is tied to the page it came from (`source_detail`). Every
call leaves an agent_calls row, a failed one too. Logs carry ids, counts and exception types, never
a URL, an address, page text or a model reply.
"""

import json
import logging
import re
import time
import unicodedata
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from nod.adapters.calls import CallRecorder
from nod.adapters.contacts import FoundContact, ProviderUnavailable, SiteUnreachable
from nod.adapters.llm.base import LLMClient, LLMError, Tier
from nod.adapters.web_reader import TEAM_PATHS, read_page
from nod.db.models.contacts import JOB_LEVELS
from nod.domain.drafting.drafter import LeadContext
from nod.domain.drafting.prompts_decision_maker import decision_maker_system_prompt
from nod.domain.legal.addresses import (
    InvalidAddress,
    is_valid_address,
    is_valid_domain,
    normalize_address,
)

log = logging.getLogger("nod.contacts")

COMMAND = "extract_person"
TASK = "extract_person"
SOURCE = "web"
TIER: Tier = "cheap"
MAX_PAGES = 4
# Wall-clock time one lead may take over all its page reads.
LEAD_BUDGET_SECONDS = 60.0
MAX_PAGE_CHARS = 12_000
MIN_PAGE_CHARS = 40
MAX_TOKENS = 4000  # thinking is always on and counts against it
MAX_CANDIDATES = 6
MAX_NAME_CHARS = 80
MAX_TITLE_CHARS = 120
# Addresses that belong to a desk, not to a person: published next to a name they say nothing.
GENERIC_LOCALS = frozenset(
    {
        "info", "contact", "office", "admin", "hello", "sales", "support", "team", "mail",
        "service", "services", "help", "billing", "accounting", "careers", "jobs", "hr", "press",
        "marketing", "webmaster", "inquiries", "enquiries", "reception", "general",
    }
)  # fmt: skip
_TITLE_WORDS = frozenset({"dr", "mr", "mrs", "ms", "mx", "prof"})
_SUFFIX_WORDS = frozenset(
    {"jr", "sr", "ii", "iii", "iv", "cpa", "esq", "phd", "mba", "cfa", "cma", "ea", "md", "pe"}
)
_NAME_PUNCTUATION = " .'’-"

PageReader = Callable[..., str]  # (url, *, deadline) -> visible text
Clock = Callable[[], float]


@dataclass(frozen=True)
class DecisionMaker:
    name: str | None
    job_title: str | None
    job_level: str | None
    emails: tuple[str, ...]


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def _key(word: str) -> str:
    """A word as lower-case ASCII letters only: `Nunez-` -> `nunez`, `Dr.` -> `dr`."""
    return re.sub(r"[^a-z]", "", _fold(word))


def _name_parts(name: str) -> list[str]:
    """Lower-case ASCII words of an already clean name (see `_clean_name`)."""
    return [key for key in map(_key, name.split()) if key]


def pattern_candidates(name: str, domain: str) -> list[str]:
    """Usual address shapes for a person at a domain, most common first, at most six.

    first@, first.last@, f.last@, flast@, last@, firstlast@: ASCII-folded and lower case. A single
    word gives only `first@`. Nothing is returned for an invalid domain.
    """
    parts = _name_parts(name)
    if not parts or not is_valid_domain(domain):
        return []
    first = parts[0]
    locals_ = [first]
    if len(parts) > 1:
        last = parts[-1]
        locals_ += [f"{first}.{last}", f"{first[0]}.{last}", f"{first[0]}{last}", last]
        locals_.append(f"{first}{last}")
    found: list[str] = []
    for local in locals_:
        address = f"{local}@{domain}"
        if address not in found and is_valid_address(address):
            found.append(address)
    return found[:MAX_CANDIDATES]


def _clean_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    # A credential after a comma ("Dana Whitfield, CPA") is not part of the name; titles before
    # it (Dr.) and credentials or generations after it (CPA, Jr.) are dropped too.
    words = value.split(",")[0].split()
    while words and _key(words[0]) in _TITLE_WORDS:
        words.pop(0)
    while len(words) > 1 and _key(words[-1]) in _SUFFIX_WORDS:
        words.pop()
    name = " ".join(words)
    letters = sum(ch.isalpha() for ch in name)
    if letters < 2 or len(name) > MAX_NAME_CHARS:
        return None
    if not all(ch.isalpha() or ch in _NAME_PUNCTUATION for ch in name):
        return None
    return name


def parse_decision_maker(text: str) -> DecisionMaker | None:
    """The first JSON object of the reply as a DecisionMaker; None when it is malformed.

    A well-formed answer of `name: null` is a DecisionMaker with no name (nobody on the page).
    """
    start = text.find("{")
    if start < 0:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(text, start)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    name, job_title, job_level, emails = (
        data.get(k) for k in ("name", "job_title", "job_level", "emails")
    )
    if name is not None:
        name = _clean_name(name)
        if name is None:
            return None
    if job_title is not None and not isinstance(job_title, str):
        return None
    if job_level is not None and job_level not in JOB_LEVELS:
        return None
    if not isinstance(emails, list) or not all(isinstance(e, str) for e in emails):
        return None
    job_title = " ".join(job_title.split())[:MAX_TITLE_CHARS] if job_title else None
    return DecisionMaker(name, job_title or None, job_level, tuple(emails))


def _site(web: str | None) -> tuple[str, str] | None:
    """(origin to read from, domain of the company's addresses), or None without a usable site."""
    text = (web or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").rstrip(".").lower()
    except ValueError:
        return None
    mail_domain = host.removeprefix("www.")
    if parts.scheme not in ("http", "https") or not is_valid_domain(mail_domain):
        return None
    return f"{parts.scheme}://{host}", mail_domain


def _is_network_failure(exc: Exception) -> bool:
    """True for a transport failure: nothing answered (refused, timed out, no such name).

    The site replying (any HTTP status) and our own rules refusing a page (PageRefused, a bad URL)
    are not: the page was reached or never opened.
    """
    return not isinstance(exc, ValueError | urllib.error.HTTPError)


def _published(emails: tuple[str, ...], domain: str) -> list[str]:
    """Addresses the page shows for the person, on the company's own domain and not a desk's."""
    kept: list[str] = []
    for raw in emails:
        try:
            address = normalize_address(raw)
        except InvalidAddress:
            continue
        local, _, host = address.partition("@")
        if host == domain and local not in GENERIC_LOCALS and address not in kept:
            kept.append(address)
    return kept


class WebTeamContactProvider:
    name = "web_team"

    def __init__(
        self,
        client: LLMClient,
        recorder: CallRecorder,
        reader: PageReader = read_page,
        budget_seconds: float = LEAD_BUDGET_SECONDS,
        clock: Clock = time.monotonic,
    ) -> None:
        self._client = client
        self._recorder = recorder
        self._reader = reader
        self._budget = budget_seconds
        self._clock = clock

    def find(self, lead: LeadContext, target_title: str | None) -> list[FoundContact]:
        """Candidates for the lead's decision-maker; `[]` when the pages name nobody.

        Raises ProviderUnavailable when the model call fails (our infrastructure: no answer), and
        SiteUnreachable when every page read failed on the network (the lead's site: an answer).
        """
        site = _site(lead.website)
        if site is None:
            return []
        origin, domain = site
        # One budget for all of this lead's page reads, fixed when the lookup starts.
        deadline = self._clock() + self._budget
        # The campaign's target role wins; the lead's own hint is the fallback.
        system = decision_maker_system_prompt(target_title or lead.person_hint)
        seen: set[str] = set()
        attempts = network_failures = 0
        for path in TEAM_PATHS:
            if len(seen) >= MAX_PAGES or self._clock() >= deadline:
                break
            url = origin + path
            attempts += 1
            text, network_failed = self._read(url, lead, deadline)
            network_failures += network_failed
            if text is None or text in seen:
                continue  # unreadable, empty, or a page already seen (a site that says 200 to all)
            seen.add(text)
            decision_maker = self._extract(system, text, lead)
            if decision_maker is not None and decision_maker.name:
                return self._candidates(decision_maker.name, decision_maker, url, domain, lead)
        if attempts and network_failures == attempts:
            log.info("team pages unreachable lead_id=%s", lead.lead_id)
            raise SiteUnreachable
        return []

    def _read(self, url: str, lead: LeadContext, deadline: float) -> tuple[str | None, bool]:
        """(text, False) for a page read; (None, True) on a network failure; else (None, False)."""
        try:
            text = self._reader(url, deadline=deadline)
        except (OSError, ValueError) as exc:  # PageRefused is a ValueError
            log.info("team page not read lead_id=%s error=%s", lead.lead_id, type(exc).__name__)
            return None, _is_network_failure(exc)
        text = text[:MAX_PAGE_CHARS]
        return (text if len(text) >= MIN_PAGE_CHARS else None), False

    def _extract(self, system: str, page_text: str, lead: LeadContext) -> DecisionMaker | None:
        try:
            reply = self._client.complete(
                tier=TIER,
                system=system,
                user=page_text,
                max_tokens=MAX_TOKENS,
                task=TASK,
                task_id=str(lead.lead_id),
            )
        except LLMError as exc:
            # Only the type: the message may carry provider output.
            log.warning(
                "decision_maker call failed lead_id=%s error=%s", lead.lead_id, type(exc).__name__
            )
            self._recorder.record(
                command=COMMAND, message_id=None, reply=exc.reply, ok=False, model=TIER
            )
            raise ProviderUnavailable from None
        self._recorder.record(command=COMMAND, message_id=None, reply=reply, ok=True, model=TIER)
        decision_maker = parse_decision_maker(reply.text)
        if decision_maker is None:
            log.warning("decision_maker reply not usable lead_id=%s", lead.lead_id)
        return decision_maker

    def _candidates(
        self,
        name: str,
        decision_maker: DecisionMaker,
        page_url: str,
        domain: str,
        lead: LeadContext,
    ) -> list[FoundContact]:
        addresses = _published(decision_maker.emails, domain)
        for address in pattern_candidates(name, domain):
            if address not in addresses:
                addresses.append(address)
        return [
            FoundContact(
                name=name,
                job_title=decision_maker.job_title,
                job_level=decision_maker.job_level,
                email=address,
                email_verified=False,
                source=SOURCE,
                source_detail=page_url,
                linkedin_url=None,
                country=lead.country,
            )
            for address in addresses[:MAX_CANDIDATES]
        ]

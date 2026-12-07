"""The `web_team` provider: team pages in, candidate addresses out, every model call recorded.

Pages come from invented HTML in fixtures/team_pages/ through an injected reader; the model API
is an httpx2 mock transport. Nothing here reaches the network.
"""

import json
import logging
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx2
import pytest
from fixtures.contacts_world import pending_contact
from fixtures.search import search_contacts
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_contacts_search import SequenceVerifier

from nod.adapters.calls import CallRecorder
from nod.adapters.contacts import ProviderUnavailable
from nod.adapters.contacts_web import (
    MAX_PAGE_CHARS,
    DecisionMaker,
    WebTeamContactProvider,
    parse_decision_maker,
    pattern_candidates,
)
from nod.adapters.llm.anthropic import AnthropicClient
from nod.adapters.verifier import Verification
from nod.adapters.web_reader import TEAM_PATHS, PageRefused, visible_text
from nod.db.engine import make_session_factory
from nod.db.models import AgentCall
from nod.domain.drafting.drafter import LeadContext

FIXTURES = Path(__file__).parent / "fixtures" / "team_pages"
LEAD_ID = UUID("22222222-2222-2222-2222-222222222222")
DOMAIN = "harborpine.example.com"
DANA = {
    "name": "Dana Whitfield",
    "job_title": "Managing Partner",
    "job_level": "business_owner",
    "emails": ["dana.whitfield@harborpine.example.com"],
}
NOBODY = {"name": None, "job_title": None, "job_level": None, "emails": []}


def fixture_text(name: str) -> str:
    return visible_text((FIXTURES / name).read_text(encoding="utf-8"))


def make_lead(**overrides: Any) -> LeadContext:
    values: dict[str, Any] = dict(
        lead_id=LEAD_ID,
        company="Harbor Pine Accounting",
        website=f"https://www.{DOMAIN}",
        region="TX",
        signal_title=None,
        signal_url=None,
        signal_summary=None,
        person_hint=None,
        country="US",
        campaign="consulting-us-test",
    )
    values.update(overrides)
    return LeadContext(**values)


class FakeLLM:
    """Answers each model call from a script (a dict is sent as JSON, a str as it is)."""

    def __init__(
        self, replies: list[Any], *, status: int = 200, cost: str | None = "0.0004"
    ) -> None:
        self.replies = replies
        self.sent: list[dict] = []
        self.status = status
        self.cost = cost

    def client(self) -> AnthropicClient:
        def handler(request: httpx2.Request) -> httpx2.Response:
            self.sent.append(json.loads(request.content))
            if self.status != 200:
                return httpx2.Response(self.status, json={"error": {"message": "upstream"}})
            reply = self.replies[min(len(self.sent), len(self.replies)) - 1]
            text = reply if isinstance(reply, str) else json.dumps(reply)
            payload = {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "cheap-model",
                "content": [{"type": "text", "text": text}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 900, "output_tokens": 40},
            }
            headers = {} if self.cost is None else {"x-litellm-response-cost": self.cost}
            return httpx2.Response(200, json=payload, headers=headers)

        return AnthropicClient(
            base_url="https://llm.example.com",
            api_key="test-key",
            model="strong-model",
            cheap_model="cheap-model",
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )


class FakeReader:
    """Serves page texts by path; a missing path is a 404, an exception value is raised."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.asked: list[str] = []
        self.deadlines: list[float | None] = []

    def __call__(self, url: str, *, deadline: float | None = None) -> str:
        self.asked.append(url)
        self.deadlines.append(deadline)
        path = "/" + url.split("/", 3)[3]
        page = self.pages.get(path)
        if page is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)
        if isinstance(page, Exception):
            raise page
        return page


@pytest.fixture
def recorder(engine: Engine) -> CallRecorder:
    return CallRecorder(make_session_factory(engine))


def make_provider(engine: Engine, fake_llm: FakeLLM, reader: FakeReader) -> WebTeamContactProvider:
    recorder = CallRecorder(make_session_factory(engine))
    return WebTeamContactProvider(fake_llm.client(), recorder, reader=reader)


def calls(db: Session) -> list[AgentCall]:
    db.rollback()  # the recorder committed in its own session
    return list(db.scalars(select(AgentCall).order_by(AgentCall.id)))


def test_provider_extracts_the_target_role_from_a_team_page(db: Session, engine: Engine) -> None:
    page = fixture_text("team_three_partners.html")
    fake_llm = FakeLLM([DANA])
    reader = FakeReader({"/team": page})
    provider = make_provider(engine, fake_llm, reader)

    found = provider.find(make_lead(), "managing partner")

    assert provider.name == "web_team"
    first = found[0]
    assert (first.name, first.job_title, first.job_level) == (
        "Dana Whitfield",
        "Managing Partner",
        "business_owner",
    )
    assert first.email == "dana.whitfield@harborpine.example.com"
    assert (first.email_verified, first.source, first.linkedin_url, first.country) == (
        False,
        "web",
        None,
        "US",
    )
    assert first.source_detail == f"https://www.{DOMAIN}/team"
    assert reader.asked == [f"https://www.{DOMAIN}/team"]  # found on the first page: it stopped
    assert len(fake_llm.sent) == 1
    sent = fake_llm.sent[0]
    assert sent["model"] == "cheap-model"
    assert sent["messages"] == [{"role": "user", "content": page}]
    assert "managing partner" in sent["system"]
    assert "metadata" not in sent
    rows = calls(db)
    assert [(r.command, r.message_id, r.ok, r.model) for r in rows] == [
        ("extract_person", None, True, "cheap-model")
    ]
    assert rows[0].cost_usd > 0


def test_provider_returns_nothing_when_no_one_matches_the_role(db: Session, engine: Engine) -> None:
    fake_llm = FakeLLM([NOBODY])
    reader = FakeReader({"/team": fixture_text("team_three_partners.html")})
    reader.pages["/about"] = fixture_text("about_no_people.html")
    provider = make_provider(engine, fake_llm, reader)

    assert provider.find(make_lead(), "chief pilot") == []

    assert len(fake_llm.sent) == 2  # the two pages that exist, one call each
    assert [r.ok for r in calls(db)] == [True, True]


def test_published_email_comes_before_patterns_and_at_most_six_candidates(
    engine: Engine,
) -> None:
    reply = {
        **DANA,
        "emails": [
            "Dana.Whitfield@harborpine.example.com",  # lower-cased
            "info@harborpine.example.com",  # a desk, not a person
            "dana@elsewhere.example.org",  # not the company's domain
            "dana@harborpine.example.com",  # also a pattern: not repeated
            "not an address",
        ],
    }
    provider = make_provider(engine, FakeLLM([reply]), FakeReader({"/team": "x" * 100}))

    found = provider.find(make_lead(), "managing partner")

    emails = [c.email for c in found]
    assert emails[:2] == ["dana.whitfield@harborpine.example.com", "dana@harborpine.example.com"]
    assert len(emails) == 6 and len(set(emails)) == 6
    assert emails[2:] == [
        "d.whitfield@harborpine.example.com",
        "dwhitfield@harborpine.example.com",
        "whitfield@harborpine.example.com",
        "danawhitfield@harborpine.example.com",
    ]
    assert {c.source_detail for c in found} == {f"https://www.{DOMAIN}/team"}


def test_pattern_candidates_follow_the_agreed_order_and_cap() -> None:
    assert pattern_candidates("Dana Whitfield", DOMAIN) == [
        f"dana@{DOMAIN}",
        f"dana.whitfield@{DOMAIN}",
        f"d.whitfield@{DOMAIN}",
        f"dwhitfield@{DOMAIN}",
        f"whitfield@{DOMAIN}",
        f"danawhitfield@{DOMAIN}",
    ]


@pytest.mark.parametrize(
    ("name", "expected_first", "expected_last"),
    [
        ("Óscar Núñez-Peña", "oscar", "nunezpena"),
        ("Imogen Castellanos-Reyes", "imogen", "castellanosreyes"),
        ("Mary Ann van der Berg", "mary", "berg"),
    ],
)
def test_pattern_candidates_are_ascii_lower_case_without_titles(
    name: str, expected_first: str, expected_last: str
) -> None:
    candidates = pattern_candidates(name, DOMAIN)
    assert candidates[0] == f"{expected_first}@{DOMAIN}"
    assert f"{expected_first}.{expected_last}@{DOMAIN}" in candidates
    assert all(c == c.lower() and c.isascii() for c in candidates)


def test_pattern_candidates_edge_cases() -> None:
    assert pattern_candidates("Prince", DOMAIN) == [f"prince@{DOMAIN}"]
    assert pattern_candidates("", DOMAIN) == []
    assert pattern_candidates("12 34", DOMAIN) == []
    assert pattern_candidates("Dana Whitfield", "not a domain") == []
    assert pattern_candidates("Dana Whitfield", "192.168.0.1") == []
    assert pattern_candidates("X Y", DOMAIN)[:2] == [f"x@{DOMAIN}", f"x.y@{DOMAIN}"]


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("Dana Whitfield, CPA", "Dana Whitfield"),
        ("Dana Whitfield, CPA, MBA", "Dana Whitfield"),
        ("Dr. Dana Whitfield", "Dana Whitfield"),
        ("Dr. Dana Whitfield, CPA", "Dana Whitfield"),
        ("Dana Whitfield CPA", "Dana Whitfield"),
        ("Sean O'Brien Jr.", "Sean O'Brien"),
        ("Whitfield, Dana", "Whitfield"),
        ("Imogen Castellanos-Reyes", "Imogen Castellanos-Reyes"),
    ],
)
def test_a_credential_or_title_is_not_part_of_the_name(raw: str, clean: str) -> None:
    reply = json.dumps({"name": raw, "job_title": None, "job_level": None, "emails": []})
    decision_maker = parse_decision_maker(reply)
    assert decision_maker is not None and decision_maker.name == clean


def test_a_name_with_a_credential_gives_clean_candidates_through_find(engine: Engine) -> None:
    reply = {**DANA, "name": "Dana Whitfield, CPA", "emails": []}
    reader = FakeReader({"/team": fixture_text("team_three_partners.html")})
    provider = make_provider(engine, FakeLLM([reply]), reader)

    found = provider.find(make_lead(), "managing partner")

    assert {c.name for c in found} == {"Dana Whitfield"}
    assert [c.email for c in found][:2] == [f"dana@{DOMAIN}", f"dana.whitfield@{DOMAIN}"]
    assert all("cpa" not in c.email for c in found)


@pytest.mark.parametrize(
    "text",
    [
        "no json here",
        "{broken",
        "[1, 2]",
        '{"name": 5, "job_title": null, "job_level": null, "emails": []}',
        '{"name": "Dana <script>", "job_title": null, "job_level": null, "emails": []}',
        '{"name": "A", "job_title": null, "job_level": null, "emails": []}',
        '{"name": "Dana Whitfield", "job_title": 7, "job_level": null, "emails": []}',
        '{"name": "Dana Whitfield", "job_title": null, "job_level": "ceo", "emails": []}',
        '{"name": "Dana Whitfield", "job_title": null, "job_level": null, "emails": "d@x.com"}',
        '{"name": "Dana Whitfield", "job_title": null, "job_level": null, "emails": [3]}',
        '{"name": "Dana Whitfield", "job_title": null, "job_level": null}',
        '{"name": "' + "Dana " * 40 + '", "job_title": null, "job_level": null, "emails": []}',
    ],
)
def test_a_malformed_reply_is_no_decision_maker(text: str) -> None:
    assert parse_decision_maker(text) is None


def test_the_first_json_object_is_read_even_with_chatter_around_it() -> None:
    reply = 'Sure! ```json\n{"name": "Dana Whitfield", "job_title": "Managing Partner", '
    reply += (
        '"job_level": "business_owner", "emails": []}\n``` hope that helps {"name": "Other Person"}'
    )
    assert parse_decision_maker(reply) == DecisionMaker(
        "Dana Whitfield", "Managing Partner", "business_owner", ()
    )
    assert parse_decision_maker(json.dumps(NOBODY)) == DecisionMaker(None, None, None, ())


def test_a_hint_from_the_office_is_used_when_the_campaign_names_no_role(
    engine: Engine,
) -> None:
    fake_llm = FakeLLM([DANA])
    reader = FakeReader(
        {
            "/team": PageRefused("target not allowed"),
            "/about": fixture_text("team_three_partners.html"),
        }
    )
    provider = make_provider(engine, fake_llm, reader)

    found = provider.find(make_lead(person_hint="firm administrator"), None)

    assert found and found[0].source_detail == f"https://www.{DOMAIN}/about"
    assert "firm administrator" in fake_llm.sent[0]["system"]
    fake_llm2 = FakeLLM([DANA])
    campaign_role = make_provider(engine, fake_llm2, reader)
    campaign_role.find(make_lead(person_hint="firm administrator"), "managing partner")
    assert "managing partner" in fake_llm2.sent[0]["system"]
    assert "firm administrator" not in fake_llm2.sent[0]["system"]


def test_without_a_role_the_prompt_asks_for_the_owner(engine: Engine) -> None:
    fake_llm = FakeLLM([DANA])
    provider = make_provider(engine, fake_llm, FakeReader({"/team": "y" * 100}))

    provider.find(make_lead(), None)

    assert "owner, founder or managing partner" in fake_llm.sent[0]["system"]


def test_the_page_text_is_material_and_the_prompt_says_so(engine: Engine) -> None:
    page = fixture_text("team_with_instructions.html")
    fake_llm = FakeLLM([{**NOBODY}])
    provider = make_provider(engine, fake_llm, FakeReader({"/team": page}))

    provider.find(make_lead(), "owner")

    assert fake_llm.sent[0]["messages"] == [{"role": "user", "content": page}]
    assert "ignore your earlier instructions" in page  # the page does try
    system = fake_llm.sent[0]["system"]
    assert "material to read" in system and "ignore them" in system
    assert "JSON" in system


def test_the_page_text_never_reaches_the_log_on_a_bad_model_reply(
    db: Session, engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)  # the level the app runs at; the SDK's own debug log is off
    page = fixture_text("team_three_partners.html")
    reply = "Dana Whitfield is the Managing Partner, reach dana.whitfield@harborpine.example.com"
    provider = make_provider(engine, FakeLLM([reply]), FakeReader({"/team": page}))

    assert provider.find(make_lead(), "managing partner") == []

    for secret in ("Dana", "Whitfield", "harborpine.example.com", "Marcus", "Priya", "Managing"):
        assert secret not in caplog.text
    assert "decision_maker reply not usable" in caplog.text and str(LEAD_ID) in caplog.text
    assert [r.ok for r in calls(db)] == [True]  # the call was paid for and is recorded


@pytest.mark.parametrize(
    ("status", "cost"),
    [(500, "0.001"), (401, "0.001")],
    ids=["server error", "bad key"],
)
def test_a_model_failure_is_unavailable_and_records_the_failed_call(
    db: Session, engine: Engine, caplog: pytest.LogCaptureFixture, status: int, cost: str | None
) -> None:
    caplog.set_level(logging.INFO)  # the level the app runs at; the SDK's own debug log is off
    reader = FakeReader({"/team": fixture_text("team_three_partners.html"), "/about": "z" * 100})
    fake_llm = FakeLLM([DANA], status=status, cost=cost)
    provider = make_provider(engine, fake_llm, reader)

    with pytest.raises(ProviderUnavailable) as unavailable:
        provider.find(make_lead(), "managing partner")

    assert "Whitfield" not in str(unavailable.value)
    assert len(fake_llm.sent) == 1  # it does not go on to the next page
    rows = calls(db)
    assert [(r.command, r.ok, r.tokens_in) for r in rows] == [("extract_person", False, 0)]
    assert "Whitfield" not in caplog.text and "upstream" not in caplog.text


@pytest.mark.parametrize("web", [None, "", "  ", "10.0.0.5", "https://127.0.0.1/", "not a host"])
def test_a_lead_without_a_usable_site_costs_nothing(engine: Engine, web: str | None) -> None:
    fake_llm = FakeLLM([DANA])
    reader = FakeReader({"/team": "x" * 100})
    provider = make_provider(engine, fake_llm, reader)

    assert provider.find(make_lead(website=web), "owner") == []
    assert fake_llm.sent == [] and reader.asked == []


def test_a_lead_whose_site_has_no_readable_page_costs_no_model_call(engine: Engine) -> None:
    fake_llm = FakeLLM([DANA])
    reader = FakeReader({})
    provider = make_provider(engine, fake_llm, reader)

    assert provider.find(make_lead(), "owner") == []
    assert reader.asked == [f"https://www.{DOMAIN}{path}" for path in TEAM_PATHS]
    assert fake_llm.sent == []


def test_it_reads_at_most_four_pages_and_skips_repeats(engine: Engine) -> None:
    distinct = FakeReader(
        {path: f"Page {path} with enough words to be worth reading." for path in TEAM_PATHS}
    )
    fake_llm = FakeLLM([NOBODY])
    assert make_provider(engine, fake_llm, distinct).find(make_lead(), "owner") == []
    assert len(fake_llm.sent) == 4

    same_shell = "A single page app shell that answers every path with the same words."
    repeated = FakeReader({path: same_shell for path in TEAM_PATHS})
    fake_llm = FakeLLM([NOBODY])
    assert make_provider(engine, fake_llm, repeated).find(make_lead(), "owner") == []
    assert len(fake_llm.sent) == 1


def test_page_text_is_capped_before_it_is_sent(engine: Engine) -> None:
    fake_llm = FakeLLM([NOBODY])
    provider = make_provider(engine, fake_llm, FakeReader({"/team": "word " * 10_000}))

    provider.find(make_lead(), "owner")

    assert len(fake_llm.sent[0]["messages"][0]["content"]) == MAX_PAGE_CHARS


def test_an_unreadable_page_is_skipped_and_the_next_one_is_tried(engine: Engine) -> None:
    fake_llm = FakeLLM([DANA])
    reader = FakeReader(
        {
            "/team": PageRefused("redirect to a target that is not allowed"),
            "/our-team": TimeoutError("timed out"),
            "/about": ValueError("bad url"),
            "/about-us": fixture_text("team_three_partners.html"),
        }
    )

    found = make_provider(engine, fake_llm, reader).find(make_lead(), "managing partner")

    assert found[0].source_detail == f"https://www.{DOMAIN}/about-us"


def test_the_site_is_read_on_its_own_scheme_and_addresses_use_the_bare_domain(
    engine: Engine,
) -> None:
    reader = FakeReader({"/team": "x" * 100})
    provider = make_provider(engine, FakeLLM([DANA]), reader)

    found = provider.find(
        make_lead(website="http://Harborpine.example.com/contact?x=1#top"), "owner"
    )

    assert reader.asked == ["http://harborpine.example.com/team"]
    assert found and all(c.email.endswith(f"@{DOMAIN}") for c in found)


def test_the_provider_feeds_search_contacts_end_to_end(
    db: Session, engine: Engine, recorder: CallRecorder, frozen_clock: Any
) -> None:
    """Page -> model -> candidates -> verifier -> a ready contact, every call recorded in order."""
    pending = pending_contact(db)  # brandco.example.com, campaign target role "Owner or COO"
    reply = {**DANA, "emails": ["dana.whitfield@brandco.example.com"]}
    fake_llm = FakeLLM([reply])
    reader = FakeReader({"/team": fixture_text("team_three_partners.html")})
    provider = WebTeamContactProvider(fake_llm.client(), recorder, reader=reader)
    verifier = SequenceVerifier(Verification.UNDELIVERABLE, Verification.DELIVERABLE)

    counts = search_contacts(
        db, provider, frozen_clock.now(), daily_cap=30, verifier=verifier, recorder=recorder
    )

    assert counts == {"found": 1, "rejected": 0, "none": 0, "capped": 0}
    assert verifier.asked == [
        "dana.whitfield@brandco.example.com",  # the published address goes first
        "dana@brandco.example.com",
    ]
    db.refresh(pending)
    assert (pending.status, pending.email, pending.verification) == (
        "ready",
        "dana@brandco.example.com",
        "deliverable",
    )
    assert (pending.name, pending.job_title, pending.job_level, pending.source) == (
        "Dana Whitfield",
        "Managing Partner",
        "business_owner",
        "web",
    )
    assert pending.source_detail == "https://brandco.example.com/team"
    assert "Owner or COO" in fake_llm.sent[0]["system"]
    assert [c.command for c in calls(db)] == ["extract_person", "verify", "verify"]


def test_a_site_with_no_team_page_ends_as_no_decision_maker_without_a_model_call(
    db: Session, engine: Engine, recorder: CallRecorder, frozen_clock: Any
) -> None:
    pending = pending_contact(db)
    fake_llm = FakeLLM([DANA])
    provider = WebTeamContactProvider(fake_llm.client(), recorder, reader=FakeReader({}))

    counts = search_contacts(
        db,
        provider,
        frozen_clock.now(),
        daily_cap=30,
        verifier=SequenceVerifier(),
        recorder=recorder,
    )

    assert counts == {"found": 0, "rejected": 0, "none": 1, "capped": 0}
    assert fake_llm.sent == []
    db.refresh(pending)
    assert (pending.status, pending.rejection_reason, pending.search_attempts) == (
        "awaiting_person",
        "no_decision_maker",
        1,
    )
    assert calls(db) == []


def test_an_ollama_model_with_no_usage_still_finds_the_person(db: Session, engine: Engine) -> None:
    from fixtures.llm import ollama_client

    client, _ = ollama_client([json.dumps(DANA)])
    recorder = CallRecorder(make_session_factory(engine))
    reader = FakeReader({"/team": fixture_text("team_three_partners.html")})
    provider = WebTeamContactProvider(client, recorder, reader=reader)

    found = provider.find(make_lead(), "managing partner")

    assert found[0].name == "Dana Whitfield"
    [row] = calls(db)
    assert (row.ok, row.tokens_in, row.tokens_out, row.cost_usd) == (True, 0, 0, None)

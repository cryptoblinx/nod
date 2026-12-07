"""Runs of the `web_team` provider through `search_contacts`.

Our model provider failing is not a result, it ends the run. A lead's site that
cannot be read is a result, it parks the contact and the run goes on. Each lead has a
time budget.
Helpers (FakeLLM, FakeReader, make_lead...) live in test_contacts_web.py.
"""

import logging
import socket
import time
import urllib.error
from datetime import UTC, datetime
from email.message import Message
from typing import Any

import pytest
from fixtures.contacts_world import pending_contact
from fixtures.search import search_contacts
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_contacts_search import SequenceVerifier
from test_contacts_web import (
    DANA,
    NOBODY,
    FakeLLM,
    FakeReader,
    calls,
    fixture_text,
    make_lead,
    make_provider,
)

from nod.adapters.calls import CallRecorder
from nod.adapters.contacts import SiteUnreachable
from nod.adapters.contacts_web import WebTeamContactProvider
from nod.adapters.web_reader import TEAM_PATHS, PageRefused, read_page
from nod.db.engine import make_session_factory
from nod.db.models import Campaign


@pytest.fixture
def recorder(engine: Engine) -> CallRecorder:
    return CallRecorder(make_session_factory(engine))


# --- A model or transport failure is not a result -------------------------------


def url_error(reason: BaseException) -> urllib.error.URLError:
    return urllib.error.URLError(reason)


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionResetError("reset"),
        TimeoutError("timed out"),
        url_error(ConnectionRefusedError("refused")),
        OSError("network unreachable"),
        url_error(socket.gaierror("name not known")),
    ],
    ids=["reset", "timeout", "refused", "unreachable", "no such name"],
)
def test_when_every_page_read_fails_on_the_network_the_site_is_unreachable(
    engine: Engine, failure: Exception
) -> None:
    fake_llm = FakeLLM([DANA])
    reader = FakeReader({path: failure for path in TEAM_PATHS})

    with pytest.raises(SiteUnreachable) as unreachable:
        make_provider(engine, fake_llm, reader).find(make_lead(), "owner")

    assert "harborpine" not in str(unreachable.value)
    assert len(reader.asked) == len(TEAM_PATHS) and fake_llm.sent == []


@pytest.mark.parametrize(
    "answer",
    [
        PageRefused("target not allowed"),
        urllib.error.HTTPError("https://x.example.com/team", 403, "Forbidden", Message(), None),
        ValueError("bad url"),
    ],
    ids=["refused by rule", "http status", "bad url"],
)
def test_pages_that_answered_or_were_refused_are_not_an_unreachable_site(
    engine: Engine, answer: Exception
) -> None:
    reader = FakeReader({path: answer for path in TEAM_PATHS})

    assert make_provider(engine, FakeLLM([DANA]), reader).find(make_lead(), "owner") == []


def test_one_page_that_was_read_makes_it_a_result_even_if_the_others_failed(
    engine: Engine,
) -> None:
    pages: dict[str, Any] = {path: ConnectionResetError("reset") for path in TEAM_PATHS}
    pages["/about"] = fixture_text("about_no_people.html")

    found = make_provider(engine, FakeLLM([NOBODY]), FakeReader(pages)).find(make_lead(), "owner")

    assert found == []


def two_pending(db: Session):
    first = pending_contact(db, company="Firm 0")
    second = pending_contact(db, company="Firm 1", campaign=db.get(Campaign, first.campaign_id))
    return first, second


def test_a_failing_model_ends_the_run_without_counting_a_lookup(
    db: Session, engine: Engine, recorder: CallRecorder, frozen_clock: Any, caplog
) -> None:
    caplog.set_level(logging.INFO)
    first, second = two_pending(db)
    fake_llm = FakeLLM([DANA], status=500)
    reader = FakeReader({"/team": fixture_text("team_three_partners.html")})
    provider = WebTeamContactProvider(fake_llm.client(), recorder, reader=reader)

    counts = search_contacts(
        db,
        provider,
        frozen_clock.now(),
        daily_cap=1,
        verifier=SequenceVerifier(),
        recorder=recorder,
    )

    assert counts == {"found": 0, "rejected": 0, "none": 0, "capped": 1}  # capped: only by the cap
    assert len(fake_llm.sent) == 1  # the second contact was never asked
    for contact in (first, second):
        db.refresh(contact)
        assert (contact.status, contact.rejection_reason, contact.search_attempts) == (
            "awaiting_person",
            None,
            0,
        )
    assert caplog.text.count("contact search aborted reason=provider_unavailable") == 1
    assert [(c.command, c.ok) for c in calls(db)] == [("extract_person", False)]
    # Nothing was spent: the same cap of one still allows a lookup afterwards.
    again = search_contacts(
        db,
        WebTeamContactProvider(FakeLLM([NOBODY]).client(), recorder, reader=reader),
        frozen_clock.now(),
        daily_cap=1,
        verifier=SequenceVerifier(),
        recorder=recorder,
    )
    assert again["none"] == 1


def test_a_failing_model_leaves_every_contact_unasked_when_the_cap_is_wide(
    db: Session, recorder: CallRecorder, frozen_clock: Any
) -> None:
    first, second = two_pending(db)
    fake_llm = FakeLLM([DANA], status=500)
    reader = FakeReader({"/team": fixture_text("team_three_partners.html")})
    provider = WebTeamContactProvider(fake_llm.client(), recorder, reader=reader)

    counts = search_contacts(
        db,
        provider,
        frozen_clock.now(),
        daily_cap=30,
        verifier=SequenceVerifier(),
        recorder=recorder,
    )

    assert counts == {"found": 0, "rejected": 0, "none": 0, "capped": 0}
    assert len(fake_llm.sent) == 1
    db.refresh(second)
    assert second.search_attempts == 0 and second.rejection_reason is None


class RefusingThenReading:
    """The first contact's site refuses every connection; the next one's pages read fine."""

    def __init__(self, page: str) -> None:
        self.page = page
        self.calls = 0

    def __call__(self, url: str, *, deadline: float | None = None) -> str:
        self.calls += 1
        if self.calls <= len(TEAM_PATHS):
            raise urllib.error.URLError(ConnectionRefusedError("refused"))
        if url.endswith("/about"):
            return self.page
        raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)


def test_a_site_that_refuses_connections_parks_the_contact_and_the_run_goes_on(
    db: Session, recorder: CallRecorder, frozen_clock: Any, caplog
) -> None:
    caplog.set_level(logging.INFO)
    first, second = two_pending(db)
    fake_llm = FakeLLM([NOBODY])
    reader = RefusingThenReading(fixture_text("about_no_people.html"))
    provider = WebTeamContactProvider(fake_llm.client(), recorder, reader=reader)

    counts = search_contacts(
        db,
        provider,
        frozen_clock.now(),
        daily_cap=30,
        verifier=SequenceVerifier(),
        recorder=recorder,
    )

    assert counts == {"found": 0, "rejected": 0, "none": 2, "capped": 0}
    db.refresh(first)
    assert (first.status, first.rejection_reason, first.search_attempts) == (
        "awaiting_person",
        "site_unreachable",
        1,
    )
    assert len(fake_llm.sent) == 1  # the second contact was asked in the same run
    db.refresh(second)
    assert (second.rejection_reason, second.search_attempts) == ("no_decision_maker", 1)
    assert "provider_unavailable" not in caplog.text
    assert [c.command for c in calls(db)] == ["extract_person"]  # none for the first


def test_an_unreachable_site_is_asked_again_tomorrow_and_gives_up_after_three(
    db: Session, recorder: CallRecorder, frozen_clock: Any
) -> None:
    pending = pending_contact(db)
    reader = FakeReader({path: ConnectionResetError("reset") for path in TEAM_PATHS})
    provider = WebTeamContactProvider(FakeLLM([NOBODY]).client(), recorder, reader=reader)
    for day in (9, 10, 11):
        frozen_clock.set(datetime(2026, 10, day, 12, 0, tzinfo=UTC))
        search_contacts(
            db,
            provider,
            frozen_clock.now(),
            daily_cap=30,
            verifier=SequenceVerifier(),
            recorder=recorder,
        )
        db.refresh(pending)
        assert pending.search_attempts == day - 8

    assert pending.rejection_reason == "verification_exhausted"
    assert len(reader.asked) == 3 * len(TEAM_PATHS)


def test_a_page_that_names_nobody_still_counts_and_parks_no_decision_maker(
    db: Session, recorder: CallRecorder, frozen_clock: Any
) -> None:
    first, second = two_pending(db)
    fake_llm = FakeLLM([NOBODY])
    reader = FakeReader({"/about": fixture_text("about_no_people.html")})
    provider = WebTeamContactProvider(fake_llm.client(), recorder, reader=reader)

    counts = search_contacts(
        db,
        provider,
        frozen_clock.now(),
        daily_cap=30,
        verifier=SequenceVerifier(),
        recorder=recorder,
    )

    assert counts == {"found": 0, "rejected": 0, "none": 2, "capped": 0}
    for contact in (first, second):
        db.refresh(contact)
        assert (contact.rejection_reason, contact.search_attempts) == ("no_decision_maker", 1)


# --- A time budget per lead ---------------------------------------------------------


def test_the_reader_gets_one_deadline_for_all_the_pages_of_a_lead(engine: Engine) -> None:
    reader = FakeReader(
        {path: f"Page {path} with enough words to be worth reading." for path in TEAM_PATHS}
    )
    provider = WebTeamContactProvider(
        FakeLLM([NOBODY]).client(),
        CallRecorder(make_session_factory(engine)),
        reader=reader,
        budget_seconds=60,
        clock=lambda: 1000.0,
    )

    provider.find(make_lead(), "owner")

    assert reader.deadlines == [1060.0] * 4


def test_a_lead_that_spends_its_budget_reads_no_further_page(engine: Engine) -> None:
    now = [0.0]

    def slow_reader(url: str, *, deadline: float | None = None) -> str:
        now[0] += 45.0  # each page takes 45 s of the 60 s budget
        return f"Team page at {url} with enough words to be worth reading."

    fake_llm = FakeLLM([NOBODY])
    provider = WebTeamContactProvider(
        fake_llm.client(),
        CallRecorder(make_session_factory(engine)),
        reader=slow_reader,
        clock=lambda: now[0],
    )

    assert provider.find(make_lead(), "owner") == []
    assert len(fake_llm.sent) == 2  # pages at 45 s and 90 s; the third is never opened
    assert now[0] == 90.0


def test_a_slow_site_ends_as_no_decision_maker_within_its_budget(
    db: Session, recorder: CallRecorder, frozen_clock: Any
) -> None:
    pending = pending_contact(db)
    opened: list[str] = []

    def sleepy_reader(url: str, *, deadline: float | None = None) -> str:
        opened.append(url)
        time.sleep(0.3)
        return f"Team page number {len(opened)} with enough words to be worth reading."

    provider = WebTeamContactProvider(
        FakeLLM([NOBODY]).client(), recorder, reader=sleepy_reader, budget_seconds=0.2
    )
    started = time.monotonic()

    counts = search_contacts(
        db,
        provider,
        frozen_clock.now(),
        daily_cap=30,
        verifier=SequenceVerifier(),
        recorder=recorder,
    )

    assert time.monotonic() - started < 2.0
    assert len(opened) == 1  # the budget was gone after the first page
    assert counts["none"] == 1
    db.refresh(pending)
    assert (pending.rejection_reason, pending.search_attempts) == ("no_decision_maker", 1)


def test_a_name_that_does_not_resolve_ends_as_site_unreachable_through_the_real_reader(
    db: Session, recorder: CallRecorder, frozen_clock: Any
) -> None:
    pending = pending_contact(db)
    fake_llm = FakeLLM([NOBODY])

    def no_such_name(host: str, port: Any) -> list:
        raise socket.gaierror("Name or service not known")

    def real_reader(url: str, *, deadline: float | None = None) -> str:
        return read_page(url, deadline=deadline, resolver=no_such_name, opener=never_open)

    def never_open(request: Any, timeout: float) -> None:
        raise AssertionError("nothing may be opened for a name that does not resolve")

    provider = WebTeamContactProvider(fake_llm.client(), recorder, reader=real_reader)

    counts = search_contacts(
        db,
        provider,
        frozen_clock.now(),
        daily_cap=30,
        verifier=SequenceVerifier(),
        recorder=recorder,
    )

    assert counts == {"found": 0, "rejected": 0, "none": 1, "capped": 0}
    assert fake_llm.sent == []  # no page, no model call
    db.refresh(pending)
    assert (pending.rejection_reason, pending.search_attempts) == ("site_unreachable", 1)

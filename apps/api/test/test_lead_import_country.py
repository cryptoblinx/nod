"""The importer outside the United States, and the two faults a save could leave behind."""

import pytest
from sqlalchemy import func, select
from test_lead_import import (
    ALREADY,
    as_new,
    lead_count,
    nod_campaign,
    row,
    save_judged,
    saved,
    verdicts,
)

from nod.db.models import Contact, Lead, LeadImportRow
from nod.domain import operator
from nod.domain.intake import take_leads
from nod.domain.lead_import import NEW_LEAD, judge_rows

SPAIN = {"country": "es", "state": "Madrid", "city": "Madrid"}


def spanish_row(sheet_row: int = 2, **changes) -> dict:
    return row(sheet_row, company="Gestoria Sol", **{**SPAIN, **changes})


def test_a_row_takes_its_own_country_and_keeps_its_region_as_written(db, frozen_clock) -> None:
    nod_campaign(db)
    [judged] = judge_rows(db, [spanish_row()])
    assert (judged.verdict, judged.country, judged.region, judged.us_state) == (
        NEW_LEAD,
        "ES",
        "Madrid",
        None,
    )

    saved(db, frozen_clock, spanish_row())

    lead = db.scalars(select(Lead)).one()
    assert (lead.country, lead.region, lead.city) == ("ES", "Madrid", "Madrid")
    stored = db.scalars(select(LeadImportRow)).one()
    assert (stored.country, stored.us_state, stored.lead_id) == ("ES", None, lead.id)


def test_a_row_outside_the_united_states_needs_no_state(db) -> None:
    assert verdicts(db, spanish_row(state=None)) == [(NEW_LEAD, None)]
    assert verdicts(db, row(state=None)) == [("no_region", None)]  # the default country is US
    assert verdicts(db, row(state="zz")) == [("outside_us", None)]


def test_a_blank_country_is_the_operators_default(db) -> None:
    with operator.override(default_country="MX"):
        [judged] = judge_rows(db, [row(state="Jalisco", country="  ")])
    assert (judged.verdict, judged.country, judged.region) == (NEW_LEAD, "MX", "Jalisco")


@pytest.mark.parametrize("country", ["Spain", "E", "E1", "ÉS"])
def test_a_country_that_is_not_a_two_letter_code_is_refused(db, country) -> None:
    assert verdicts(db, row(country=country)) == [("invalid_country", None)]


def test_the_recipient_policy_decides_which_countries_enter(db) -> None:
    mexico = row(3, company="Luna Accounting", country="MX", state="Jalisco")
    assert verdicts(db, spanish_row(), mexico) == [(NEW_LEAD, None), (NEW_LEAD, None)]
    with operator.override(recipient_policy="block_eu"):
        assert verdicts(db, spanish_row(), mexico) == [
            ("country_not_allowed", None),
            (NEW_LEAD, None),
        ]
    with operator.override(recipient_policy="us_only"):
        assert verdicts(db, spanish_row(), mexico) == [
            ("country_not_allowed", None),
            ("country_not_allowed", None),
        ]


def test_an_address_on_an_eu_domain_is_refused_only_when_the_policy_blocks_it(db) -> None:
    person = {"person": "Ana", "email": "ana@firma.es"}
    assert verdicts(db, row(**person)) == [(NEW_LEAD, None)]
    with operator.override(recipient_policy="block_eu"):
        assert verdicts(db, row(**person)) == [("eu_email", None)]


def test_intake_gives_a_contact_to_a_lead_the_policy_allows(db, frozen_clock) -> None:
    nod_campaign(db)
    saved(db, frozen_clock, spanish_row(), row(3))
    with operator.override(recipient_policy="us_only"):
        assert take_leads(db, frozen_clock.now())["skipped_region"] == 1
    counts = take_leads(db, frozen_clock.now())
    assert (counts["created"], counts["skipped_region"]) == (1, 0)
    by_country = dict(db.execute(select(Contact.country, Contact.us_state)).all())
    # A region outside the United States is never read as a state.
    assert by_country == {"US": "TX", "ES": None}


def test_a_posting_another_sheet_saved_a_moment_ago_leaves_no_lead_without_a_row(
    db, frozen_clock
) -> None:
    nod_campaign(db)
    link = "https://jobs.example.com/shared/1"
    stale = judge_rows(db, [row(2, company="Late Sheet Co", link=link)])
    saved(db, frozen_clock, row(2, company="Early Sheet Co", link=link))
    other = judge_rows(db, [row(3, company="Fresh Co")])

    # The stale preview still says `new_lead` for a posting that is now stored.
    save_judged(db, frozen_clock, [*as_new(stale), *other])

    companies = set(db.scalars(select(Lead.company)))
    assert companies == {"Early Sheet Co", "Fresh Co"}  # no lead for the row that was not stored
    orphans = db.scalar(
        select(func.count())
        .select_from(Lead)
        .where(
            Lead.id.not_in(select(LeadImportRow.lead_id).where(LeadImportRow.lead_id.is_not(None)))
        )
    )
    assert orphans == 0


def test_one_company_is_one_lead_whether_or_not_a_sheet_carries_its_website(
    db, frozen_clock
) -> None:
    nod_campaign(db)
    site = "https://northwind.example.com"
    saved(db, frozen_clock, row(2, website=site))
    assert verdicts(db, row(3, website=None)) == [(ALREADY, "qualified")]
    saved(db, frozen_clock, row(4, company="Harbor Books", website=None))
    assert verdicts(db, row(5, company="Harbor Books", website="https://harbor.example.com")) == [
        (ALREADY, "qualified")
    ]
    # The same name in another state is another company.
    assert verdicts(db, row(6, state="CA", website=None)) == [(NEW_LEAD, None)]
    assert lead_count(db) == 2

"""The operator's process-wide values: the day's zone, the recipient policy, the default country."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from nod.config import Settings
from nod.domain import operator
from nod.domain.drafting.compose_candidates import day_bounds, review_date


def _settings(**values) -> Settings:
    return Settings(database_url="postgresql+psycopg://x/y", _env_file=None, **values)


def test_defaults_before_anything_is_configured():
    assert operator.day_zone() == ZoneInfo("UTC")
    assert operator.recipient_policy() == "any"
    assert operator.default_country() == "US"


def test_settings_defaults_match_the_unconfigured_values():
    settings = _settings()
    assert (settings.timezone, settings.recipient_policy, settings.default_country) == (
        "UTC",
        "any",
        "US",
    )


def test_configure_takes_the_settings_values():
    operator.configure(
        _settings(timezone="Asia/Tokyo", recipient_policy="block_eu", default_country="jp")
    )
    assert operator.timezone_name() == "Asia/Tokyo"
    assert operator.recipient_policy() == "block_eu"
    assert operator.default_country() == "JP"


def test_override_puts_the_previous_values_back():
    with operator.override(timezone="Europe/Madrid"):
        assert operator.timezone_name() == "Europe/Madrid"
    assert operator.timezone_name() == "UTC"


def test_unknown_timezone_is_refused_without_echoing_it():
    with pytest.raises(ValidationError) as caught:
        _settings(timezone="Mars/Olympus")
    assert "IANA time zone" in str(caught.value)
    assert "Olympus" not in str(caught.value)


@pytest.mark.parametrize("value", ["USA", "1A", "é1"])
def test_default_country_must_be_two_letters(value):
    with pytest.raises(ValidationError):
        _settings(default_country=value)


def test_unknown_recipient_policy_is_refused():
    with pytest.raises(ValidationError):
        _settings(recipient_policy="eu_only")


def test_the_review_day_follows_the_operators_zone():
    late = datetime(2026, 3, 10, 23, 30, tzinfo=UTC)
    assert review_date(late) == date(2026, 3, 10)
    with operator.override(timezone="Europe/Madrid"):
        assert review_date(late) == date(2026, 3, 11)
        start, end = day_bounds(late)
        assert start == datetime(2026, 3, 11, tzinfo=ZoneInfo("Europe/Madrid"))
        assert (end - start).days == 1
    with operator.override(timezone="America/Los_Angeles"):
        assert review_date(datetime(2026, 3, 10, 3, 0, tzinfo=UTC)) == date(2026, 3, 9)

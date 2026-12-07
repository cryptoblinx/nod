"""The test database URL carries the local postgres superuser password: no report may show it."""

import pytest
from fixtures.database import MaskedUrl, require_test_database

from nod.config import Settings

MARKER = "DUMMYPW123"  # stands in for the password; must never appear in a report
URL = f"postgresql+psycopg://postgres:{MARKER}@127.0.0.1:5432/nod_test"


def _failing_database_test(test_db_url: MaskedUrl, app_settings: Settings) -> None:
    # A database test failing for an unrelated reason, with the usual fixtures as its arguments.
    assert app_settings.bind_port == 1


def test_a_failing_test_report_does_not_show_the_password() -> None:
    url = MaskedUrl(URL)
    settings = Settings(database_url=url, migrations_database_url=url, _env_file=None)
    with pytest.raises(AssertionError) as failure:
        _failing_database_test(url, settings)
    report = str(failure.getrepr(style="long", funcargs=True, showlocals=True))
    assert "_failing_database_test" in report  # the report covers the failing frame
    assert "test_db_url = " in report  # and prints its arguments, which is how the leak happened
    assert MARKER not in report


def _failing_bootstrap_test(admin_url: MaskedUrl) -> None:
    # A bootstrap test failing for an unrelated reason, with the admin URL as its argument.
    assert len("unrelated") == 0


def test_a_failing_bootstrap_report_does_not_show_the_admin_password() -> None:
    # The admin URL is the postgres superuser login, the most sensitive value in the test setup.
    url = MaskedUrl(URL.replace("nod_test", "postgres"))
    with pytest.raises(AssertionError) as failure:
        _failing_bootstrap_test(url)
    report = str(failure.getrepr(style="long", funcargs=True, showlocals=True))
    assert "_failing_bootstrap_test" in report
    assert "admin_url = " in report
    assert MARKER not in report


def test_the_masked_url_is_still_the_real_url() -> None:
    url = MaskedUrl(URL)
    assert url == URL
    assert str(url) == URL
    assert "***" in repr(url)
    assert MARKER not in repr(url)


def test_the_fixture_hands_out_a_masked_url(test_db_url) -> None:
    assert isinstance(test_db_url, MaskedUrl)
    # The masking is checked on a URL with a known fake password: the configured URL may have
    # none (trust authentication), and then there is nothing to mask.
    masked = require_test_database(URL)
    assert isinstance(masked, MaskedUrl)
    assert "***" in repr(masked)
    assert MARKER not in repr(masked)


def test_the_admin_fixture_hands_out_a_masked_url(admin_url) -> None:
    # Same as test_db_url: the type is what is checked, as the configured URL may have no password.
    assert isinstance(admin_url, MaskedUrl)

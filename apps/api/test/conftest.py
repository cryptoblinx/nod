"""Shared fixtures live in test/fixtures/; importing them here makes them visible to every test."""

import pytest
from fixtures.api import app_settings, client, signed_in  # noqa: F401
from fixtures.auth import admin_user  # noqa: F401
from fixtures.bootstrap import names  # noqa: F401
from fixtures.cli import cli_env  # noqa: F401
from fixtures.clock import frozen_clock  # noqa: F401
from fixtures.contacts_world import recorder  # noqa: F401
from fixtures.database import admin_url, db, engine, migrated_engine, test_db_url  # noqa: F401
from fixtures.gmail import gmail, service_account_file, settings_google  # noqa: F401
from fixtures.graph import settings_microsoft, transport  # noqa: F401
from fixtures.logging import clean_root_logger  # noqa: F401
from fixtures.outreach_world import api_world  # noqa: F401
from fixtures.send_world import world  # noqa: F401

from nod import config
from nod.cli import db_commands
from nod.domain import operator


@pytest.fixture(autouse=True)
def _no_local_settings_files(request, monkeypatch, tmp_path_factory):
    """A developer's own etc/nod.env and etc/migrations.env never change what a test sees.

    Tests of the files' own locations opt out with the `real_settings_files` marker.
    """
    if request.node.get_closest_marker("real_settings_files"):
        yield
        return
    absent = tmp_path_factory.getbasetemp() / "no-settings-file"
    app_file, owner_file = absent / "nod.env", absent / "migrations.env"
    monkeypatch.setitem(config.Settings.model_config, "env_file", None)
    monkeypatch.setattr(config, "ENV_FILE", app_file)
    monkeypatch.setattr(config, "MIGRATIONS_ENV_FILE", owner_file)
    monkeypatch.setattr(config.get_migration_settings, "__defaults__", ((app_file, owner_file),))
    monkeypatch.setattr(db_commands, "ENV_FILE", app_file)
    monkeypatch.setattr(db_commands, "MIGRATIONS_ENV_FILE", owner_file)
    yield


@pytest.fixture(autouse=True)
def _operator_defaults():
    """Every test starts and ends with nothing set by an earlier app or worker in the process."""
    operator.reset()
    yield
    operator.reset()


@pytest.fixture
def us_only_policy(monkeypatch):
    """The strictest recipient policy, for the app a test builds and for direct domain calls."""
    monkeypatch.setenv("NOD_RECIPIENT_POLICY", "us_only")
    with operator.override(recipient_policy="us_only"):
        yield


@pytest.fixture
def madrid_day(monkeypatch):
    """A day zone away from UTC, for tests that place events around a local midnight."""
    monkeypatch.setenv("NOD_TIMEZONE", "Europe/Madrid")
    with operator.override(timezone="Europe/Madrid"):
        yield

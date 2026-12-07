"""The settings template under etc/ names only real settings and loads as shipped."""

import re

from nod.config import ENV_PREFIX, REPO_ROOT, Settings

TEMPLATE = REPO_ROOT / "etc" / "nod.env.example"
URL = "postgresql+psycopg://app:pw@127.0.0.1:5432/nod"
ASSIGNMENT = re.compile(r"^(# )?(NOD_[A-Z0-9_]+)=(.*)$")


def _lines() -> list[tuple[bool, str, str]]:
    """(active, name, value) for every assignment, commented out or not."""
    found = []
    for line in TEMPLATE.read_text(encoding="utf-8").splitlines():
        match = ASSIGNMENT.match(line)
        if match:
            found.append((match[1] is None, match[2], match[3]))
    return found


def _field(name: str) -> str:
    return name.removeprefix(ENV_PREFIX).lower()


def test_every_name_in_the_template_is_a_setting() -> None:
    names = {_field(name) for _, name, _ in _lines()}
    assert names
    assert names - set(Settings.model_fields) == set()


def test_the_template_covers_what_an_operator_sets() -> None:
    names = {_field(name) for _, name, _ in _lines()}
    # Paths and timings with working defaults are documented, not listed in the template.
    internal = {
        "migrations_database_url",
        "bind_host",
        "bind_port",
        "web_dist",
        "log_dir",
        "session_idle_hours",
        "login_attempts_per_minute",
        "worker_beat_seconds",
        "worker_stale_minutes",
        "dryrun_outbox",
        "dryrun_inbox",
        "dryrun_sent",
    }
    assert set(Settings.model_fields) - names - internal == set()


def test_the_template_as_shipped_is_a_dry_run() -> None:
    active = {_field(name): value for on, name, value in _lines() if on}
    settings = Settings(database_url=URL, _env_file=None, **active)
    assert settings.drafter == "dry_run"
    assert settings.contact_provider == "dry_run"
    assert settings.email_verifier == "dry_run"
    assert settings.mail_reader == "dry_run"
    assert settings.mail_provider == "none"
    assert settings.llm_provider == "none"
    assert settings.cookie_secure is False


def test_the_template_holds_no_secret_and_no_real_address() -> None:
    for _, name, value in _lines():
        if any(word in name for word in ("KEY", "SECRET", "PASSWORD")):
            assert value in ("", "<key>", "<secret>"), name
        if "@" in value:
            assert re.search(r"@([a-z0-9-]+\.)*example\.com", value) or "<password>" in value, name

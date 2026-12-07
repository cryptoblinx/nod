import inspect
import os
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from nod.config import (
    ENV_FILE,
    MIGRATIONS_ENV_FILE,
    REPO_ROOT,
    ConfigError,
    Settings,
    get_migration_settings,
)

# These tests are about the settings files themselves.
pytestmark = pytest.mark.real_settings_files

URL = "postgresql+psycopg://u:p@127.0.0.1:5432/db"
OWNER = "postgresql+psycopg://owner:secret@127.0.0.1:5432/db"
OLD_OWNER = "postgresql+psycopg://old_owner:secret@127.0.0.1:5432/db"
ENV_OWNER = "postgresql+psycopg://env_owner:secret@127.0.0.1:5432/db"


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide every ambient AO_* and NOD_* variable: a developer terminal may have them set."""
    for name in [n for n in os.environ if n.startswith(("AO_", "NOD_"))]:
        monkeypatch.delenv(name, raising=False)


def _write(path: Path, *lines: str) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_the_public_panel_address_defaults_to_loopback_and_reads_its_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NOD_PUBLIC_PANEL_URL", raising=False)
    assert Settings(database_url=URL, _env_file=None).public_panel_url == "http://127.0.0.1:8400"
    monkeypatch.setenv("NOD_PUBLIC_PANEL_URL", "https://panel.example.com")
    assert Settings(database_url=URL, _env_file=None).public_panel_url == (
        "https://panel.example.com"
    )


def test_defaults_are_loopback_and_secure() -> None:
    settings = Settings(database_url=URL, _env_file=None)
    assert settings.bind_host == "127.0.0.1"
    assert settings.bind_port == 8400
    assert settings.cookie_secure is True
    assert settings.session_idle_hours == 12
    assert settings.login_attempts_per_minute == 5


def test_migrations_url_falls_back_to_database_url() -> None:
    assert Settings(database_url=URL, _env_file=None).effective_migrations_url == URL
    owner = "postgresql+psycopg://o:p@127.0.0.1:5432/db"
    settings = Settings(database_url=URL, migrations_database_url=owner, _env_file=None)
    assert settings.effective_migrations_url == owner


def test_missing_database_url_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOD_DATABASE_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.20", "::"])
def test_non_loopback_bind_is_rejected(host: str) -> None:
    with pytest.raises(ValidationError, match="loopback"):
        Settings(database_url=URL, bind_host=host, _env_file=None)


@pytest.mark.parametrize("host", ["192.168.1.20", "::"])
def test_a_container_may_listen_on_every_ipv4_interface_and_nothing_else(
    host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOD_CONTAINER", "1")
    inside = Settings(database_url=URL, bind_host="0.0.0.0", _env_file=None)
    assert inside.bind_host == "0.0.0.0"
    with pytest.raises(ValidationError, match="loopback"):
        Settings(database_url=URL, bind_host=host, _env_file=None)


def test_the_container_flag_comes_from_its_own_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOD_BIND_HOST", "0.0.0.0")
    with pytest.raises(ValidationError, match="loopback"):
        Settings(database_url=URL, _env_file=None)
    monkeypatch.setenv("NOD_CONTAINER", "1")
    assert Settings(database_url=URL, _env_file=None).bind_host == "0.0.0.0"


def test_a_settings_file_cannot_lift_the_loopback_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOD_CONTAINER", raising=False)
    monkeypatch.delenv("NOD_BIND_HOST", raising=False)
    file = _write(tmp_path / "app.env", "NOD_CONTAINER=1", "NOD_BIND_HOST=0.0.0.0")
    with pytest.raises(ValidationError, match="loopback"):
        Settings(database_url=URL, _env_file=file)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_loopback_binds_are_accepted(host: str) -> None:
    assert Settings(database_url=URL, bind_host=host, _env_file=None).bind_host == host


def test_repo_root_points_at_repository() -> None:
    assert (REPO_ROOT / "apps" / "api" / "pyproject.toml").is_file()


def test_the_two_env_files_live_in_etc() -> None:
    assert ENV_FILE == REPO_ROOT / "etc" / "nod.env"
    assert MIGRATIONS_ENV_FILE == REPO_ROOT / "etc" / "migrations.env"


def test_services_read_only_the_app_env_file() -> None:
    # get_settings() builds a plain Settings(), which uses this config. The services run as
    # accounts that cannot read the migrations file, so it must never appear here.
    assert Settings.model_config["env_file"] == ENV_FILE


def test_migration_settings_read_the_app_file_first_then_the_migrations_file() -> None:
    default = inspect.signature(get_migration_settings).parameters["env_files"].default
    assert default == (ENV_FILE, MIGRATIONS_ENV_FILE)


def test_migration_settings_take_the_owner_url_from_the_migrations_file(
    tmp_path, clean_env
) -> None:
    app_file = _write(tmp_path / "app.env", f"NOD_DATABASE_URL={URL}")
    mig_file = _write(tmp_path / "migrations.env", f"NOD_MIGRATIONS_DATABASE_URL={OWNER}")
    settings = get_migration_settings((app_file, mig_file))
    assert settings.effective_migrations_url == OWNER
    assert settings.database_url == URL


def test_service_settings_do_not_see_the_migrations_file(tmp_path, clean_env) -> None:
    app_file = _write(tmp_path / "app.env", f"NOD_DATABASE_URL={URL}")
    _write(tmp_path / "migrations.env", f"NOD_MIGRATIONS_DATABASE_URL={OWNER}")
    settings = Settings(_env_file=app_file)
    assert settings.migrations_database_url is None
    assert settings.effective_migrations_url == URL


def test_an_install_that_still_keeps_the_owner_url_in_the_app_file_keeps_migrating(
    tmp_path, clean_env
) -> None:
    # Installs from before the split (the main-PC trial) have both URLs in the app file and no
    # migrations file at all; a missing file must be skipped, not fail.
    legacy = _write(
        tmp_path / "app.env", f"NOD_DATABASE_URL={URL}", f"NOD_MIGRATIONS_DATABASE_URL={OWNER}"
    )
    missing = tmp_path / "does-not-exist.env"
    assert not missing.exists()
    assert get_migration_settings((legacy, missing)).effective_migrations_url == OWNER


def test_the_migrations_file_wins_over_an_older_owner_url_in_the_app_file(
    tmp_path, clean_env
) -> None:
    app_file = _write(
        tmp_path / "app.env", f"NOD_DATABASE_URL={URL}", f"NOD_MIGRATIONS_DATABASE_URL={OLD_OWNER}"
    )
    mig_file = _write(tmp_path / "migrations.env", f"NOD_MIGRATIONS_DATABASE_URL={OWNER}")
    assert get_migration_settings((app_file, mig_file)).effective_migrations_url == OWNER


def test_a_real_environment_variable_beats_both_files(
    tmp_path, clean_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_file = _write(
        tmp_path / "app.env", f"NOD_DATABASE_URL={URL}", f"NOD_MIGRATIONS_DATABASE_URL={OLD_OWNER}"
    )
    mig_file = _write(tmp_path / "migrations.env", f"NOD_MIGRATIONS_DATABASE_URL={OWNER}")
    monkeypatch.setenv("NOD_MIGRATIONS_DATABASE_URL", ENV_OWNER)
    assert get_migration_settings((app_file, mig_file)).effective_migrations_url == ENV_OWNER


def test_repr_hides_both_database_urls() -> None:
    settings = Settings(
        database_url="postgresql+psycopg://app:s3cretpw@127.0.0.1:5432/db",
        migrations_database_url="postgresql+psycopg://owner:0wnerpw@127.0.0.1:5432/db",
        _env_file=None,
    )
    text = repr(settings)
    assert "s3cretpw" not in text
    assert "0wnerpw" not in text
    assert "bind_port=8400" in text  # the other fields are still shown


def test_llm_drafter_needs_a_provider_and_model(clean_env: None) -> None:
    with pytest.raises(ValidationError):
        Settings(database_url=URL, drafter="llm", _env_file=None)
    with pytest.raises(ValidationError):
        Settings(database_url=URL, drafter="llm", llm_provider="anthropic", _env_file=None)
    with pytest.raises(ValidationError):  # anthropic needs its key
        Settings(
            database_url=URL, drafter="llm", llm_provider="anthropic", llm_model="m", _env_file=None
        )
    settings = Settings(
        database_url=URL,
        drafter="llm",
        llm_provider="anthropic",
        llm_model="strong-model",
        llm_api_key="test-key",
        _env_file=None,
    )
    assert settings.llm_api_key is not None
    assert settings.llm_api_key.get_secret_value() == "test-key"
    assert settings.llm_cheap_model == "strong-model"  # defaults to the strong one
    assert "test-key" not in repr(settings)
    assert "test-key" not in str(settings)


def test_the_llm_settings_read_their_variables(
    monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    monkeypatch.setenv("NOD_LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("NOD_LLM_API_KEY", " key-1 ")
    monkeypatch.setenv("NOD_LLM_MODEL", "big")
    monkeypatch.setenv("NOD_LLM_CHEAP_MODEL", "small")
    monkeypatch.setenv("NOD_LLM_PRICE_STRONG", "3.00/15.00")
    monkeypatch.setenv("NOD_LLM_PRICE_CHEAP", " 0.8 / 4 ")
    settings = Settings(database_url=URL, _env_file=None)
    assert settings.llm_api_key is not None and settings.llm_api_key.get_secret_value() == "key-1"
    assert (settings.llm_model, settings.llm_cheap_model) == ("big", "small")
    assert settings.llm_price_strong == (Decimal("3.00"), Decimal("15.00"))
    assert settings.llm_price_cheap == (Decimal("0.8"), Decimal("4"))
    assert settings.llm_base_url is None


@pytest.mark.parametrize("price", ["3.00", "a/b", "1/2/3", "-1/2", "nan/1", "/"])
def test_bad_price_format_is_rejected(price: str) -> None:
    with pytest.raises(ValidationError) as failure:
        Settings(database_url=URL, llm_price_strong=price, _env_file=None)
    message = str(failure.value)
    assert "llm_price_strong" in message
    assert 'a price is "input/output" in USD per million tokens' in message


def test_a_blank_price_is_no_price() -> None:
    settings = Settings(database_url=URL, llm_price_strong="  ", _env_file=None)
    assert settings.llm_price_strong is None


def test_the_drafter_is_disabled_by_default(
    monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    settings = Settings(database_url=URL, _env_file=None)
    assert settings.drafter == "disabled"
    assert settings.llm_provider == "none"
    assert settings.llm_api_key is None


def test_a_validation_error_does_not_echo_the_key_or_the_database_url() -> None:
    with pytest.raises(ValidationError) as failure:
        Settings(
            database_url="postgresql+psycopg://app:s3cretpw@127.0.0.1:5432/db",
            drafter="llm",
            llm_provider="anthropic",
            llm_api_key="test-key",
            _env_file=None,
        )
    assert "test-key" not in str(failure.value)
    assert "s3cretpw" not in str(failure.value)


def test_public_host_defaults_to_none_and_reads_its_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NOD_PUBLIC_HOST", raising=False)
    assert Settings(database_url=URL, _env_file=None).public_host is None
    monkeypatch.setenv("NOD_PUBLIC_HOST", "Unsub.Example.COM")
    assert Settings(database_url=URL, _env_file=None).public_host == "unsub.example.com"
    monkeypatch.setenv("NOD_PUBLIC_HOST", " ")
    assert Settings(database_url=URL, _env_file=None).public_host is None


@pytest.mark.parametrize(
    "value", ["https://unsub.example.com", "unsub.example.com:8400", "unsub.example.com/u", "a b"]
)
def test_public_host_must_be_a_bare_hostname(value: str) -> None:
    with pytest.raises(ValidationError):
        Settings(database_url=URL, public_host=value, _env_file=None)


def test_a_negative_verifier_cost_is_refused_without_echoing_it() -> None:
    with pytest.raises(ValidationError) as failure:
        Settings(database_url=URL, email_verifier_cost_usd="-0.0731", _env_file=None)
    assert "-0.0731" not in str(failure.value)
    assert Settings(database_url=URL, email_verifier_cost_usd="0", _env_file=None)


def test_the_web_team_contact_provider_needs_a_provider_and_model(
    clean_env: None,
) -> None:
    with pytest.raises(ValidationError) as failure:
        Settings(database_url=URL, contact_provider="web_team", _env_file=None)
    assert "contact_provider" in str(failure.value)
    with pytest.raises(ValidationError):
        Settings(
            database_url=URL,
            contact_provider="web_team",
            llm_provider="ollama",
            _env_file=None,
        )
    settings = Settings(
        database_url=URL,
        contact_provider="web_team",
        llm_provider="anthropic",
        llm_model="m",
        llm_api_key="test-key",
        _env_file=None,
    )
    assert settings.contact_provider == "web_team"
    assert "test-key" not in repr(settings)


def test_the_reply_classifier_needs_a_provider_and_model(clean_env: None) -> None:
    with pytest.raises(ValidationError):
        Settings(database_url=URL, reply_classifier="llm", _env_file=None)


def test_the_mail_provider_is_off_by_default_and_reads_its_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "PROVIDER",
        "TENANT",
        "CLIENT_ID",
        "CLIENT_SECRET",
        "USER",
        "SERVICE_ACCOUNT_JSON",
    ):
        monkeypatch.delenv(f"NOD_MAIL_{name}", raising=False)
    settings = Settings(database_url=URL, _env_file=None)
    assert settings.mail_provider == "none"
    assert settings.mail_client_secret is None

    monkeypatch.setenv("NOD_MAIL_PROVIDER", "microsoft")
    monkeypatch.setenv("NOD_MAIL_TENANT", "00000000-0000-0000-0000-000000000000")
    monkeypatch.setenv("NOD_MAIL_CLIENT_ID", "11111111-1111-1111-1111-111111111111")
    monkeypatch.setenv("NOD_MAIL_CLIENT_SECRET", "a-secret")
    monkeypatch.setenv("NOD_MAIL_USER", "sender@send.example.com")
    monkeypatch.setenv("NOD_MAIL_SERVICE_ACCOUNT_JSON", "/etc/outreach/key.json")
    settings = Settings(database_url=URL, _env_file=None)
    assert settings.mail_provider == "microsoft"
    assert settings.mail_client_secret.get_secret_value() == "a-secret"
    assert settings.mail_user == "sender@send.example.com"
    assert settings.mail_service_account_json == Path("/etc/outreach/key.json")


@pytest.mark.parametrize(
    "missing", ["mail_tenant", "mail_client_id", "mail_client_secret", "mail_user"]
)
def test_the_microsoft_provider_needs_all_four_settings(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    for name in ("PROVIDER", "TENANT", "CLIENT_ID", "CLIENT_SECRET", "USER"):
        monkeypatch.delenv(f"NOD_MAIL_{name}", raising=False)
    values = {
        "mail_tenant": "contoso.example.com",
        "mail_client_id": "client",
        "mail_client_secret": "a-secret",
        "mail_user": "sender@send.example.com",
    }
    Settings(database_url=URL, mail_provider="microsoft", **values, _env_file=None)
    del values[missing]
    with pytest.raises(ValidationError, match="NOD_MAIL_TENANT"):
        Settings(database_url=URL, mail_provider="microsoft", **values, _env_file=None)


@pytest.mark.parametrize("tenant", ["a/b", "a b", "a?x=1", "../x", "-x", ""])
def test_a_tenant_that_is_not_a_path_segment_is_refused(tenant: str) -> None:
    with pytest.raises(ValidationError, match="tenant"):
        Settings(database_url=URL, mail_tenant=tenant, _env_file=None)


def test_the_provider_reader_needs_a_provider() -> None:
    with pytest.raises(ValidationError, match="NOD_MAIL_PROVIDER"):
        Settings(database_url=URL, mail_reader="provider", _env_file=None)


def test_the_google_provider_needs_a_readable_key_file_and_a_mailbox(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("PROVIDER", "USER", "SERVICE_ACCOUNT_JSON"):
        monkeypatch.delenv(f"NOD_MAIL_{name}", raising=False)
    key = tmp_path / "service-account.json"
    key.write_text("{}", encoding="utf-8")
    values = {"mail_user": "sender@send.example.com", "mail_service_account_json": key}

    settings = Settings(database_url=URL, mail_provider="google", **values, _env_file=None)
    assert settings.mail_service_account_json == key

    for missing in values:
        partial = {k: v for k, v in values.items() if k != missing}
        with pytest.raises(ValidationError, match="NOD_MAIL_SERVICE_ACCOUNT_JSON"):
            Settings(database_url=URL, mail_provider="google", **partial, _env_file=None)
    for not_a_file in (tmp_path / "missing.json", tmp_path):
        with pytest.raises(ValidationError, match="readable file"):
            Settings(
                database_url=URL,
                mail_provider="google",
                mail_user="sender@send.example.com",
                mail_service_account_json=not_a_file,
                _env_file=None,
            )
    # The microsoft provider is untouched: it does not look at the key file.
    Settings(
        database_url=URL,
        mail_provider="microsoft",
        mail_tenant="contoso.example.com",
        mail_client_id="client",
        mail_client_secret="a-secret",
        mail_user="sender@send.example.com",
        mail_service_account_json=tmp_path / "missing.json",
        _env_file=None,
    )


def test_test_recipients_default_to_none_and_read_a_normalised_comma_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NOD_TEST_RECIPIENTS, the owner's own test mailboxes, compared in normal form."""
    monkeypatch.delenv("NOD_TEST_RECIPIENTS", raising=False)
    assert Settings(database_url=URL, _env_file=None).test_recipients == ()

    monkeypatch.setenv("NOD_TEST_RECIPIENTS", " Alex@Test.Example.com , ops@test.example.com,,")
    settings = Settings(database_url=URL, _env_file=None)

    assert settings.test_recipients == ("alex@test.example.com", "ops@test.example.com")
    monkeypatch.setenv("NOD_TEST_RECIPIENTS", "")
    assert Settings(database_url=URL, _env_file=None).test_recipients == ()


def test_an_invalid_test_recipient_is_refused_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOD_TEST_RECIPIENTS", "owner@test.example.com, not an address@x")

    with pytest.raises(ValidationError) as caught:
        Settings(database_url=URL, _env_file=None)

    assert "not an address" not in str(caught.value)
    assert "owner@test" not in str(caught.value)


def test_assistant_name_is_parsed_and_a_bad_value_is_a_validation_error_without_the_value() -> None:
    settings = Settings(
        database_url=URL,
        _env_file=None,
        assistant_name="Ada Test, sales@example.com=Sam Reply",
    )
    assert settings.assistant_name == "Ada Test, sales@example.com=Sam Reply"
    assert settings.reply_signing.name_for("sales@example.com") == "Sam Reply"
    assert settings.reply_signing.name_for("other@example.com") == "Ada Test"

    with pytest.raises(ValidationError) as refused:
        Settings(database_url=URL, _env_file=None, assistant_name="Ada Test, Leaky Second Name")
    assert "assistant_name" in str(refused.value)
    assert "Leaky" not in str(refused.value)
    assert "Ada Test" not in str(refused.value)


def test_postal_address_is_stripped_and_blank_means_not_set() -> None:
    settings = Settings(
        database_url=URL, _env_file=None, postal_address="  100 Main Street, Miami, FL 33101  "
    )
    assert settings.postal_address == "100 Main Street, Miami, FL 33101"
    # A template line is one valid line: it loads and keeps G3 and live closed.
    marked = Settings(database_url=URL, _env_file=None, postal_address="<street>, Miami, FL <zip>")
    assert marked.postal_address == "<street>, Miami, FL <zip>"
    assert Settings(database_url=URL, _env_file=None, postal_address="   ").postal_address is None


@pytest.mark.parametrize(
    "value",
    [
        "100 Leaky Street\nMiami, FL 33101",
        "100 Leaky Street\tMiami, FL 33101",
        "100 Leaky Street, Miami, FL 33101 " + "x" * 500,
    ],
    ids=["newline", "tab", "longer-than-the-footer-column"],
)
def test_a_postal_address_that_is_not_one_short_line_is_refused_without_echoing_it(
    value: str,
) -> None:
    with pytest.raises(ValidationError) as refused:
        Settings(database_url=URL, _env_file=None, postal_address=value)

    assert "postal_address must be one printable line of at most 500 characters" in str(
        refused.value
    )
    assert "Leaky" not in str(refused.value)


def test_a_postal_address_of_exactly_the_footer_limit_loads() -> None:
    value = "1" + " Main Street" * 41 + "x" * 7
    assert len(value) == 500

    assert Settings(database_url=URL, _env_file=None, postal_address=value).postal_address == value


def test_without_an_assistant_name_nothing_is_configured() -> None:
    signing = Settings(database_url=URL, _env_file=None).reply_signing

    assert not signing.names.configured
    assert signing.name_for("sales@example.com") is None


def test_reply_optout_line_is_off_unless_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOD_REPLY_OPTOUT_LINE", raising=False)
    assert Settings(database_url=URL, _env_file=None).reply_optout_line is False
    assert Settings(database_url=URL, _env_file=None).reply_signing.optout_line is False

    monkeypatch.setenv("NOD_REPLY_OPTOUT_LINE", "true")
    settings = Settings(database_url=URL, _env_file=None)
    assert settings.reply_optout_line is True
    assert settings.reply_signing.optout_line is True


def test_the_smtp_provider_needs_a_host_and_a_readable_credentials_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("PROVIDER", "USER", "SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY", "CREDENTIALS_FILE"):
        monkeypatch.delenv(f"NOD_MAIL_{name}", raising=False)
    logins = tmp_path / "logins.json"
    logins.write_text("{}", encoding="utf-8")

    settings = Settings(
        database_url=URL,
        mail_provider="smtp",
        mail_smtp_host="smtp.send.example.com",
        mail_credentials_file=logins,
        _env_file=None,
    )
    assert (settings.mail_smtp_port, settings.mail_smtp_security) == (587, "starttls")

    with pytest.raises(ValidationError, match="NOD_MAIL_SMTP_HOST"):
        Settings(
            database_url=URL, mail_provider="smtp", mail_credentials_file=logins, _env_file=None
        )
    for bad in (None, tmp_path / "missing.json", tmp_path):
        with pytest.raises(ValidationError, match="NOD_MAIL_CREDENTIALS_FILE"):
            Settings(
                database_url=URL,
                mail_provider="smtp",
                mail_smtp_host="smtp.send.example.com",
                mail_credentials_file=bad,
                _env_file=None,
            )
    with pytest.raises(ValidationError):
        Settings(
            database_url=URL,
            mail_provider="smtp",
            mail_smtp_host="smtp.send.example.com",
            mail_credentials_file=logins,
            mail_smtp_security="plain",  # type: ignore[arg-type]
            _env_file=None,
        )


def test_the_smtp_settings_are_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    logins = tmp_path / "logins.json"
    logins.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("NOD_MAIL_PROVIDER", "smtp")
    monkeypatch.setenv("NOD_MAIL_SMTP_HOST", "smtp.send.example.com")
    monkeypatch.setenv("NOD_MAIL_SMTP_PORT", "465")
    monkeypatch.setenv("NOD_MAIL_SMTP_SECURITY", "tls")
    monkeypatch.setenv("NOD_MAIL_CREDENTIALS_FILE", str(logins))

    settings = Settings(database_url=URL, _env_file=None)

    assert settings.mail_provider == "smtp"
    assert (settings.mail_smtp_host, settings.mail_smtp_port) == ("smtp.send.example.com", 465)
    assert settings.mail_smtp_security == "tls"
    assert settings.mail_credentials_file == logins


@pytest.mark.parametrize("value", ["http://", "http://[::1", "not a url", "ftp://h/v1"])
def test_a_bad_llm_base_url_is_a_config_error_naming_the_variable(value: str) -> None:
    with pytest.raises(ConfigError, match="NOD_LLM_BASE_URL"):
        Settings(database_url=URL, _env_file=None, llm_base_url=value)


def test_a_good_llm_base_url_loads() -> None:
    settings = Settings(database_url=URL, _env_file=None, llm_base_url="http://box:9999/v1")
    assert settings.llm_base_url == "http://box:9999/v1"

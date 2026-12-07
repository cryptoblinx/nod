"""Runtime configuration from NOD_* environment variables and etc/nod.env."""

import os
import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from nod.domain import operator
from nod.domain.legal.addresses import InvalidAddress, normalize_address
from nod.domain.legal.postal import MAX_POSTAL_ADDRESS_CHARS
from nod.domain.messages.assistant import (
    MAX_ASSISTANT_NAME_CHARS,
    AssistantNamesError,
    ReplySigning,
    parse_assistant_names,
)
from nod.domain.operator import DEFAULT_COUNTRY, DEFAULT_TIMEZONE, RecipientPolicy

REPO_ROOT = Path(__file__).resolve().parents[4]
ENV_PREFIX = "NOD_"
ENV_FILE = REPO_ROOT / "etc" / "nod.env"
MIGRATIONS_ENV_FILE = REPO_ROOT / "etc" / "migrations.env"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
CONTAINER_BIND_HOST = "0.0.0.0"  # noqa: S104 (accepted only with NOD_CONTAINER=1)
CONTAINER_FLAG = "NOD_CONTAINER"
HOSTNAME = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")
# A tenant is a GUID or a verified domain: it goes into the token URL path, so nothing else fits.
TENANT = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")


class ConfigError(ValueError):
    """The configuration cannot be loaded as it stands."""


def in_container() -> bool:
    """Whether this process runs in the container image, which sets NOD_CONTAINER=1.

    Read from the process environment alone, never from a settings file: inside a container
    the server must listen on every interface to be reachable at all, and nothing else may
    lift the loopback rule."""
    return os.environ.get(CONTAINER_FLAG, "").strip() == "1"


def _is_http_url(value: str) -> bool:
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        return False
    return url.scheme in ("http", "https") and bool(url.host)


def _is_readable_file(path: Path | None) -> bool:
    return path is not None and path.is_file() and os.access(path, os.R_OK)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        # A validation error echoes the raw input, which holds the database URL and the LLM key.
        hide_input_in_errors=True,
    )

    # repr=False: a failing test prints its fixture arguments, and Settings is one of them.
    database_url: str = Field(repr=False)
    migrations_database_url: str | None = Field(default=None, repr=False)
    bind_host: str = "127.0.0.1"
    bind_port: int = 8400
    cookie_secure: bool = True
    web_dist: Path = REPO_ROOT / "apps" / "web" / "dist"
    log_dir: Path = REPO_ROOT / "var" / "logs"
    session_idle_hours: int = 12
    login_attempts_per_minute: int = 5
    worker_beat_seconds: int = 30
    worker_stale_minutes: int = 5
    drafter: Literal["disabled", "dry_run", "llm"] = "disabled"
    # The language model behind the drafter, the reply classifier and the web team lookup.
    # `strong` writes and humanizes, `cheap` classifies and extracts; the cheap model defaults to
    # the strong one. A price is "input/output" in USD per million tokens, used when the provider
    # reports no cost. SecretStr + repr=False: the key must not reach a failing test's output, a
    # log line or repr(settings).
    llm_provider: Literal["none", "anthropic", "openai", "ollama"] = "none"
    llm_base_url: str | None = None
    llm_api_key: SecretStr | None = Field(default=None, repr=False)
    llm_model: str | None = None
    llm_cheap_model: str | None = None
    llm_price_strong: Annotated[tuple[Decimal, Decimal] | None, NoDecode] = None
    llm_price_cheap: Annotated[tuple[Decimal, Decimal] | None, NoDecode] = None
    contact_provider: Literal["disabled", "dry_run", "manual", "web_team"] = "manual"
    # Provider lookups per day of NOD_TIMEZONE (contacts a provider filled, not manual additions).
    contact_search_daily_cap: int = 30
    # Who says an address can receive mail. Disabled: no automatic candidate is ever
    # ready. The key is for the real provider (`bouncer`); it must never reach a log or a repr.
    email_verifier: Literal["disabled", "dry_run", "bouncer"] = "disabled"
    email_verifier_key: SecretStr | None = Field(default=None, repr=False)
    # What one check costs, written to agent_calls with each check.
    email_verifier_cost_usd: Decimal = Field(default=Decimal(0), ge=0)
    # Where the unsubscribe link in every email's footer points; the public address of this app.
    unsubscribe_base_url: str = "http://127.0.0.1:8400"
    # The bare hostname the public unsubscribe page is served under. When set, that host
    # answers /u/<token> and nothing else, and /u/ answers only on it, the panel host or loopback.
    public_host: str | None = None
    # The sender's real street and ZIP, written into every footer that does not carry its own.
    # Missing or holding a <marker> or [marker], it keeps G3 closed and every mailbox out of
    # `live`. The value is configuration: it never goes into a log or an error.
    postal_address: str | None = None
    # The address the panel is reached at, used to tell panel hosts from the public host. Not a
    # secret and not a bind address: bind_host stays loopback.
    public_panel_url: str = "http://127.0.0.1:8400"
    # Where the dry-run sender writes one .eml per message.
    dryrun_outbox: Path = REPO_ROOT / "var" / "dryrun-outbox"
    # Where the dry-run mail reader finds replies: one .eml file per mail.
    # `provider` reads the real mailbox through `mail_provider` (see the mail_* settings below).
    mail_reader: Literal["disabled", "dry_run", "provider"] = "disabled"
    dryrun_inbox: Path = REPO_ROOT / "var" / "dryrun-inbox"
    # Where the dry-run reader finds what the owner sent from his own client: one .eml per mail.
    dryrun_sent: Path = REPO_ROOT / "var" / "dryrun-sent"
    # What classifies a reply: fixed keyword rules, or the language model's cheap tier.
    reply_classifier: Literal["dry_run", "llm"] = "dry_run"
    # The real mailbox. `microsoft` is Graph with the client-credentials flow (no SDK); `google` is
    # a service account with domain-wide delegation: only the path of its key file is configured,
    # and `mail_user` is the mailbox it acts as. The secret is a SecretStr with repr=False: it must
    # not reach a failing test's output, a log line, a validation error or repr(settings).
    mail_provider: Literal["none", "microsoft", "google", "smtp"] = "none"
    mail_tenant: str | None = None
    mail_client_id: str | None = None
    mail_client_secret: SecretStr | None = Field(default=None, repr=False)
    # The default mailbox the app acts on: its address or its object id. The engine sends from and
    # reads the mailbox of each row in `mailboxes`; this one is used when no mailbox is named.
    mail_user: str | None = None
    mail_service_account_json: Path | None = None
    # `smtp` is a plain SMTP server. The logins are in a JSON file keyed by mailbox address, never
    # in the database (see adapters/mail_credentials.py).
    mail_smtp_host: str | None = None
    mail_smtp_port: int = Field(default=587, ge=1, le=65535)
    mail_smtp_security: Literal["starttls", "tls"] = "starttls"
    mail_credentials_file: Path | None = None
    # Reading replies and the sent folder over IMAP (always TLS), with the same logins as `smtp`.
    # Without a sent folder name the one flagged \Sent is used, else "Sent". `mail_save_sent` makes
    # the sender append each accepted message to it, for servers that keep no copy of their own.
    mail_imap_host: str | None = None
    mail_imap_port: int = Field(default=993, ge=1, le=65535)
    mail_imap_sent_folder: str | None = None
    mail_save_sent: bool = False

    # The operator's own values. `timezone` is the IANA zone whose calendar day the caps and the
    # review use, and the zone a new campaign or mailbox starts with. `recipient_policy` says who
    # may be written to: anyone, anyone outside the EU (its 27 countries and their domains), or
    # the United States only. `default_country` is the country of an imported row that names none.
    timezone: str = DEFAULT_TIMEZONE
    recipient_policy: RecipientPolicy = "any"
    default_country: str = DEFAULT_COUNTRY
    # The person the reply agent works for, named in the line it presents itself with. Without it
    # the agent does not answer and no answer can leave, as with no assistant name.
    owner_name: str | None = None
    # The operator's own cold-email guide, in place of etc/cold-guide-en.md.
    cold_guide: Path | None = None

    # The name the agent signs its answers to replies with: a bare name for
    # every mailbox, `address=Name` pairs per mailbox, or both, separated by commas. Without a name
    # for a mailbox the agent does not answer from it and no answer of that mailbox can leave.
    assistant_name: str | None = None
    # The line "Reply 'stop' and we will not write again." under the signature of an answer, inside
    # its content hash. Off unless set.
    reply_optout_line: bool = False

    # The owner's own mailboxes: while the gate is open, a live mailbox may send to these and
    # to nobody else, so G4 and G6 can be tested with real mail. A comma list, kept in normal form;
    # once the gate is complete it means nothing. NoDecode: the variable is a plain list, not JSON.
    test_recipients: Annotated[tuple[str, ...], NoDecode] = Field(default=(), repr=False)

    @field_validator("test_recipients", mode="before")
    @classmethod
    def _test_recipients_are_addresses(cls, value: object) -> tuple[str, ...]:
        items = value.split(",") if isinstance(value, str) else list(value or ())
        try:
            listed = (normalize_address(str(item)) for item in items if str(item).strip())
            return tuple(dict.fromkeys(listed))
        except InvalidAddress:
            # The message names no address: a validation error must not echo the list.
            raise ValueError(
                "NOD_TEST_RECIPIENTS must be a comma list of email addresses"
            ) from None

    @field_validator("postal_address")
    @classmethod
    def _postal_address_is_one_line(cls, value: str | None) -> str | None:
        """Stripped, one printable line that fits the footer's column; blank means not set."""
        text = (value or "").strip()
        if not text:
            return None
        if len(text) > MAX_POSTAL_ADDRESS_CHARS or not text.isprintable():
            # Fixed text: a validation error is printed in logs and must not echo the value.
            raise ValueError(
                "postal_address must be one printable line of at most "
                f"{MAX_POSTAL_ADDRESS_CHARS} characters"
            )
        return text

    @field_validator("timezone")
    @classmethod
    def _timezone_is_an_iana_zone(cls, value: str) -> str:
        name = (value or "").strip() or DEFAULT_TIMEZONE
        try:
            ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(
                "timezone must be an IANA time zone name such as UTC or Europe/Berlin"
            ) from None
        return name

    @field_validator("default_country")
    @classmethod
    def _default_country_is_two_letters(cls, value: str) -> str:
        code = (value or "").strip().upper() or DEFAULT_COUNTRY
        if len(code) != 2 or not code.isascii() or not code.isalpha():
            raise ValueError("default_country must be a two-letter country code such as US")
        return code

    @field_validator("owner_name")
    @classmethod
    def _owner_name_is_one_short_line(cls, value: str | None) -> str | None:
        text = (value or "").strip()
        if not text:
            return None
        if len(text) > MAX_ASSISTANT_NAME_CHARS or not text.isprintable():
            # Fixed text: a validation error is printed in logs and must not echo the value.
            raise ValueError(
                f"owner_name must be one printable line of 1 to {MAX_ASSISTANT_NAME_CHARS} "
                "characters"
            )
        return text

    @field_validator("cold_guide")
    @classmethod
    def _cold_guide_is_a_readable_file(cls, value: Path | None) -> Path | None:
        if value is not None and not _is_readable_file(value):
            raise ValueError("NOD_COLD_GUIDE must be an existing, readable file")
        return value

    @field_validator("assistant_name")
    @classmethod
    def _assistant_name_is_one_short_line(cls, value: str | None) -> str | None:
        text = (value or "").strip()
        if not text:
            return None
        try:
            parse_assistant_names(text)
        except AssistantNamesError:
            # Fixed text: a validation error is printed in logs and must not echo the value.
            raise ValueError(
                "assistant_name must be a name, address=name pairs, or both, separated by commas "
                "(each name one printable line of 1 to 60 characters)"
            ) from None
        return text

    @property
    def reply_signing(self) -> ReplySigning:
        """What the answers to replies are signed with, resolved by mailbox."""
        return ReplySigning(
            parse_assistant_names(self.assistant_name), self.reply_optout_line, self.owner_name
        )

    @model_validator(mode="after")
    def _loopback_only(self) -> Self:
        if self.bind_host in LOOPBACK_HOSTS:
            return self
        if in_container() and self.bind_host == CONTAINER_BIND_HOST:
            return self
        raise ValueError(
            "bind_host must be a loopback address; reach the panel over a private network "
            "or an authenticated proxy"
        )

    @field_validator("public_host")
    @classmethod
    def _bare_hostname(cls, value: str | None) -> str | None:
        host = (value or "").strip().lower()
        if not host:
            return None
        if not HOSTNAME.fullmatch(host):
            raise ValueError("public_host must be a bare hostname: no scheme, port or path")
        return host

    @field_validator("mail_tenant")
    @classmethod
    def _tenant_is_a_path_segment(cls, value: str | None) -> str | None:
        if value is not None and not TENANT.fullmatch(value.strip()):
            raise ValueError("mail_tenant must be a tenant id or a domain name")
        return None if value is None else value.strip()

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.llm_base_url is not None and not _is_http_url(self.llm_base_url):
            raise ConfigError("NOD_LLM_BASE_URL must be an http:// or https:// URL")

    @model_validator(mode="after")
    def _microsoft_needs_its_credentials(self) -> Self:
        if self.mail_provider == "microsoft" and not (
            self.mail_tenant and self.mail_client_id and self.mail_client_secret and self.mail_user
        ):
            raise ValueError(
                "mail provider 'microsoft' needs NOD_MAIL_TENANT, NOD_MAIL_CLIENT_ID,"
                " NOD_MAIL_CLIENT_SECRET and NOD_MAIL_USER"
            )
        if self.mail_provider == "google" and not (
            self.mail_user and self.mail_service_account_json
        ):
            raise ValueError(
                "mail provider 'google' needs NOD_MAIL_SERVICE_ACCOUNT_JSON and NOD_MAIL_USER"
            )
        if self.mail_provider == "google" and not _is_readable_file(self.mail_service_account_json):
            raise ValueError("NOD_MAIL_SERVICE_ACCOUNT_JSON must be an existing, readable file")
        if self.mail_provider == "smtp" and not (self.mail_smtp_host or "").strip():
            raise ValueError("mail provider 'smtp' needs NOD_MAIL_SMTP_HOST")
        if self.mail_provider == "smtp" and not _is_readable_file(self.mail_credentials_file):
            raise ValueError("NOD_MAIL_CREDENTIALS_FILE must be an existing, readable file")
        needs_imap = self.mail_save_sent or (
            self.mail_reader == "provider" and self.mail_provider == "smtp"
        )
        if needs_imap and not (self.mail_imap_host or "").strip():
            raise ValueError(
                "reading replies or saving sent mail over IMAP needs NOD_MAIL_IMAP_HOST"
            )
        if self.mail_reader == "provider" and self.mail_provider == "none":
            raise ValueError("mail_reader 'provider' needs NOD_MAIL_PROVIDER")
        return self

    @field_validator("email_verifier_key")
    @classmethod
    def _blank_verifier_key_is_no_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value().strip():
            return None
        return SecretStr(value.get_secret_value().strip())

    @model_validator(mode="after")
    def _real_verifier_needs_its_key(self) -> Self:
        if self.email_verifier == "bouncer" and self.email_verifier_key is None:
            raise ValueError("email verifier 'bouncer' needs NOD_EMAIL_VERIFIER_KEY")
        return self

    @field_validator("llm_api_key")
    @classmethod
    def _blank_llm_key_is_no_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value().strip():
            return None
        return SecretStr(value.get_secret_value().strip())

    @field_validator("llm_base_url", "llm_model", "llm_cheap_model")
    @classmethod
    def _blank_llm_text_is_not_set(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("llm_price_strong", "llm_price_cheap", mode="before")
    @classmethod
    def _price_is_input_slash_output(cls, value: object) -> object:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            parts = text.split("/")
            try:
                prices = tuple(Decimal(part.strip()) for part in parts)
            except InvalidOperation:
                prices = ()
            if len(prices) != 2 or not all(p.is_finite() and p >= 0 for p in prices):
                # Fixed text: a validation error is printed in logs.
                raise ValueError(
                    'a price is "input/output" in USD per million tokens, e.g. "3.00/15.00"'
                )
            return prices
        return value

    @model_validator(mode="after")
    def _llm_settings_fit_together(self) -> Self:
        if self.llm_cheap_model is None:
            self.llm_cheap_model = self.llm_model
        if self.llm_provider in ("anthropic", "openai") and self.llm_api_key is None:
            raise ValueError(f"NOD_LLM_PROVIDER={self.llm_provider} needs NOD_LLM_API_KEY")
        users = (
            ("drafter", self.drafter == "llm"),
            ("reply_classifier", self.reply_classifier == "llm"),
            ("contact_provider", self.contact_provider == "web_team"),
        )
        for name, uses_llm in users:
            if uses_llm and (self.llm_provider == "none" or not self.llm_model):
                raise ValueError(f"{name} needs NOD_LLM_PROVIDER and NOD_LLM_MODEL")
        return self

    @property
    def effective_migrations_url(self) -> str:
        return self.migrations_database_url or self.database_url


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    operator.configure(settings)
    return settings


def get_migration_settings(
    env_files: tuple[Path, ...] = (ENV_FILE, MIGRATIONS_ENV_FILE),
) -> Settings:
    """Settings for `migrate`, which alone may use the database owner credential.

    Only `migrate` loads the migrations env file. The API and the worker never do: their service
    accounts cannot read it, so they must not try.

    Precedence, highest first: real NOD_* environment variables, then the migrations env file,
    then the app env file. pydantic-settings lets a later file override an earlier one and skips
    a file that does not exist, so an install from before the split, which still keeps
    NOD_MIGRATIONS_DATABASE_URL in the app env file, migrates unchanged.
    """
    return Settings(_env_file=env_files)

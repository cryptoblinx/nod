from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from nod.adapters.calls import CallRecorder
from nod.adapters.verifier import (
    DisabledVerifier,
    DryRunVerifier,
    EmailVerifier,
    Verification,
    build_verifier,
)
from nod.config import Settings
from nod.db.engine import make_session_factory
from nod.db.models import AgentCall
from nod.db.models.contacts import VERIFICATIONS

URL = "postgresql+psycopg://u@localhost/x"


def settings(**overrides) -> Settings:
    return Settings(database_url=URL, _env_file=None, **overrides)


def test_the_verdicts_are_the_values_the_contact_column_stores() -> None:
    assert {v.value for v in Verification} == set(VERIFICATIONS) - {"unverified"}
    assert Verification.DELIVERABLE == "deliverable"
    assert Verification.UNDELIVERABLE == "undeliverable"
    assert Verification.CATCH_ALL == "accept_all"
    assert Verification.UNKNOWN == "unknown"


def test_the_disabled_verifier_knows_nothing() -> None:
    verifier = DisabledVerifier()
    assert verifier.name == "disabled"
    assert verifier.cost_usd == Decimal(0)
    assert verifier.verify("ana@dry-run.invalid") is Verification.UNKNOWN


@pytest.mark.parametrize(
    ("email", "verdict"),
    [
        ("owner.ab12cd34@dry-run.invalid", Verification.DELIVERABLE),
        ("ana@firm.example.com", Verification.UNDELIVERABLE),
        ("ana@dry-run.invalid.example.com", Verification.UNDELIVERABLE),
        ("ana@not-dry-run.invalid", Verification.UNDELIVERABLE),
    ],
)
def test_the_dry_run_verifier_accepts_only_the_reserved_domain(
    email: str, verdict: Verification
) -> None:
    assert DryRunVerifier().verify(email) is verdict


def test_the_dry_run_verifier_carries_the_cost_it_is_given() -> None:
    assert DryRunVerifier().name == "dry_run"
    assert DryRunVerifier().cost_usd == Decimal(0)
    assert DryRunVerifier(Decimal("0.004")).cost_usd == Decimal("0.004")


def test_build_verifier_picks_the_implementation_and_defaults_to_disabled() -> None:
    assert isinstance(build_verifier(settings()), DisabledVerifier)
    built = build_verifier(settings(email_verifier="dry_run", email_verifier_cost_usd="0.002"))
    assert isinstance(built, DryRunVerifier)
    assert built.cost_usd == Decimal("0.002")
    assert isinstance(built, EmailVerifier)


def test_the_verifier_settings_default_to_off_and_the_key_stays_secret(monkeypatch) -> None:
    monkeypatch.delenv("NOD_EMAIL_VERIFIER", raising=False)
    monkeypatch.delenv("NOD_EMAIL_VERIFIER_KEY", raising=False)
    plain = settings()
    assert plain.email_verifier == "disabled"
    assert plain.email_verifier_key is None
    assert plain.email_verifier_cost_usd == Decimal(0)
    monkeypatch.setenv("NOD_EMAIL_VERIFIER_KEY", "verifier-key-123")
    keyed = settings()
    assert keyed.email_verifier_key is not None
    assert keyed.email_verifier_key.get_secret_value() == "verifier-key-123"
    assert "verifier-key-123" not in repr(keyed)
    assert "verifier-key-123" not in str(keyed)


def test_an_unknown_verifier_name_is_refused() -> None:
    with pytest.raises(ValueError):
        settings(email_verifier="mystery")


def test_the_recorder_writes_a_verification_with_no_message_and_its_own_cost(
    db: Session, engine
) -> None:
    recorder = CallRecorder(make_session_factory(engine))

    recorder.record(
        command="verify",
        message_id=None,
        reply=None,
        ok=True,
        model="dry_run",
        cost_usd=Decimal("0.004"),
    )

    row = db.scalars(select(AgentCall)).one()
    assert (row.command, row.model, row.message_id, row.ok) == (
        "verify",
        "dry_run",
        None,
        True,
    )
    assert row.cost_usd == Decimal("0.004")
    assert (row.tokens_in, row.tokens_out) == (0, 0)

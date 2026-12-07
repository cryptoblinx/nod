"""Who says whether an address can receive mail: nobody, a dry run or Bouncer.

A verifier only gives a verdict. What a verdict lets a contact become (`ready`, `risky` or still
pending) is decided in domain.contacts, so every verifier goes through the same door. The default
is `disabled`, and a disabled verifier never lets an automatic candidate reach `ready`. The real
provider is `bouncer` (adapters/verifier_bouncer.py); another provider is one more module behind
the same port.
"""

from decimal import Decimal
from enum import StrEnum
from typing import Protocol, runtime_checkable

import httpx

from nod.config import Settings

DRY_RUN_DOMAIN = "@dry-run.invalid"


class Verification(StrEnum):
    """The verdict on one address; the values are what `contacts.verification` stores."""

    DELIVERABLE = "deliverable"
    UNDELIVERABLE = "undeliverable"
    CATCH_ALL = "accept_all"
    UNKNOWN = "unknown"


@runtime_checkable
class EmailVerifier(Protocol):
    """`cost_usd` is what one check costs; it is written to agent_calls with each check."""

    name: str
    cost_usd: Decimal

    def verify(self, email: str) -> Verification: ...


class DisabledVerifier:
    """Verifies nothing, so no automatic candidate is ever ready."""

    name = "disabled"
    cost_usd = Decimal(0)

    def verify(self, email: str) -> Verification:
        return Verification.UNKNOWN


class DryRunVerifier:
    """Only the reserved `.invalid` domain is deliverable: it never receives real mail."""

    name = "dry_run"

    def __init__(self, cost_usd: Decimal = Decimal(0)) -> None:
        self.cost_usd = cost_usd

    def verify(self, email: str) -> Verification:
        if email.endswith(DRY_RUN_DOMAIN):
            return Verification.DELIVERABLE
        return Verification.UNDELIVERABLE


def build_verifier(settings: Settings, http: httpx.Client | None = None) -> EmailVerifier:
    """`http` is only for tests: the real verifier uses the process's shared client."""
    if settings.email_verifier == "dry_run":
        return DryRunVerifier(settings.email_verifier_cost_usd)
    if settings.email_verifier == "bouncer":
        # Imported here: the adapter imports Verification from this module.
        from nod.adapters.http import shared_http_client
        from nod.adapters.verifier_bouncer import BouncerVerifier

        if settings.email_verifier_key is None:
            raise ValueError("email verifier 'bouncer' needs NOD_EMAIL_VERIFIER_KEY")
        return BouncerVerifier(
            http or shared_http_client(),
            settings.email_verifier_key.get_secret_value(),
            settings.email_verifier_cost_usd,
        )
    return DisabledVerifier()

"""Who may be written to, under the operator's recipient policy (`NOD_RECIPIENT_POLICY`).

- `any`: no country and no domain is refused.
- `block_eu`: a recipient in one of the 27 EU countries, or on one of their domains or `.eu`, is
  refused. A recipient with no known country passes.
- `us_only`: only a recipient known to be in the United States passes, and never on an EU domain.

The legal basis is checked under every policy.
"""

from dataclasses import dataclass

from nod.domain import operator
from nod.domain.operator import ANY, US_ONLY, RecipientPolicy

EU_COUNTRIES = frozenset(
    {
        "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE",
        "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE",
    }
)  # fmt: skip
# The 27 member states' ccTLDs (Greece is .gr, not .el) plus .eu itself.
EU_TLDS = frozenset(code.lower() for code in EU_COUNTRIES) | {"eu"}
# Germany and Austria are named on their own because their rules are the strictest.
EXPLICIT_BLOCK = frozenset({"DE", "AT"})
# Codes people write that are not the ISO one: the EU's own code for Greece is EL.
COUNTRY_ALIASES = {"EL": "GR"}
CAN_SPAM_BASIS = "can_spam_opt_out"


@dataclass(frozen=True)
class RegionVerdict:
    ok: bool
    reason: str | None


def country_reason(country: str | None, policy: RecipientPolicy | None = None) -> str | None:
    """Why nobody in this country may be written to (`eu_country`, `non_us_country`), or None.

    `policy` is the operator's unless one is given.
    """
    policy = policy or operator.recipient_policy()
    if policy == ANY:
        return None
    code = (country or "").strip().upper()
    code = COUNTRY_ALIASES.get(code, code)
    if code in EU_COUNTRIES:
        return "eu_country"
    if policy == US_ONLY and code != "US":
        return "non_us_country"
    return None


def _region_reason(country: str | None, email: str, policy: RecipientPolicy) -> str | None:
    if policy == ANY:
        return None
    by_country = country_reason(country, policy)
    if by_country is not None:
        return by_country
    # A trailing root dot (`firm.de.`) is the same domain and must not hide its TLD.
    domain = email.strip().lower().rpartition("@")[2].rstrip(".")
    if domain.rpartition(".")[2] in EU_TLDS:
        return "eu_domain"
    return None


def check_recipient(
    *, country: str | None, email: str, legal_basis: str, policy: RecipientPolicy | None = None
) -> RegionVerdict:
    """Return ok, or the first reason: eu_country, non_us_country, eu_domain, legal_basis.

    `policy` is the operator's unless one is given.
    """
    reason = _region_reason(country, email, policy or operator.recipient_policy())
    if reason is not None:
        return RegionVerdict(False, reason)
    if legal_basis != CAN_SPAM_BASIS:
        return RegionVerdict(False, "legal_basis")
    return RegionVerdict(True, None)

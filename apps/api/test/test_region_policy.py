"""The three recipient policies. `us_only` is pinned row by row in test_region.py."""

import pytest

from nod.domain import operator
from nod.domain.legal import region

BASIS = "can_spam_opt_out"
OK = region.RegionVerdict(True, None)

CASES = [
    # country, email, any, block_eu, us_only
    ("US", "ana@firm.example.com", None, None, None),
    ("US", "ana@firm.de", None, "eu_domain", "eu_domain"),
    ("GB", "ana@firm.co.uk", None, None, "non_us_country"),
    ("MX", "ana@firm.mx", None, None, "non_us_country"),
    ("MX", "ana@firm.es", None, "eu_domain", "non_us_country"),
    ("ES", "ana@firm.example.com", None, "eu_country", "eu_country"),
    ("de", "ana@firm.example.com", None, "eu_country", "eu_country"),
    ("EL", "ana@firm.example.com", None, "eu_country", "eu_country"),  # the EU's code for Greece
    (None, "ana@firm.example.com", None, None, "non_us_country"),
    (None, "ana@firm.eu.", None, "eu_domain", "non_us_country"),
    ("", "ana@firm.fr", None, "eu_domain", "non_us_country"),
]


@pytest.mark.parametrize(("country", "email", "any_", "block_eu", "us_only"), CASES)
def test_each_policy_refuses_what_it_says(country, email, any_, block_eu, us_only) -> None:
    for policy, reason in (("any", any_), ("block_eu", block_eu), ("us_only", us_only)):
        verdict = region.check_recipient(
            country=country, email=email, legal_basis=BASIS, policy=policy
        )
        assert verdict == region.RegionVerdict(reason is None, reason), policy


def test_without_a_policy_argument_the_operators_is_used() -> None:
    args = {"country": "ES", "email": "ana@firm.es", "legal_basis": BASIS}
    assert region.check_recipient(**args) == OK  # the default is `any`
    with operator.override(recipient_policy="block_eu"):
        assert region.check_recipient(**args).reason == "eu_country"
    with operator.override(recipient_policy="us_only"):
        assert region.check_recipient(**args).reason == "eu_country"
    assert region.check_recipient(**args) == OK


@pytest.mark.parametrize("policy", ["any", "block_eu", "us_only"])
def test_the_legal_basis_is_checked_under_every_policy(policy) -> None:
    verdict = region.check_recipient(
        country="US", email="ana@firm.example.com", legal_basis="consent", policy=policy
    )
    assert verdict == region.RegionVerdict(False, "legal_basis")

import pytest

from nod.domain.legal import region

pytestmark = pytest.mark.usefixtures("us_only_policy")


BASIS = "can_spam_opt_out"


@pytest.mark.parametrize(
    ("country", "email", "reason"),
    [
        ("DE", "ana@firm.example.com", "eu_country"),
        ("AT", "ana@firm.example.com", "eu_country"),
        ("FR", "ana@firm.example.com", "eu_country"),
        ("GB", "ana@firm.example.com", "non_us_country"),
        (None, "ana@firm.example.com", "non_us_country"),
        ("US", "ana@firm.de", "eu_domain"),
        ("US", "ana@firm.at", "eu_domain"),
        ("US", "ana@firm.eu", "eu_domain"),
        ("US", "ana@Firm.ES ", "eu_domain"),
        ("US", "ana@firm.gr", "eu_domain"),
        ("US", "ana@firm.de.", "eu_domain"),
        ("US", "ana@firm.eu..", "eu_domain"),
    ],
)
def test_only_us_recipients_outside_eu_domains_pass(country, email, reason) -> None:
    verdict = region.check_recipient(country=country, email=email, legal_basis=BASIS)
    assert verdict == region.RegionVerdict(False, reason)


def test_germany_and_austria_are_in_the_explicit_list() -> None:
    assert {"DE", "AT"} <= region.EXPLICIT_BLOCK <= region.EU_COUNTRIES


def test_the_lists_hold_the_27_member_states() -> None:
    assert len(region.EU_COUNTRIES) == 27
    assert region.EU_TLDS == {code.lower() for code in region.EU_COUNTRIES} | {"eu"}
    assert "el" not in region.EU_TLDS


def test_a_country_beats_the_domain_and_the_basis() -> None:
    verdict = region.check_recipient(country="DE", email="ana@firm.de", legal_basis="consent")
    assert verdict.reason == "eu_country"
    verdict = region.check_recipient(country="US", email="ana@firm.de", legal_basis="consent")
    assert verdict.reason == "eu_domain"


def test_a_basis_other_than_can_spam_is_refused() -> None:
    verdict = region.check_recipient(
        country="US", email="ana@firm.example.com", legal_basis="consent"
    )
    assert verdict == region.RegionVerdict(False, "legal_basis")


def test_a_us_recipient_on_a_com_domain_passes() -> None:
    verdict = region.check_recipient(country="US", email="ana@firm.example.com", legal_basis=BASIS)
    assert verdict == region.RegionVerdict(True, None)

"""The one address shape accepted at every door, and the domain of an address."""

from email.headerregistry import Address

import pytest

from nod.domain.legal.addresses import (
    MAX_ADDRESS_LENGTH,
    InvalidAddress,
    is_valid_address,
    normalize_address,
)
from nod.domain.legal.suppression import classify, email_domain

VALID = [
    "ana@firm.example.com",
    "ana.bob@firm.example.com",
    "ana+outreach@firm.example.com",
    "o'neil@firm.example.com",
    "a_b-c@sub.firm-name.example.com",
    "ana@xn--fiq228c.example.com",
]
INVALID = [
    "",
    "ana",
    "@firm.example.com",
    "ana@",
    "ana,bob@firm.example.com",
    "ana@firm.example.com,bob@firm.example.com",
    "ana@@firm.example.com",
    "ana@bob@firm.example.com",
    "ana bob@firm.example.com",
    "ana@firm .example.com",
    "ana\t@firm.example.com",
    "ana@firm.example.com\r\nbcc: x@other.example.com",
    "ana\n@firm.example.com",
    "<ana@firm.example.com>",
    "ana <ana@firm.example.com>",
    '"ana bob"@firm.example.com',
    "a(b@firm.example.com",
    ".ana@firm.example.com",
    "ana.@firm.example.com",
    "ana..bob@firm.example.com",
    "ana@firm.example.com.",
    "ana@.firm.example.com",
    "ana@firm..example.com",
    "ana@-firm.example.com",
    "ana@firm-.example.com",
    "ana@firm",
    "ana@firm.123",
    "ana@[127.0.0.1]",
    "ana@firm.example.com\x00",
    "a" * 65 + "@firm.example.com",
    "ana@" + "a" * 63 + "." + "b" * 63 + "." + "c" * 63 + "." + "d" * 63 + ".com",
]


@pytest.mark.parametrize("value", VALID)
def test_plain_addresses_are_valid_and_a_header_takes_them_as_they_are(value) -> None:
    assert is_valid_address(value)
    assert Address(addr_spec=value).addr_spec == value
    assert classify(value) == ("email", value)


@pytest.mark.parametrize("value", INVALID)
def test_anything_looser_is_refused(value) -> None:
    assert not is_valid_address(value)
    assert classify(value) is None or classify(value)[0] != "email"
    with pytest.raises(InvalidAddress):
        normalize_address(value)


def test_normalize_trims_and_lowers() -> None:
    assert normalize_address("  Ana@Firm.Example.COM ") == "ana@firm.example.com"


def test_the_length_limit_is_320() -> None:
    assert MAX_ADDRESS_LENGTH == 320
    long_local = "a" * 64
    labels = ".".join(["b" * 60] * 4)  # 243 characters, a valid hostname
    value = f"{long_local}@{labels}.com"
    assert len(value) <= MAX_ADDRESS_LENGTH
    assert is_valid_address(value)


def test_invalid_address_never_quotes_the_value() -> None:
    with pytest.raises(InvalidAddress) as caught:
        normalize_address("ana,bob@firm.example.com")
    assert "ana" not in str(caught.value)


@pytest.mark.parametrize(
    ("value", "domain"),
    [("ana@firm.de.", "firm.de"), ("ana@Firm.Example.com", "firm.example.com")],
)
def test_the_domain_has_no_trailing_root_dot(value, domain) -> None:
    assert email_domain(value) == domain

"""What counts as an email address here: one strict shape, checked at every door.

An address that passes `is_valid_address` can always be put in a `To:` or `From:` header. Anything
looser (a comma, a space, a quoted local part, a trailing dot, a line break) is refused where it
comes in, so it never reaches the send path, where a header that cannot be built would stop the
queue. Not a deliverability check: a valid shape can still bounce.
"""

import re
from email.errors import HeaderParseError
from email.headerregistry import Address

MAX_ADDRESS_LENGTH = 320
MAX_LOCAL_LENGTH = 64

# A plausible hostname: dot-separated labels of letters, digits and inner hyphens, ending in a
# label that starts with a letter (a TLD or `xn--` form). Lower case: callers normalize first.
DOMAIN_PATTERN = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])$"
)
# RFC 5322 dot-atom: no quotes, no comments, no spaces, no commas, no angle brackets, no
# leading, trailing or doubled dot.
_ATOM = r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+"
LOCAL_PATTERN = re.compile(rf"^{_ATOM}(?:\.{_ATOM})*$")

INVALID_ADDRESS = "Enter a valid email address."


class InvalidAddress(ValueError):
    def __init__(self) -> None:
        super().__init__(INVALID_ADDRESS)


def is_valid_domain(value: str) -> bool:
    return bool(DOMAIN_PATTERN.match(value))


def is_valid_address(value: str) -> bool:
    """True for a lower-case `local@domain` that a mail header can carry exactly as it is."""
    if not value or len(value) > MAX_ADDRESS_LENGTH or value.count("@") != 1:
        return False
    local, _, domain = value.partition("@")
    if len(local) > MAX_LOCAL_LENGTH or not LOCAL_PATTERN.match(local):
        return False
    if not is_valid_domain(domain):
        return False
    try:
        parsed = Address(addr_spec=value)
    except (ValueError, HeaderParseError):  # InvalidHeaderDefect is a ValueError
        return False
    return parsed.addr_spec == value


def normalize_address(value: str) -> str:
    """The address trimmed and in lower case; InvalidAddress when its shape is not accepted."""
    address = value.strip().lower()
    if not is_valid_address(address):
        raise InvalidAddress
    return address

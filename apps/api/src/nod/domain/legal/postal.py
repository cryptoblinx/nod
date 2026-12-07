"""The sender's postal address from configuration, and what makes it unusable.

The address in the footer is the legal one. A template line such as `<street>, Miami, FL <zip>` or
`[street]` is not an address: it keeps G3 closed, keeps every mailbox out of `live` and keeps a
footer from being created or rendered. A problem is a short code; the value never leaves here.
"""

import re

# A marker is anything between angle brackets or between square brackets.
# The footer's address field takes at most this many characters (FooterIn and NOD_POSTAL_ADDRESS).
MAX_POSTAL_ADDRESS_CHARS = 500
PLACEHOLDER = re.compile(r"<[^<>]*>|\[[^\[\]]*\]")
MISSING = "missing"
PLACEHOLDER_CODE = "placeholder"


def postal_problem(value: str | None) -> str | None:
    """`missing` for None or blank, `placeholder` for a marker inside it, else None."""
    if value is None or not value.strip():
        return MISSING
    if PLACEHOLDER.search(value):
        return PLACEHOLDER_CODE
    return None


def is_placeholder(value: str | None) -> bool:
    """True when the address cannot go into a footer: none, blank or holding a marker."""
    return postal_problem(value) is not None


# A footer address typed in the panel must look like an address: the owner once saved the name of
# the setting (`NOD_POSTAL_ADDRESS`) and once a bare ZIP (`46009`) without a warning.
SETTING_NAME = re.compile(r"^[A-Za-z]+(_[A-Za-z0-9]+)+$")
MIN_ADDRESS_CHARS = 10
SETTING_NAME_CODE = "setting_name"
INCOMPLETE_CODE = "incomplete"


def footer_address_problem(value: str | None) -> str | None:
    """`postal_problem`, plus a setting name or something too short to hold a street and a ZIP.

    Only for a footer's address; the configured NOD_POSTAL_ADDRESS keeps the looser rule, so a
    stricter check here never stops a running service.
    """
    problem = postal_problem(value)
    if problem is not None:
        return problem
    text = (value or "").strip()
    if SETTING_NAME.match(text):
        return SETTING_NAME_CODE
    has_letter = any(char.isalpha() for char in text)
    has_digit = any(char.isdigit() for char in text)
    if len(text) < MIN_ADDRESS_CHARS or not has_letter or not has_digit:
        return INCOMPLETE_CODE
    return None

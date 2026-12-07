"""The IANA time zone of each US state, for sending inside the recipient's business hours.

One zone per state, the one most of its people live in. Arizona does not observe daylight saving
time, Indiana has its own zone history, and Alaska and Hawaii are alone in theirs.
"""

from zoneinfo import ZoneInfo

EASTERN = "America/New_York"
CENTRAL = "America/Chicago"
MOUNTAIN = "America/Denver"
PACIFIC = "America/Los_Angeles"

_BY_ZONE = {
    EASTERN: "CT DC DE FL GA KY MA MD ME MI NC NH NJ NY OH PA RI SC VA VT WV",
    CENTRAL: "AL AR IA IL KS LA MN MO MS ND NE OK SD TN TX WI",
    MOUNTAIN: "CO ID MT NM UT WY",
    PACIFIC: "CA NV OR WA",
    "America/Phoenix": "AZ",
    "America/Indiana/Indianapolis": "IN",
    "America/Anchorage": "AK",
    "Pacific/Honolulu": "HI",
}

STATE_TIMEZONES: dict[str, str] = {
    state: zone for zone, states in _BY_ZONE.items() for state in states.split()
}

# How a card names each zone next to a local time ("Sent 10:32 CT"): the
# common US name, the same in summer and winter. Arizona keeps Mountain time without the summer
# shift, Indiana keeps Eastern.
ZONE_LABELS: dict[str, str] = {
    EASTERN: "ET",
    CENTRAL: "CT",
    MOUNTAIN: "MT",
    PACIFIC: "PT",
    "America/Phoenix": "MT",
    "America/Indiana/Indianapolis": "ET",
    "America/Anchorage": "AKT",
    "Pacific/Honolulu": "HT",
}


def recipient_timezone(country: str | None, us_state: str | None, default: str) -> ZoneInfo:
    """The zone of a US state code (any case), or `default` when missing, unknown or not in the
    United States: another country's region code (`CA`, `IN`) is never read as a state."""
    if (country or "").strip().upper() != "US":
        return ZoneInfo(default)
    zone = STATE_TIMEZONES.get((us_state or "").strip().upper())
    return ZoneInfo(zone or default)

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fixtures.pipeline import (
    make_campaign,
    make_contact,
    make_footer,
    make_lead,
    make_mailbox,
    make_message,
)

from nod import clock
from nod.db.models import Mailbox
from nod.domain.scheduling import (
    MAILBOX_MAX_DAILY,
    RAMP_CAP,
    RAMP_DAYS,
    Window,
    counter_value,
    day_cap,
    increment_counter,
    mailbox_local_date,
    next_slot,
    refund_counter,
    schedule,
)
from nod.domain.us_timezones import (
    CENTRAL,
    STATE_TIMEZONES,
    recipient_timezone,
)

CHICAGO = ZoneInfo("America/Chicago")
LOS_ANGELES = ZoneInfo("America/Los_Angeles")
WEEKDAYS = Window(time(8, 0), time(17, 0), frozenset({1, 2, 3, 4, 5}))
NO_SPACING = timedelta(0)


def slot(now: datetime, **overrides) -> datetime:
    args = {
        "now": now,
        "recipient_tz": CHICAGO,
        "window": WEEKDAYS,
        "mailbox_tz": CHICAGO,
        "taken": [],
        "spacing": NO_SPACING,
        "cap_for": lambda _day: 100,
    }
    return next_slot(**{**args, **overrides})


def test_state_timezones_cover_50_states_and_dc() -> None:
    assert len(STATE_TIMEZONES) == 51
    assert "DC" in STATE_TIMEZONES
    assert STATE_TIMEZONES["TX"] == "America/Chicago"
    assert STATE_TIMEZONES["AZ"] == "America/Phoenix"
    assert STATE_TIMEZONES["NY"] == "America/New_York"
    assert STATE_TIMEZONES["CA"] == "America/Los_Angeles"
    assert STATE_TIMEZONES["HI"] == "Pacific/Honolulu"
    assert STATE_TIMEZONES["AK"] == "America/Anchorage"
    assert STATE_TIMEZONES["IN"] == "America/Indiana/Indianapolis"
    assert STATE_TIMEZONES["CO"] == "America/Denver"
    for zone in set(STATE_TIMEZONES.values()):
        ZoneInfo(zone)


def test_a_known_state_gives_its_zone_in_any_case() -> None:
    assert recipient_timezone("us", " ca ", CENTRAL) == LOS_ANGELES
    assert recipient_timezone("US", "NY", CENTRAL) == ZoneInfo("America/New_York")


@pytest.mark.parametrize("country", ["CA", "IN", "DE", None, ""])
def test_a_region_code_outside_the_united_states_is_never_read_as_a_state(country) -> None:
    # Canada's own code and India's are US state codes too (California, Indiana).
    for region in ("CA", "IN", "NY"):
        assert recipient_timezone(country, region, "Europe/Berlin") == ZoneInfo("Europe/Berlin")


@pytest.mark.parametrize("us_state", [None, "", "ZZ"])
def test_an_unknown_state_falls_back_to_the_campaign_default(us_state) -> None:
    assert recipient_timezone("US", us_state, "America/Denver") == ZoneInfo("America/Denver")


@pytest.mark.parametrize(
    "day", [date(2026, 11, 1), date(2027, 3, 14), date(2026, 10, 25), date(2027, 3, 28)]
)
def test_the_counter_day_turns_at_local_midnight(db, frozen_clock, day) -> None:
    mailbox = make_mailbox(db, timezone="America/Chicago")
    frozen_clock.set(datetime.combine(day - timedelta(days=1), time(23, 59), tzinfo=CHICAGO))
    evening = mailbox_local_date(mailbox.timezone, clock.now())
    assert increment_counter(db, mailbox.id, evening) == 1
    assert increment_counter(db, mailbox.id, evening) == 2

    frozen_clock.set(datetime.combine(day, time(0, 1), tzinfo=CHICAGO))
    morning = mailbox_local_date(mailbox.timezone, clock.now())

    assert evening == day - timedelta(days=1)
    assert morning == day
    assert increment_counter(db, mailbox.id, morning) == 1
    assert counter_value(db, mailbox.id, evening) == 2


def test_the_counter_never_goes_below_zero_and_reads_zero_without_a_row(db) -> None:
    mailbox = make_mailbox(db)
    day = date(2026, 10, 9)
    assert counter_value(db, mailbox.id, day) == 0

    refund_counter(db, mailbox.id, day)
    assert counter_value(db, mailbox.id, day) == 0

    increment_counter(db, mailbox.id, day)
    increment_counter(db, mailbox.id, day)
    refund_counter(db, mailbox.id, day)
    assert counter_value(db, mailbox.id, day) == 1
    refund_counter(db, mailbox.id, day)
    refund_counter(db, mailbox.id, day)
    assert counter_value(db, mailbox.id, day) == 0


def test_the_ramp_caps_20_for_four_weeks_then_the_mailbox_limit() -> None:
    started = date(2026, 10, 1)
    mailbox = Mailbox(daily_limit=30, ramp_start=started)
    last_ramp_day = started + timedelta(days=RAMP_DAYS - 1)

    assert RAMP_CAP == 20
    assert day_cap(mailbox, started) == 20
    assert day_cap(mailbox, last_ramp_day) == 20
    assert day_cap(mailbox, last_ramp_day + timedelta(days=1)) == 30
    # Above the ceiling only a row changed behind the app could be (the CHECK refuses it).
    over = Mailbox(daily_limit=45, ramp_start=started)
    assert day_cap(over, last_ramp_day + timedelta(days=1)) == MAILBOX_MAX_DAILY == 30
    assert day_cap(Mailbox(daily_limit=45, ramp_start=None), date(2030, 1, 1)) == 20

    small = Mailbox(daily_limit=10, ramp_start=started)
    assert day_cap(small, started) == 10
    assert day_cap(small, last_ramp_day) == 10
    assert day_cap(small, last_ramp_day + timedelta(days=1)) == 10
    assert day_cap(Mailbox(daily_limit=10, ramp_start=None), date(2030, 1, 1)) == 10


def test_approval_on_a_saturday_waits_for_monday_8_in_the_recipient_zone() -> None:
    saturday = datetime(2026, 11, 7, 15, 0, tzinfo=UTC)

    result = slot(saturday)

    assert result == datetime(2026, 11, 9, 8, 0, tzinfo=CHICAGO)
    assert result.tzinfo == UTC


def test_an_approval_inside_the_window_goes_out_now_and_one_after_closing_waits() -> None:
    during = datetime(2026, 11, 3, 18, 30, tzinfo=UTC)  # Tuesday 12:30 in Chicago
    after = datetime(2026, 11, 3, 23, 30, tzinfo=UTC)  # Tuesday 17:30 in Chicago
    early = datetime(2026, 11, 3, 11, 0, tzinfo=UTC)  # Tuesday 05:00 in Chicago

    assert slot(during) == during
    assert slot(after) == datetime(2026, 11, 4, 8, 0, tzinfo=CHICAGO)
    assert slot(early) == datetime(2026, 11, 3, 8, 0, tzinfo=CHICAGO)


def test_slots_keep_the_spacing_and_the_day_cap() -> None:
    taken: list[datetime] = []
    spacing = timedelta(minutes=10)
    friday = datetime(2026, 11, 6, 13, 0, tzinfo=UTC)  # 07:00 in Chicago

    for _ in range(3):
        taken.append(slot(friday, taken=taken, spacing=spacing, cap_for=lambda _day: 2))

    assert taken[0] == datetime(2026, 11, 6, 8, 0, tzinfo=CHICAGO)
    assert taken[1] == datetime(2026, 11, 6, 8, 10, tzinfo=CHICAGO)
    assert taken[2] == datetime(2026, 11, 9, 8, 0, tzinfo=CHICAGO)  # cap 2: next business day


def test_a_full_window_pushes_to_the_next_day_and_a_full_fortnight_raises() -> None:
    now = datetime(2026, 11, 3, 14, 0, tzinfo=UTC)  # Tuesday 08:00 in Chicago
    spacing = timedelta(hours=10)
    first = slot(now, spacing=spacing)
    second = slot(now, taken=[first], spacing=spacing)

    assert first == datetime(2026, 11, 3, 8, 0, tzinfo=CHICAGO)
    assert second == datetime(2026, 11, 4, 8, 0, tzinfo=CHICAGO)
    with pytest.raises(ValueError):
        slot(now, cap_for=lambda _day: 0)


def test_the_cap_counts_the_mailbox_local_day_not_the_recipient_day() -> None:
    # Mailbox in Madrid, recipient in Los Angeles. Two sends at 08:00 and 08:10 Pacific are on the
    # Madrid day of the 3rd (17:00); 16:10 Pacific is 01:10 on the 4th in Madrid, a fresh day, so
    # a cap of 2 still leaves room there although the Pacific day already holds two.
    madrid = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 11, 3, 16, 0, tzinfo=UTC)  # Tuesday 08:00 in Los Angeles
    taken = [
        datetime(2026, 11, 3, 8, 0, tzinfo=LOS_ANGELES),
        datetime(2026, 11, 3, 8, 10, tzinfo=LOS_ANGELES),
    ]

    result = slot(
        now,
        recipient_tz=LOS_ANGELES,
        mailbox_tz=madrid,
        taken=taken,
        spacing=timedelta(hours=8),
        cap_for=lambda _day: 2,
    )

    assert result == datetime(2026, 11, 3, 16, 10, tzinfo=LOS_ANGELES)
    assert result.astimezone(madrid).date() == date(2026, 11, 4)


def test_slots_follow_the_recipient_zone() -> None:
    friday = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)  # 04:00 in Los Angeles

    result = slot(friday, recipient_tz=recipient_timezone("US", "CA", CENTRAL))

    assert result == datetime(2026, 11, 6, 8, 0, tzinfo=LOS_ANGELES)
    assert result == datetime(2026, 11, 6, 16, 0, tzinfo=UTC)


def schedule_world(db, *, spacing: int = 0, us_state: str = "TX", contacts: int = 1, **mailbox):
    box = make_mailbox(db, spacing_minutes=spacing, **mailbox)
    campaign = make_campaign(db, mailbox=box)
    footer = make_footer(db)
    messages = []
    for index in range(contacts):
        lead = make_lead(db, campaign=campaign, region=us_state).id
        contact = make_contact(
            db,
            campaign=campaign,
            lead_id=lead,
            email=f"ana{index}@brandco.example.com",
            us_state=us_state,
        )
        messages.append(make_message(db, contact=contact, footer=footer, approved_by="owner"))
    return box, messages


def test_schedule_marks_the_message_scheduled(db, frozen_clock) -> None:
    _, (message,) = schedule_world(db)
    now = clock.now()  # Friday 2026-10-09 07:00 in Chicago

    instant = schedule(db, message, now)

    assert instant == datetime(2026, 10, 9, 8, 0, tzinfo=CHICAGO)
    assert message.status == "scheduled"
    assert message.scheduled_for == instant
    assert message.approved_by == "owner"


def test_schedule_spaces_the_mailbox_and_uses_the_recipient_zone(db, frozen_clock) -> None:
    _, (first, second) = schedule_world(db, spacing=7, us_state="CA", contacts=2)
    now = clock.now()  # 05:00 in Los Angeles

    one = schedule(db, first, now)
    two = schedule(db, second, now)

    assert one == datetime(2026, 10, 9, 8, 0, tzinfo=LOS_ANGELES)
    assert two == one + timedelta(minutes=7)


def test_schedule_counts_mail_already_sent_today_against_the_cap(db, frozen_clock) -> None:
    box, (message, sent) = schedule_world(db, contacts=2, daily_limit=30)
    now = datetime(2026, 10, 9, 15, 0, tzinfo=UTC)  # 10:00 in Chicago
    box.ramp_start = date(2026, 1, 1)
    box.daily_limit = 1
    sent.status = "sent"
    sent.sent_at = datetime(2026, 10, 9, 14, 0, tzinfo=UTC)
    db.flush()

    instant = schedule(db, message, now)

    assert instant == datetime(2026, 10, 12, 8, 0, tzinfo=CHICAGO)

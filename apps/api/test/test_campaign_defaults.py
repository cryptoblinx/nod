"""The hours a new campaign sends in when nobody says otherwise: 07:00 to 19:00 there."""

from datetime import time

from nod.api.routes.campaigns import CampaignIn
from nod.domain.campaigns import CampaignInput


def test_a_new_campaign_sends_from_seven_to_seven_on_weekdays() -> None:
    campaign = CampaignInput(name="free-email", segment=None, mailbox_id=1)

    assert (campaign.window_start, campaign.window_end) == (time(7, 0), time(19, 0))
    assert campaign.weekdays == (1, 2, 3, 4, 5)


def test_the_api_fills_the_same_hours_when_the_body_leaves_them_out() -> None:
    body = CampaignIn(name="free-email", mailbox_id=1)

    assert (body.window_start, body.window_end) == (time(7, 0), time(19, 0))
    assert body.weekdays == [1, 2, 3, 4, 5]

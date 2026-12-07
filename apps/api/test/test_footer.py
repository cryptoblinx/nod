from datetime import UTC, datetime, timedelta

import pytest
from fixtures.pipeline import (
    BASE_URL,
    CLEAN_BODY,
    FOOTER_ADDRESS,
    FOOTER_COMPANY,
    make_campaign,
    make_contact,
    make_footer,
    make_mailbox,
    make_message,
)

from nod.db.models import Footer
from nod.domain.legal import footer as footers
from nod.domain.messages.hashing import content_hash

NOW = datetime(2026, 10, 21, 15, 0, tzinfo=UTC)
LINK = "https://outreach.example.com/u/t"


def loose_footer(body: str, address: str = FOOTER_ADDRESS) -> Footer:
    return Footer(version=9, company=FOOTER_COMPANY, postal_address=address, body=body)


def test_render_refuses_a_missing_address_placeholder_or_link() -> None:
    with pytest.raises(footers.FooterError):
        footers.render_footer(
            loose_footer("From {company}. {unsubscribe_url}"), unsubscribe_url=LINK
        )
    with pytest.raises(footers.FooterError):
        footers.render_footer(
            loose_footer("{company}, {postal_address}. No link here."), unsubscribe_url=LINK
        )
    with pytest.raises(footers.FooterError):
        footers.render_footer(
            loose_footer("{postal_address} {unsubscribe_url}"), unsubscribe_url=LINK
        )
    with pytest.raises(footers.FooterError):
        footers.render_footer(
            loose_footer("{company} {postal_address} {unsubscribe_url}", address="  "),
            unsubscribe_url=LINK,
        )
    with pytest.raises(footers.FooterError):
        footers.unsubscribe_url("", "token")


def test_the_rendered_footer_holds_company_address_and_link(db) -> None:
    footer = make_footer(db)
    text = footers.footer_for_contact(footer, token="tok123", base_url=BASE_URL + "/")
    assert FOOTER_COMPANY in text
    assert FOOTER_ADDRESS in text
    assert f"{BASE_URL}/u/tok123" in text
    assert "{" not in text


def test_the_current_footer_is_the_highest_version_already_in_force(db) -> None:
    assert footers.current_footer(db, NOW) is None
    first = make_footer(db, version=1)
    second = make_footer(db, version=2)
    third = make_footer(db, version=3)
    first.effective_from = NOW - timedelta(days=30)
    second.effective_from = NOW - timedelta(days=1)
    third.effective_from = NOW + timedelta(days=1)
    db.flush()
    assert footers.current_footer(db, NOW).version == 2
    assert footers.current_footer(db, NOW + timedelta(days=2)).version == 3
    assert footers.current_footer(db, NOW - timedelta(days=60)) is None


def test_make_message_hashes_over_the_rendered_footer(db) -> None:
    footer = make_footer(db)
    mailbox = make_mailbox(db)
    campaign = make_campaign(db, mailbox=mailbox)
    contact = make_contact(db, campaign=campaign)
    message = make_message(db, contact=contact, footer=footer)
    rendered = footers.footer_for_contact(
        footer, token=contact.unsubscribe_token, base_url=BASE_URL
    )
    assert message.content_hash == content_hash(
        message.subject, CLEAN_BODY, rendered, mailbox.display_name
    )
    assert message.status == "in_review"
    assert message.approved_hash is None


def test_make_message_with_an_approver_satisfies_the_approval_check(db) -> None:
    footer = make_footer(db)
    campaign = make_campaign(db, mailbox=make_mailbox(db))
    contact = make_contact(db, campaign=campaign)
    message = make_message(db, contact=contact, footer=footer, approved_by="owner")
    assert message.status == "approved"
    assert message.approved_hash == message.content_hash
    assert message.message_id_smtp.endswith("@brandco.example.com>")


@pytest.mark.parametrize(
    "address", ["<street>, Miami, FL <zip>", "[street]", "100 Main Street, Miami, FL [zip]", ""]
)
def test_a_footer_with_a_placeholder_address_never_renders(address) -> None:
    footer = loose_footer("{company} {postal_address} {unsubscribe_url}", address=address)

    with pytest.raises(footers.FooterError) as caught:
        footers.render_footer(footer, unsubscribe_url=LINK)

    assert address not in str(caught.value) or address == ""

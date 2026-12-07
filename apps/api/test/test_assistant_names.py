"""NOD_ASSISTANT_NAME: a bare name for every mailbox, `address=Name` pairs per mailbox."""

import pytest

from nod.domain.messages.assistant import (
    OPTOUT_LINE,
    AssistantNamesError,
    ReplySigning,
    parse_assistant_names,
)

SECRET = "never-echo-me"


def test_a_bare_name_covers_every_mailbox_and_pairs_override_it() -> None:
    names = parse_assistant_names("Ada Test, Sales@Example.com=Sam Reply")

    assert names.configured
    assert names.for_mailbox("sales@example.com") == "Sam Reply"
    assert names.for_mailbox("other@example.com") == "Ada Test"


def test_the_address_asked_for_is_normalized_too() -> None:
    names = parse_assistant_names("sales@example.com=Sam Reply")

    assert names.for_mailbox("  SALES@example.com ") == "Sam Reply"


def test_pairs_only_leave_an_unlisted_mailbox_without_a_name() -> None:
    names = parse_assistant_names("sales@example.com=Sam Reply,ops@example.com=Ada Test")

    assert names.configured
    assert names.default is None
    assert names.for_mailbox("sales@example.com") == "Sam Reply"
    assert names.for_mailbox("ops@example.com") == "Ada Test"
    assert names.for_mailbox("other@example.com") is None


@pytest.mark.parametrize(
    "raw",
    [
        f"Ada Test, Sam Reply {SECRET}",  # two bare names
        f"not-an-address={SECRET}",  # a bad address
        f"sales@example.com={'N' * 61}",  # a name over 60 characters
        f"{'N' * 61}",  # same, bare
        f"sales@example.com=Sam\nReply {SECRET}",  # not a printable line
        f"sales@example.com=, {SECRET}",  # a pair with no name
        f"=Sam Reply {SECRET}",  # a name with no address
        # the same mailbox twice:
        f"sales@example.com=Sam Reply,SALES@example.com=Ada Test {SECRET}",
    ],
)
def test_two_bare_names_a_bad_address_and_a_long_name_are_refused(raw: str) -> None:
    with pytest.raises(AssistantNamesError) as refused:
        parse_assistant_names(raw)

    message = str(refused.value)
    assert SECRET not in message
    assert "example.com" not in message
    assert "Sam" not in message


@pytest.mark.parametrize("raw", [None, "", "   ", " , ,"])
def test_empty_or_missing_is_not_configured(raw: str | None) -> None:
    names = parse_assistant_names(raw)

    assert not names.configured
    assert names.for_mailbox("sales@example.com") is None


def test_reply_signing_resolves_the_name_by_mailbox_and_carries_the_optout_flag() -> None:
    signing = ReplySigning(parse_assistant_names("Ada Test"), optout_line=True)

    assert signing.name_for("any@example.com") == "Ada Test"
    assert signing.optout_line is True
    assert OPTOUT_LINE == "Reply 'stop' and we will not write again."

"""quotes.strip: what the person wrote, without the mail they answered or their signature."""

import pytest
from fixtures.eml import mail_from

from nod.adapters import quotes

TOP = "Sounds interesting. Can you send more details?"


@pytest.mark.parametrize(
    "name", ["quote_gmail", "quote_outlook", "quote_outlook_original", "quote_apple"]
)
def test_quotes_are_stripped_for_gmail_outlook_and_apple_mail(name) -> None:
    mail = mail_from(name)

    stripped = quotes.strip(mail.text)

    assert stripped == f"{TOP}\n\nAna"
    assert "unsubscribe" in mail.text  # the quoted footer was there to be misread
    assert "unsubscribe" not in stripped


def test_quoted_lines_alone_are_removed_and_the_rest_is_kept() -> None:
    text = f"{TOP}\n> Saw that your firm is hiring.\n>> older\nThanks again."

    assert quotes.strip(text) == f"{TOP}\nThanks again."


def test_a_wrapped_gmail_attribution_line_is_cut() -> None:
    text = (
        f"{TOP}\n\nOn Tue, Nov 3, 2026 at 12:00 PM Sender One\n"
        "<sender1@send.example.com> wrote:\n\n> unsubscribe"
    )

    assert quotes.strip(text) == TOP


def test_a_spanish_attribution_line_is_cut() -> None:
    text = (
        f"{TOP}\n\nEl mar, 3 nov 2026 a las 12:00, Sender One <s@send.example.com> escribió:\n"
        "> baja"
    )

    assert quotes.strip(text) == TOP


def test_a_spanish_outlook_header_block_is_cut() -> None:
    text = f"{TOP}\n\nDe: Sender One\nEnviado el: martes\nPara: Ana\nAsunto: hola\n\nunsubscribe"

    assert quotes.strip(text) == TOP


def test_a_signature_separator_ends_the_text() -> None:
    assert quotes.strip(f"{TOP}\n-- \nAna Client\nCEO, Brandco\nunsubscribe") == TOP
    assert quotes.strip(f"{TOP}\n--\nAna Client") == TOP


def test_a_line_that_only_starts_with_from_is_not_a_header_block() -> None:
    text = f"{TOP}\nFrom what I can see we are fine.\nCall me."

    assert quotes.strip(text) == text


def test_a_from_line_without_sent_and_to_is_kept() -> None:
    text = f"{TOP}\nFrom: the team\nPlease remove me from this list."

    assert quotes.strip(text) == text


def test_the_answer_written_below_the_quote_is_kept_when_nothing_is_above_it() -> None:
    text = (
        "On Tue, Nov 3, 2026 at 12:00 PM Sender One <s@send.example.com> wrote:\n"
        "> Saw that your firm is hiring.\n\nPlease unsubscribe me."
    )

    assert quotes.strip(text) == "Please unsubscribe me."


def test_text_with_no_quote_is_returned_as_it_was_written() -> None:
    assert quotes.strip("Thanks, not interested.") == "Thanks, not interested."  # noqa: B005
    assert quotes.strip("") == ""


@pytest.mark.parametrize(
    "odd",
    [None, 12, b"bytes", "\x00\x00>>>", "\r\n\r\n", "-" * 100_000],
    ids=["none", "int", "bytes", "nul", "blank", "dashes"],
)
def test_odd_input_never_raises(odd) -> None:
    assert isinstance(quotes.strip(odd), str)


def test_a_very_long_line_does_not_make_the_matching_slow() -> None:
    quotes.strip("On " + "a " * 50_000 + "wrote")
    quotes.strip("From: " + "x" * 100_000)


# --- The answer written below the quote is read too -----------------------------

GMAIL_BOTTOM = (
    "Hi Sender,\n\n"
    "On Tue, Nov 3, 2026 at 12:00 PM Sender One <sender1@send.example.com> wrote:\n"
    "> Saw that your firm is hiring.\n"
    "> If you would rather not hear from us, unsubscribe here: https://u.example.com/u/token\n\n"
    "Please unsubscribe me."
)
OUTLOOK_BOTTOM = (
    "Hi Sender,\n\n"
    "From: Sender One <sender1@send.example.com>\n"
    "Sent: Tuesday, November 3, 2026 12:00 PM\n"
    "To: Ana Client <ana@client.example.com>\n"
    "Subject: Your opening\n\n"
    "> Saw that your firm is hiring.\n"
    "> If you would rather not hear from us, unsubscribe here: https://u.example.com/u/token\n\n"
    "Please unsubscribe me."
)


@pytest.mark.parametrize("text", [GMAIL_BOTTOM, OUTLOOK_BOTTOM], ids=["gmail", "outlook"])
def test_a_greeting_above_and_the_answer_below_the_quote_are_both_kept(text) -> None:
    assert quotes.strip(text) == "Hi Sender,\n\nPlease unsubscribe me."


def test_answers_between_quoted_blocks_are_kept_in_order() -> None:
    text = (
        "Hi.\n\nOn Tue, 3 Nov 2026 Sender One wrote:\n> first\n\n"
        "Yes to that.\n\n> second\n\nNo to this."
    )

    assert quotes.strip(text) == "Hi.\n\nYes to that.\n\n\nNo to this."


def test_a_signature_after_the_answer_below_the_quote_still_ends_the_text() -> None:
    text = GMAIL_BOTTOM + "\n-- \nAna Client\nunsubscribe"

    assert quotes.strip(text) == "Hi Sender,\n\nPlease unsubscribe me."

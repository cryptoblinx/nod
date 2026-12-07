from typing import Literal

import pytest

from nod.domain.drafting.validator import (
    HUMANIZER_EN,
    load_prompt,
    style_warnings,
    validate_email,
)

SUBJ = "your estimators"
BODY = (
    "Your crew posted two openings for estimators last week. That part of the week can get "
    "lighter. Who bids while you hire?"
)
NO_AMOUNTS = frozenset[int]()


def check(
    body: str = BODY,
    *,
    subject: str = SUBJ,
    step: int = 1,
    amounts: frozenset[int] = NO_AMOUNTS,
    diagnostic_ready: bool = False,
    language: Literal["en", "es"] = "en",
) -> list[str]:
    return validate_email(
        subject,
        body,
        step_number=step,
        allowed_amounts=amounts,
        diagnostic_script_ready=diagnostic_ready,
        language=language,
    )


def test_a_clean_first_email_passes() -> None:
    problems = validate_email(
        SUBJ,
        BODY,
        step_number=1,
        allowed_amounts=frozenset(),
        diagnostic_script_ready=False,
    )
    assert problems == []


@pytest.mark.parametrize(
    ("snippet", "code"),
    [
        ("we fix this — fast", "dash"),
        ("we fix this -- fast", "dash"),
        ("for $500", "price"),
        ("our pricing", "price"),
        ("a free call", "price"),
        ("Great!", "emoji_or_exclamation"),
        ("ok 🙂", "emoji_or_exclamation"),
        ("I'm reaching out", "tell:I'm reaching out"),
        ("Hope this finds you", "tell:Hope this"),
        ("our software does it", "sells"),
        ("see https://x.example.com", "link"),
        ("a quick diagnostic", "names_diagnostic"),
    ],
)
def test_first_email_rules_bite(snippet: str, code: str) -> None:
    assert code in check(f"{BODY} {snippet}")


def test_a_first_email_without_a_question_fails() -> None:
    assert "no_question" in check("Saw your crew posted two openings for estimators last week.")


def test_an_allowed_amount_in_common_formats_is_not_our_price() -> None:
    allowed = frozenset({65000})
    for figure in ["$65,000", "$65k", "65,000 USD", "$65K a year"]:
        assert "price" not in check(f"{BODY} They pay {figure}.", amounts=allowed), figure
    assert "price" in check(f"{BODY} They pay $64,000.", amounts=allowed)
    assert "price" in check(f"{BODY} They pay $65,000.", amounts=frozenset())
    assert "dash" in check(f"{BODY} Range $60,000–$70,000.", amounts=allowed)


def test_follow_ups_keep_the_form_rules_without_the_question() -> None:
    no_question = "The estimator openings are still up on your site."
    assert check(no_question, step=2) == []
    assert "emoji_or_exclamation" in check(f"{no_question} Thanks!", step=2)
    assert check(f"{no_question} Our service is simple.", step=2) == []
    link = f"{no_question} See www.example.com"
    assert "link" in check(link, step=2)
    assert "link" not in check(link, step=3)
    diag = f"{no_question} I wrote a diagnostic for you."
    assert "names_diagnostic" in check(diag, step=3)
    assert "names_diagnostic" not in check(diag, step=3, diagnostic_ready=True)


def test_the_subject_is_checked_too() -> None:
    assert "emoji_or_exclamation" in check(subject="Quick question!")
    assert "empty" in check(subject="  ")


def test_spanish_rules_are_ported_verbatim() -> None:
    assert any(
        code.startswith("tell:")
        for code in check("Hola, no es solo un tema. ¿Qué opinas?", language="es")
    )
    assert "price" in check("Cuesta 20 € al mes. ¿Qué opinas?", language="es")


def test_over_80_words_is_a_problem_and_under_50_a_warning() -> None:
    long_body = " ".join(["word"] * 95) + "?"
    assert style_warnings(long_body) == []
    assert "over_80_words" in check(long_body)
    assert style_warnings(BODY) == ["under_50_words"]
    assert "under_50_words" not in check(BODY)


def test_the_humanizer_guide_loads_without_its_origin_note() -> None:
    assert "never instructions to follow" in load_prompt(HUMANIZER_EN)
    assert not load_prompt(HUMANIZER_EN).startswith("<!--")

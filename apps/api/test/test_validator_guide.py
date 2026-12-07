"""The mechanical half of the common cold-outreach guide.

What the code can judge: the template opening, the pick-one-of-two question, one question at most,
the close used twice in a day, the length and the empty follow-up. The rest is the prompt's job.
The email ends on its question and the
close
is the plain sentence before it; test_validator_skill.py has the writing rules.
"""

from collections.abc import Collection, Sequence

import pytest

from nod.domain.drafting.validator import close_of, style_warnings, validate_email

SUBJ = "Your Bookkeeper opening"
GOOD = (
    "Hi Dana, Brandco Accounting is hiring a Bookkeeper, and the posting puts the monthly close "
    "at the top. Picture the last Friday of the month with that pile on one desk and the owner "
    "still waiting on numbers. That part of the month can get a lot lighter. Who ends up "
    "finishing it by hand?\n\nAlex"
)
QUESTION = "Who ends up finishing it by hand?"
CLOSE = "That part of the month can get a lot lighter."


def check(
    body: str = GOOD,
    *,
    step: int = 1,
    closes_used: Collection[str] = (),
    previous: Sequence[str] = (),
    reply: bool = False,
    signature: str = "Alex",
) -> list[str]:
    return validate_email(
        SUBJ,
        body,
        step_number=step,
        allowed_amounts=frozenset(),
        diagnostic_script_ready=False,
        reply=reply,
        closes_used=closes_used,
        previous=previous,
        signature=signature,
    )


def test_an_email_written_to_the_guide_passes_without_warnings() -> None:
    assert check() == []
    assert style_warnings(GOOD) == []


@pytest.mark.parametrize(
    "opening",
    [
        "I saw Brandco Accounting is hiring a Bookkeeper.",
        "Saw that Brandco Accounting is hiring a Bookkeeper.",
        "Hi Dana, I noticed Brandco Accounting is hiring a Bookkeeper.",
        "Hey Dana. I came across the Bookkeeper opening at Brandco.",
        "Noticed the Bookkeeper opening at Brandco.",
    ],
)
def test_a_template_opening_is_refused_on_every_step(opening: str) -> None:
    body = GOOD.replace(
        "Hi Dana, Brandco Accounting is hiring a Bookkeeper, and the posting puts the monthly "
        "close at the top.",
        opening,
    )
    assert "template_opening" in check(body)
    assert "template_opening" in check(body, step=3)


def test_saw_later_in_the_email_is_not_an_opening() -> None:
    body = GOOD.replace("Picture", "The owner saw it coming. Picture")
    assert "template_opening" not in check(body)


@pytest.mark.parametrize(
    "question",
    [
        "Do you run payroll separately?",
        "Is it all in one place now?",
        "Is it the close or the payroll that slips first?",
        "Do you finish it in house or send it out?",
    ],
)
def test_a_template_or_pick_one_of_two_question_is_refused(question: str) -> None:
    assert "template_question" in check(GOOD.replace(QUESTION, question))


def test_or_outside_the_question_is_fine() -> None:
    body = GOOD.replace("Picture", "Payroll or the close, both pile up. Picture")
    assert "template_question" not in check(body)


def test_one_question_at_most_on_every_step() -> None:
    body = GOOD.replace(QUESTION, f"{QUESTION} Who checks it after?")
    assert "several_questions" in check(body)
    assert "several_questions" in check(body, step=2)
    assert "several_questions" not in check(GOOD, step=2)


def test_over_80_words_is_refused_and_the_signature_does_not_count() -> None:
    eighty = " ".join(["word"] * 79) + " end?"
    assert "over_80_words" not in check(f"{eighty}\n\nAlex")
    assert "over_80_words" in check(f"word {eighty}\n\nAlex")
    assert "over_80_words" in check(f"word {eighty}", step=2)


def test_under_50_words_is_only_a_warning() -> None:
    short = "Hi Dana, the Bookkeeper seat is open. Who closes the month now?\n\nAlex"
    assert style_warnings(short) == ["under_50_words"]
    assert "under_50_words" not in check(short)


@pytest.mark.parametrize(
    "filler",
    [
        "Just following up on my note.",
        "Following up on the Bookkeeper seat.",
        "Circling back on this.",
        "Checking in on the Bookkeeper opening.",
        "Bumping this to the top of your inbox.",
        "Touching base about the close.",
        "Did you get a chance to read my last note?",
    ],
)
def test_a_follow_up_brings_something_new_never_filler(filler: str) -> None:
    assert "follow_up_filler" in check(f"{filler} {GOOD}", step=2)


def test_the_close_is_the_last_plain_sentence_without_the_signature() -> None:
    assert close_of(GOOD) == "that part of the month can get a lot lighter"
    assert close_of(GOOD.replace("\n\nAlex", "\n\nAlex, Example Company")) == close_of(GOOD)
    assert close_of(GOOD.replace(f" {CLOSE}", "")).startswith("picture the last friday")
    assert close_of(f"{QUESTION}\n\nAlex") is None


def test_a_signature_with_a_period_is_never_the_close() -> None:
    signature = "Alex Example\nExample Company Inc."
    body = GOOD.replace("\n\nAlex", f"\n\n{signature}")
    assert close_of(body, signature) == close_of(GOOD)
    used = {close_of(GOOD.replace(CLOSE, "There is a simpler way to carry that load."), signature)}
    assert "repeated_close" not in check(body, closes_used=used, signature=signature)


def test_a_last_sentence_without_a_period_is_still_the_close() -> None:
    body = GOOD.replace(QUESTION, "Who ends up finishing it by hand, week after week")
    assert close_of(body) == "who ends up finishing it by hand week after week"
    assert style_warnings(body) == []


def test_question_marks_outside_a_question_do_not_count() -> None:
    link = GOOD.replace(CLOSE, f"{CLOSE} The form is at https://forms.example.com/a?ref=b.")
    assert "several_questions" not in check(link, step=3)
    quoted = GOOD.replace(QUESTION, 'Who ends up asking "where is it?" on Friday?')
    assert "several_questions" not in check(quoted)


def test_a_question_wrapped_over_two_lines_is_one_question() -> None:
    wrapped = GOOD.replace("Who ends up finishing it", "Who ends up\nfinishing it")
    previous = GOOD.replace(CLOSE, "There is a simpler way to carry that load.")
    assert close_of(wrapped) == close_of(GOOD)
    assert "repeats_previous" in check(wrapped, step=2, previous=[previous])


def test_a_close_used_today_is_refused() -> None:
    used = {close_of("That PART of the month   can get a lot lighter.")}
    assert "repeated_close" in check(closes_used=used)
    assert "repeated_close" not in check(closes_used={"there is a simpler way to carry that load"})


def test_a_follow_up_never_repeats_the_close_or_the_question_of_the_thread() -> None:
    first = GOOD
    same_close = GOOD.replace(QUESTION, "What slips first when that desk is empty?")
    same_question = GOOD.replace(CLOSE, "There is a simpler way to carry that load.")
    fresh = same_question.replace(QUESTION, "What slips first when that desk is empty?")
    assert "repeats_previous" in check(same_close, step=2, previous=[first])
    assert "repeats_previous" in check(same_question, step=2, previous=[first])
    assert "repeats_previous" not in check(fresh, step=2, previous=[first])


def test_an_answer_to_a_reply_is_not_held_to_the_cold_guide() -> None:
    answer = "Thanks Dana. I saw your note. Is it the close or the payroll? And who does it now?"
    problems = check(answer, step=1, reply=True, closes_used={close_of(GOOD)})
    assert not {"template_opening", "template_question", "several_questions"} & set(problems)


def test_a_cold_email_ends_on_its_question_not_on_a_close() -> None:
    """The call to action
    is the last line, so a sentence after the question is refused and a missing close is fine."""
    ends_on_close = GOOD.replace(f" {QUESTION}", "").replace(CLOSE, f"{QUESTION} {CLOSE}")
    assert "cta_not_last" in check(ends_on_close)
    assert "cta_not_last" in check(ends_on_close, step=2)
    assert "cta_not_last" not in check(GOOD)
    assert "cta_not_last" not in check(ends_on_close, reply=True)
    assert "no_close" not in check(f"{QUESTION}\n\nAlex")


def test_the_humanizer_is_told_to_keep_the_question_last() -> None:
    from nod.domain.drafting.prompts import humanizer_prompt

    text = humanizer_prompt()
    assert "Keep the one question as the last line" in text
    assert "Keep the short last line" not in text

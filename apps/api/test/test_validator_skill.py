"""The mechanical half of the cold-email writing rules.

Subject, opening, wording, the one call to action that asks for interest, the length limits and
Latin American Spanish. The judgement (the observation, the real proof) is the prompt's job.
"""

from collections.abc import Sequence
from typing import Literal

import pytest

from nod.domain.drafting.validator import close_of, style_warnings, validate_email

SUBJ = "monthly close"
GOOD = (
    "Hi Dana, Brandco Accounting is hiring a Bookkeeper, and the posting puts the monthly close "
    "at the top. That usually means the owner is still waiting on numbers the last Friday of the "
    "month. I build agents that pull the bank statements and match them, and I can show it "
    "working on one month of yours. Worth a look?\n\nAlex"
)
CTA = "Worth a look?"
OPENING = (
    "Hi Dana, Brandco Accounting is hiring a Bookkeeper, and the posting puts the monthly close "
    "at the top."
)
TOUCH_2 = (
    "Hi Dana, the Brandco posting also says the same hire runs payroll entry on Mondays. The "
    "agent can take the timesheets in and key them, so she only checks the totals. Would that "
    "part help?\n\nAlex"
)
ES_GOOD = (
    "Hola Ana, en Casa Lupe están buscando una hostess, y el anuncio dice que la mitad del "
    "trabajo es contestar mensajes de reservas. Un viernes por la noche eso son muchos mensajes "
    "pidiendo mesa con la puerta llena. Trabajo con equipos de sala y construyo agentes "
    "que contestan esos mensajes y apartan la mesa, así ustedes solo revisan la lista. "
    "¿Te interesa ver cómo?\n\nAlex"
)


def check(
    body: str = GOOD,
    *,
    subject: str = SUBJ,
    step: int = 1,
    language: Literal["en", "es"] = "en",
    reply: bool = False,
    previous: Sequence[str] = (),
) -> list[str]:
    return validate_email(
        subject,
        body,
        step_number=step,
        allowed_amounts=frozenset(),
        diagnostic_script_ready=False,
        language=language,
        reply=reply,
        previous=previous,
        signature="Alex",
    )


def test_an_email_written_to_the_skill_passes_in_both_languages() -> None:
    assert check() == []
    assert style_warnings(GOOD) == []
    assert check(ES_GOOD, subject="reservas por whatsapp", language="es") == []


def test_touch_2_written_to_the_skill_passes() -> None:
    assert check(TOUCH_2, subject="Re: monthly close", step=2, previous=[GOOD]) == []
    assert style_warnings(TOUCH_2, step_number=2) == []


# --- the subject -------------------------------------------------------------------------------


@pytest.mark.parametrize("subject", ["monthly close", "question about Brandco", "the close"])
def test_a_short_internal_subject_passes(subject: str) -> None:
    assert check(subject=subject) == []


def test_a_subject_over_4_words_is_refused() -> None:
    assert "subject_over_4_words" in check(subject="A faster way to close your month")
    assert "subject_over_4_words" not in check(subject="faster month end close")


def test_the_re_of_a_follow_up_is_not_a_word_of_the_subject() -> None:
    problems = check(TOUCH_2, subject="Re: faster month end close", step=2, previous=[GOOD])
    assert "subject_over_4_words" not in problems
    assert "subject_over_4_words" in check(
        TOUCH_2, subject="Re: a faster month end close", step=2, previous=[GOOD]
    )


@pytest.mark.parametrize("subject", ["3 hours back", "close in 2026", "Q4 close"])
def test_a_subject_with_a_number_is_refused(subject: str) -> None:
    assert "subject_number" in check(subject=subject)


def test_a_buzzword_in_the_subject_is_refused() -> None:
    assert "buzzword:AI-powered" in check(subject="AI-powered close")


# --- the opening -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "opening",
    [
        "I build agents for accounting firms like Brandco.",
        "Hi Dana, I'm Alex and I build agents.",
        "Hi Dana, I've been looking at Brandco Accounting.",
        "My name is Alex and I run Example Company.",
        "Hello Dana, my name is Alex.",
        "Hope you are doing well, Dana.",
        "Hi Dana, I hope this finds you well.",
        "Hi Dana, just wanted to ask about the Bookkeeper opening.",
    ],
)
def test_a_first_line_about_owner_is_refused(opening: str) -> None:
    assert "forbidden_opening" in check(GOOD.replace(OPENING, opening))
    assert "forbidden_opening" in check(GOOD.replace(OPENING, opening), step=3)


@pytest.mark.parametrize(
    "opening",
    [
        "Soy Alex y construyo agentes para restaurantes.",
        "Hola Ana, soy Alex de Example Company.",
        "Mi nombre es Alex.",
        "Hola Ana, me llamo Alex.",
        "Espero que estés bien, Ana.",
        "Hola Ana, te escribo por la vacante de hostess.",
    ],
)
def test_a_spanish_first_line_about_owner_is_refused(opening: str) -> None:
    body = ES_GOOD.replace(ES_GOOD.split(". ")[0] + ".", opening)
    assert "forbidden_opening" in check(body, subject="reservas", language="es")


@pytest.mark.parametrize(
    "opening",
    [
        "Hi Ian, Brandco Accounting is hiring a Bookkeeper.",
        "In Brandco's posting, the monthly close comes first.",
        "It looks like Brandco Accounting is hiring a Bookkeeper.",
        "Iron Works Accounting is hiring a Bookkeeper.",
    ],
)
def test_words_that_only_start_with_i_are_not_an_opening_about_owner(opening: str) -> None:
    assert "forbidden_opening" not in check(GOOD.replace(OPENING, opening))


def test_i_later_in_the_email_is_fine() -> None:
    assert "forbidden_opening" not in check()  # GOOD says "I build agents" in its third line


# --- the wording -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "phrase",
    [
        "AI-powered",
        "AI driven",
        "innovative",
        "cutting-edge",
        "state of the art",
        "seamless",
        "streamlined",
        "best-in-class",
    ],
)
def test_a_buzzword_is_refused_with_its_words(phrase: str) -> None:
    body = GOOD.replace("I build agents", f"I build {phrase} agents")
    assert f"buzzword:{phrase}" in check(body)


@pytest.mark.parametrize(
    "phrase",
    [
        "save you time",
        "save your team hours",
        "saves money",
        "automate your business",
        "increase efficiency",
        "boost your productivity",
        "grow revenue",
        "30% faster",
        "a clear ROI",
    ],
)
def test_a_generic_roi_phrase_is_refused(phrase: str) -> None:
    body = GOOD.replace("Worth a look?", f"It can {phrase}. Worth a look?")
    assert any(code.startswith("generic_roi:") for code in check(body)), phrase


@pytest.mark.parametrize(
    "phrase",
    [
        "ahorrar tiempo",
        "ahorra dinero",
        "automatizar tu negocio",
        "mejorar la eficiencia",
        "aumentar tus ventas",
        "un 30% más rápido",
    ],
)
def test_a_spanish_generic_roi_phrase_is_refused(phrase: str) -> None:
    body = ES_GOOD.replace("¿Te interesa", f"Es para {phrase}. ¿Te interesa")
    problems = check(body, subject="reservas", language="es")
    assert any(code.startswith("generic_roi:") for code in problems), phrase


@pytest.mark.parametrize("word", ["innovador", "innovadora", "de vanguardia", "disruptiva"])
def test_a_spanish_buzzword_is_refused(word: str) -> None:
    body = ES_GOOD.replace("construyo agentes", f"construyo agentes {word}")
    assert f"buzzword:{word}" in check(body, subject="reservas", language="es")


def test_a_phrase_the_tells_already_catch_is_not_counted_twice() -> None:
    problems = check(GOOD.replace("I build agents", "I build game-changing agents"))
    assert [code for code in problems if "game" in code] == ["tell:game-changing"]


@pytest.mark.parametrize(
    "claim",
    [
        "We helped three firms close faster.",
        "Our clients close in two days.",
        "Firms like yours use it every month.",
        "I've helped dozens of bookkeepers.",
        "Here is a case study.",
    ],
)
def test_invented_proof_is_refused(claim: str) -> None:
    assert "claims_clients" in check(GOOD.replace(CTA, f"{claim} {CTA}"))


@pytest.mark.parametrize(
    "claim", ["Hemos ayudado a otros restaurantes.", "Nuestros clientes lo usan cada noche."]
)
def test_spanish_invented_proof_is_refused(claim: str) -> None:
    body = ES_GOOD.replace("¿Te interesa", f"{claim} ¿Te interesa")
    assert "claims_clients" in check(body, subject="reservas", language="es")


def test_the_real_proof_passes() -> None:
    body = GOOD.replace("I build agents", "I come from hospitality operations, and I build agents")
    assert check(body) == []


def test_a_demo_on_their_own_data_is_the_no_risk_offer_not_a_pitch() -> None:
    body = GOOD.replace("show it working on", "do a demo with")
    assert check(body) == []
    assert "sells" in check(GOOD.replace("I build agents", "Our software builds agents"))


# --- the call to action ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cta",
    [
        "Worth a look?",
        "Want me to show you how?",
        "Would that help?",
        "How many hours a week go into that today?",
    ],
)
def test_a_cta_that_asks_for_interest_passes(cta: str) -> None:
    assert check(GOOD.replace(CTA, cta)) == []


@pytest.mark.parametrize(
    "cta",
    [
        "Open to a quick call?",
        "Do you have 15 minutes?",
        "Could we set up a call?",
        "Can I send you a calendar invite?",
        "When can we schedule a demo?",
        "Free to talk this week?",
        "Are you available tomorrow?",
        "Do you have some time to look?",
        "Worth a chat?",
    ],
)
def test_a_cta_that_asks_for_time_is_refused(cta: str) -> None:
    assert "asks_for_time" in check(GOOD.replace(CTA, cta))


def test_a_time_ask_written_as_a_statement_is_refused_too() -> None:
    body = GOOD.replace(CTA, "Worth a look? Happy to set up a call")
    assert "asks_for_time" in check(body)


@pytest.mark.parametrize(
    "cta", ["¿Tienes 15 minutos?", "¿Agendamos una llamada?", "¿Podemos hablar esta semana?"]
)
def test_a_spanish_cta_that_asks_for_time_is_refused(cta: str) -> None:
    body = ES_GOOD.replace("¿Te interesa ver cómo?", cta)
    assert "asks_for_time" in check(body, subject="reservas", language="es")


def test_a_meeting_or_this_week_in_the_scene_is_not_a_time_ask() -> None:
    body = GOOD.replace(
        "That usually means",
        "The Monday meeting this week waits on it, and a call to the bank. That usually means",
    )
    assert "asks_for_time" not in check(body)
    question = "What lands on the desk this week?"
    assert "asks_for_time" not in check(TOUCH_2.replace("Would that part help?", question), step=2)


def test_the_one_question_is_the_last_line() -> None:
    body = GOOD.replace("Worth a look?", "Worth a look? The month end can get lighter.")
    assert "cta_not_last" in check(body)
    assert "cta_not_last" in check(TOUCH_2.replace("?", "? It is simple."), step=2)
    assert "cta_not_last" not in check(GOOD)


def test_a_follow_up_without_a_question_needs_no_cta() -> None:
    no_question = TOUCH_2.replace(" Would that part help?", "")
    assert "cta_not_last" not in check(no_question, step=2, previous=[GOOD])


def test_the_close_is_the_plain_sentence_before_the_cta() -> None:
    assert close_of(GOOD) == (
        "i build agents that pull the bank statements and match them and i can show it working "
        "on one month of yours"
    )
    ends_plain = GOOD.replace(" Worth a look?", "")
    assert close_of(ends_plain) == close_of(GOOD)
    assert close_of("Who closes the month now?\n\nAlex") is None


def test_an_answer_to_a_reply_is_not_held_to_the_skill() -> None:
    answer = "I can show you on Tuesday. Do you have 15 minutes for a quick call?"
    problems = check(answer, subject="", reply=True)
    assert not {"forbidden_opening", "asks_for_time", "cta_not_last"} & set(problems)


# --- the length --------------------------------------------------------------------------------


def test_over_100_words_is_refused_in_any_language() -> None:
    hundred = " ".join(["palabra"] * 99) + " fin?"
    assert "over_100_words" not in check(f"{hundred}\n\nAlex", subject="reservas", language="es")
    long_es = f"palabra {hundred}\n\nAlex"
    assert "over_100_words" in check(long_es, subject="reservas", language="es")
    assert "over_100_words" in check(f"word {hundred}")


def test_touch_2_is_at_most_50_words() -> None:
    fifty = " ".join(["word"] * 49) + " end?"
    assert "over_50_words_step_2" not in check(f"{fifty}\n\nAlex", step=2)
    assert "over_50_words_step_2" in check(f"word {fifty}\n\nAlex", step=2)
    assert "over_50_words_step_2" not in check(f"word {fifty}\n\nAlex", step=3)
    assert "over_50_words_step_2" in check(f"word {fifty}", subject="x", step=2, language="es")


def test_touch_2_under_30_words_is_only_a_warning() -> None:
    short = "Hi Dana, the posting also lists payroll entry. Would that part help?\n\nAlex"
    assert style_warnings(short, step_number=2) == ["under_30_words"]
    assert style_warnings(TOUCH_2, step_number=2) == []
    assert style_warnings(TOUCH_2) == ["under_50_words"]  # step 1 keeps its 50
    assert "under_30_words" not in check(short, step=2)


# --- Latin American Spanish --------------------------------------------------------------------


@pytest.mark.parametrize(
    "words",
    ["vosotros", "usáis", "tenéis", "os", "vuestra", "hostelería", "gestoría", "asesoría"],
)
def test_spain_spanish_is_refused_in_a_spanish_campaign(words: str) -> None:
    body = ES_GOOD.replace("así ustedes solo", f"así {words} solo")
    assert f"spain_spanish:{words}" in check(body, subject="reservas", language="es")


def test_spain_spanish_is_refused_in_an_answer_too() -> None:
    answer = "Claro, os lo enseño con vuestros datos. ¿Qué día os va bien?"
    problems = check(answer, subject="", language="es", reply=True)
    assert "spain_spanish:os" in problems
    assert "spain_spanish:vuestros" in problems


def test_neutral_spanish_passes_and_english_is_not_read_as_spanish() -> None:
    assert not any(c.startswith("spain_spanish") for c in check(ES_GOOD, language="es"))
    assert "spain_spanish:os" not in check(GOOD.replace("Worth", "OS and apps. Worth"))

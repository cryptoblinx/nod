"""Cold-email validator and humanizer prompts.

The English price rule leaves money figures to MONEY_FIGURE: its
money figures are handled by MONEY_FIGURE so that the prospect's own salary can be quoted.

The cold-outreach guide (etc/cold-guide-en.md) adds the
part of the guide that code can judge, on English cold emails only (never on an answer to a reply):
no template opening, no pick-one-of-two question, one question at most, a close not used today and
not repeated in the thread, at most 80 words, and follow-ups that bring something new.

The mechanical half of the cold-email guide lives in `cold_skill`: on every cold email, in both
languages, a short subject, an opening about them, no buzzwords, generic ROI or invented proof,
one call to action at the end that asks for interest and not for time, never over 100 words and
touch 2 at most 50. The email ends on its question, and its close is the plain sentence before it.
"""

import re
import unicodedata
from collections.abc import Collection, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Literal

from nod.config import REPO_ROOT
from nod.domain.drafting import cold_skill

HUMANIZER_EN = REPO_ROOT / "etc" / "humanizer-email-en.md"

MAX_WORDS = 80  # a cold email (the guide); an answer to a reply keeps REPLY_MAX_WORDS
REPLY_MAX_WORDS = 90
MIN_WORDS = 50
TOUCH_2_MIN_WORDS = cold_skill.TOUCH_2_MIN_WORDS
FIRST_EMAIL_STEP = 1
LINK_FREE_STEPS = frozenset({1, 2})

RE_RAYA = re.compile(r"[—–]|\s--\s")
RE_PRECIO = re.compile(r"\d\s*(€|eur\b|euros\b)|\bgratis\b|\bprecio\b", re.IGNORECASE)
RE_PRECIO_EN_WORDS = re.compile(r"\bfree\b|\bpric(e|es|ing)\b", re.IGNORECASE)
RE_EMOJI = re.compile("[\U0001f300-\U0001faff☀-➿]")
RE_TELLS = re.compile(
    r"\bno (es )?(solo|sólo)\b|\bno se trata de\b|\bmás que un\b|espero que (estés|te encuentres)"
    r"|\bte escribo porque\b|\bquería comentarte\b|\bvamos al grano\b|\bcrucial\b|\bpotenciar\b"
    r"|\brevolucion\w+|\bsinergia\w*|\bsolución integral\b|\bsin duda\b|\bsiguiente nivel\b"
    r"|\bme ha encantado\b|\badmiro\b|\bdime si te interesa\b",
    re.IGNORECASE,
)
RE_TELLS_EN = re.compile(
    r"\bnot (just|only)\b|\bit'?s not about\b|\bmore than just\b|\bhope (this|you)\b"
    r"|\bi'?m reaching out\b|\bwanted to\b|\blet'?s dive\b|\bcrucial\b|\bleverage\b"
    r"|\brevolutioni[sz]\w+|\bsynerg\w+|\bgame.?chang\w+|\bnext level\b"
    r"|\bi love\b|\bi admire\b|\blet me know if\b",
    re.IGNORECASE,
)
LANGUAGE_RULES = {"es": (RE_PRECIO, RE_TELLS), "en": (RE_PRECIO_EN_WORDS, RE_TELLS_EN)}

# Money figures; the trailing k must end the word so "$5 kids" is not five thousand.
RE_MONEY_SYMBOL = re.compile(r"\$\s*(\d[\d,]*(?:\.\d+)?)\s*([kK]\b)?")
RE_MONEY_WORD = re.compile(r"(\d[\d,]*)\s*(?:usd|dollars?)\b", re.IGNORECASE)
# "Demo" is not in this rule: showing the work on their own data is a no-risk offer.
RE_SELLS = re.compile(r"\bour (software|product|system|tool|platform|service)s?\b", re.IGNORECASE)
RE_LINK = re.compile(r"https?:|www\.", re.IGNORECASE)
RE_DIAGNOSTIC = re.compile(r"\bdiagn[oó]stic\w*", re.IGNORECASE)

# The common cold-outreach guide: the template opening and the template question.
RE_TEMPLATE_OPENING = re.compile(
    r"^\W*((hi|hello|hey)\b[^.?!\n]{0,40}?[.,:]?\s*)?(i\s+)?(saw|noticed|came\s+across)\b",
    re.IGNORECASE,
)
RE_TEMPLATE_QUESTION = re.compile(
    r"\bseparately\b|centrali[sz]\w*|\bin\s+one\s+place\b|\bsame\s+place\b", re.IGNORECASE
)
RE_PICK_ONE_OF_TWO = re.compile(r"\bor\b|\beither\b", re.IGNORECASE)
RE_FOLLOW_UP_FILLER = re.compile(
    r"\bfollowing\s+up\b|\bcircling\s+back\b|\bchecking\s+in\b|\bbump(ing)?\s+(this|it)\b"
    r"|\btouching\s+base\b|\bdid\s+you\s+(get|have)\s+a\s+chance\b",
    re.IGNORECASE,
)
# A sentence ends at a mark followed by a space, or at a blank line; a single line break inside a
# sentence (hard-wrapped text) does not end it.
RE_SENTENCE_END = re.compile(r"(?<=[.?!])\s+|\n\s*\n")
SENTENCE_PUNCTUATION = (".", "?", "!")
CLOSING_QUOTES = "\"')]”’"
# Without the campaign's signature, a trailing line this short and with no sentence mark is taken
# for the signature ("Sam", "Sam, Example Company").
SIGNATURE_MAX_WORDS = 4


def style_warnings(
    body: str, signature: str = "", *, step_number: int = FIRST_EMAIL_STEP
) -> list[str]:
    """Advice for the reviewer; never blocks a draft. Touch 2 is short: 30 words, not 50."""
    words = _word_count(body, signature)
    if step_number == cold_skill.TOUCH_2_STEP:
        return ["under_30_words"] if words < TOUCH_2_MIN_WORDS else []
    return ["under_50_words"] if words < MIN_WORDS else []


def _without_signature(body: str, signature: str = "") -> str:
    """The body without its signature: the campaign's, when given and present, else short lines.

    A trailing line counts as the signature only when it is short and ends in no sentence mark, so
    a last sentence that forgot its period stays in the body.
    """
    body = body.strip()
    known = signature.strip()
    if known and body.endswith(known):
        return body[: -len(known)].strip()
    lines = body.splitlines()
    while lines and _looks_like_signature(lines[-1]):
        lines.pop()
    return "\n".join(lines).strip()


def _looks_like_signature(line: str) -> bool:
    text = line.strip()
    return not text.endswith(SENTENCE_PUNCTUATION) and len(text.split()) <= SIGNATURE_MAX_WORDS


def _word_count(body: str, signature: str = "") -> int:
    return len(_without_signature(body, signature).split())


def _sentences(body: str) -> list[str]:
    parts = (" ".join(part.split()) for part in RE_SENTENCE_END.split(body))
    return [part for part in parts if part]


def _is_question(sentence: str) -> bool:
    return sentence.rstrip(CLOSING_QUOTES).endswith("?")


def _normalized(sentence: str) -> str:
    """Lower case, no accents, no punctuation, single spaces: two spellings of a sentence match."""
    folded = unicodedata.normalize("NFKD", sentence)
    plain = "".join(char for char in folded if not unicodedata.combining(char)).lower()
    return " ".join(re.sub(r"[^\w\s]", " ", plain).split())


def close_of(body: str, signature: str = "") -> str | None:
    """The last plain sentence, normalized: the one before the closing question, if any.

    A cold email ends on its call to action, and that question is short and may be the same in
    many emails; the sentence before it (what the offer does, with its proof) is the one
    that must not repeat. None when no plain sentence comes before the end.
    """
    sentences = _sentences(_without_signature(body, signature))
    if sentences and _is_question(sentences[-1]):
        sentences = sentences[:-1]
    if not sentences or _is_question(sentences[-1]):
        return None
    return _normalized(sentences[-1]) or None


def _questions_of(body: str) -> list[str]:
    return [_normalized(s) for s in _sentences(body) if _is_question(s)]


def load_prompt(path: Path) -> str:
    """The prompt file without its leading HTML origin note."""
    text = path.read_text(encoding="utf-8").lstrip()
    if text.startswith("<!--"):
        end = text.find("-->")
        if end != -1:
            text = text[end + len("-->") :]
    return text.strip()


def validate_email(
    subject: str,
    body: str,
    *,
    step_number: int,
    allowed_amounts: frozenset[int],
    diagnostic_script_ready: bool,
    language: Literal["en", "es"] = "en",
    reply: bool = False,
    closes_used: Collection[str] = (),
    previous: Sequence[str] = (),
    signature: str = "",
) -> list[str]:
    """What keeps a draft from reaching the reviewer. Empty list = passes. Codes are stable.

    An answer to a reply (`reply`) is checked on the same form and price rules, never needs a
    question, and may carry no link at any turn (its `step_number` is the agent's turn, not a step).
    `closes_used` are the closes (`close_of`) of today's other cold drafts; `previous` the bodies of
    the earlier emails of the same thread; `signature` the campaign's, so it is never the close.
    """
    parts = (subject, body)
    problems: list[str] = []
    problems += _form_problems(parts, language)
    if language == "en":
        problems += _money_problems(parts, allowed_amounts)
    if step_number == FIRST_EMAIL_STEP and not reply:
        problems += _first_email_problems(parts)
    if not reply:
        problems += _skill_problems(subject, body, step_number, language, signature)
    if language == "en" and not reply:
        problems += _guide_problems(body, step_number, closes_used, previous, signature)
    if language == "es":
        problems += cold_skill.spain_spanish_problems(parts)
    if (reply or step_number in LINK_FREE_STEPS) and any(RE_LINK.search(part) for part in parts):
        problems.append("link")
    if not diagnostic_script_ready and any(RE_DIAGNOSTIC.search(part) for part in parts):
        problems.append("names_diagnostic")
    return list(dict.fromkeys(problems))


def _form_problems(parts: tuple[str, ...], language: Literal["en", "es"]) -> list[str]:
    re_price, re_tells = LANGUAGE_RULES[language]
    problems: list[str] = []
    if any(not part.strip() for part in parts):
        problems.append("empty")
    if any(RE_RAYA.search(part) for part in parts):
        problems.append("dash")
    if any(re_price.search(part) for part in parts):
        problems.append("price")
    if any(RE_EMOJI.search(part) or "!" in part for part in parts):
        problems.append("emoji_or_exclamation")
    for part in parts:
        problems += [f"tell:{match.group(0)}" for match in re_tells.finditer(part)]
    return problems


def _money_problems(parts: tuple[str, ...], allowed_amounts: frozenset[int]) -> list[str]:
    for part in parts:
        if any(amount not in allowed_amounts for amount in _money_figures(part)):
            return ["price"]
    return []


def _money_figures(text: str) -> list[int]:
    figures = []
    for match in RE_MONEY_SYMBOL.finditer(text):
        figures.append(_to_integer(match.group(1), thousands=bool(match.group(2))))
    for match in RE_MONEY_WORD.finditer(text):
        figures.append(_to_integer(match.group(1), thousands=False))
    return figures


def _to_integer(digits: str, *, thousands: bool) -> int:
    value = Decimal(digits.replace(",", ""))
    return int(value * 1000) if thousands else int(value)


def _first_email_problems(parts: tuple[str, ...]) -> list[str]:
    problems = []
    if any(RE_SELLS.search(part) for part in parts):
        problems.append("sells")
    if not any("?" in part for part in parts):
        problems.append("no_question")
    return problems


def _skill_problems(
    subject: str, body: str, step_number: int, language: Literal["en", "es"], signature: str
) -> list[str]:
    """The cold-email guide's mechanical rules, on every step of a cold sequence and in both
    languages."""
    stripped = _without_signature(body, signature)
    sentences = _sentences(stripped)
    questions = [s for s in sentences if _is_question(s)]
    return [
        *cold_skill.subject_problems(subject),
        *cold_skill.opening_problems(body),
        *cold_skill.wording_problems((subject, body), language),
        *cold_skill.cta_problems(sentences, questions, language),
        *cold_skill.length_problems(len(stripped.split()), step_number),
    ]


def _guide_problems(
    body: str,
    step_number: int,
    closes_used: Collection[str],
    previous: Sequence[str],
    signature: str,
) -> list[str]:
    """The mechanical half of the cold-outreach guide, on every step of a cold sequence."""
    problems: list[str] = []
    questions = [s for s in _sentences(body) if _is_question(s)]
    if RE_TEMPLATE_OPENING.search(body):
        problems.append("template_opening")
    if any(RE_TEMPLATE_QUESTION.search(q) or RE_PICK_ONE_OF_TWO.search(q) for q in questions):
        problems.append("template_question")
    if len(questions) > 1:
        problems.append("several_questions")
    close = close_of(body, signature)
    if close is not None and close in set(closes_used):
        problems.append("repeated_close")
    if _word_count(body, signature) > MAX_WORDS:
        problems.append("over_80_words")
    if step_number > FIRST_EMAIL_STEP:
        problems += _follow_up_problems(body, close, previous, signature)
    return problems


def _follow_up_problems(
    body: str, close: str | None, previous: Sequence[str], signature: str
) -> list[str]:
    problems = []
    if RE_FOLLOW_UP_FILLER.search(body):
        problems.append("follow_up_filler")
    earlier_closes = {close_of(body, signature) for body in previous} - {None}
    earlier_questions = {q for body in previous for q in _questions_of(body)}
    if close in earlier_closes or earlier_questions.intersection(_questions_of(body)):
        problems.append("repeats_previous")
    return problems

"""The mechanical half of the cold-email guide (`etc/cold-guide-en.md`). What code can judge
lives here; `validator.validate_email` calls it on cold emails (never on an answer to a
reply). Every function takes text already split by the validator, so this module has no state:

- the subject: 1 to 4 words, no numbers;
- the opening: never "I", "My name is", "I hope", "Soy Ana", "Espero que";
- the wording: no buzzwords, no generic ROI phrases, no invented clients or testimonials;
- the call to action: the only question is the last line and asks for interest, never for time;
- the length: never over 100 words; step 2 (touch 2) at most 50;
- Latin American Spanish: no vosotros forms and no Spain-only words.
"""

import re
from collections.abc import Sequence

SUBJECT_MAX_WORDS = 4
HARD_MAX_WORDS = 100  # the skill's ceiling, in any language and on any step
TOUCH_2_STEP = 2
TOUCH_2_MIN_WORDS = 30
TOUCH_2_MAX_WORDS = 50

# "Re: " and "Fwd: " of a follow-up are not words of the subject.
RE_SUBJECT_PREFIX = re.compile(r"^\s*(?:(?:re|fwd?|rv)\s*:\s*)+", re.IGNORECASE)
RE_DIGIT = re.compile(r"\d")

# A greeting with a name, then the first words. "I" alone counts; "In", "It" or "Iron" do not.
RE_FORBIDDEN_OPENING = re.compile(
    r"^\W*(?:(?:hi|hello|hey|dear|hola|buen[oa]s(?:\s+d[ií]as|\s+tardes)?|estimad[oa])\b"
    r"[^,.:;?!\n]{0,30}[,.:;]?\s*)?"
    r"(?:i\b|i['’](?:m|ve|d|ll)\b|my\s+name\s+is\b|hope\b|just\s+wanted\b"
    r"|soy\b|mi\s+nombre\s+es\b|me\s+llamo\b|espero\s+que\b|te\s+escribo\b|le\s+escribo\b"
    r"|quer[ií]a\b|quiero\s+presentar)",
    re.IGNORECASE,
)

# Buzzwords the language's tells (validator.RE_TELLS*) do not already catch.
RE_BUZZWORDS = {
    "en": re.compile(
        r"\bai[- ](?:powered|driven|first)\b|\binnovat\w+|\bcutting[- ]edge\b"
        r"|\bstate[- ]of[- ]the[- ]art\b|\bbest[- ]in[- ]class\b|\bworld[- ]class\b"
        r"|\bseamless\w*|\bstreamlin\w+|\bdisrupt\w*|\bturnkey\b|\bnext[- ]gen\w*"
        r"|\bempower\w*|\bunlock\w*",
        re.IGNORECASE,
    ),
    "es": re.compile(
        r"\binnovador\w*|\binnovaci[oó]n\w*|\bde vanguardia\b|\bvanguardista\w*"
        r"|\bdisruptiv\w+|\bllave en mano\b|\bimpulsad[oa] por (?:la )?(?:ia|inteligencia)\b"
        r"|\bcon (?:la )?ia\b|\bsin fricci[oó]n\b",
        re.IGNORECASE,
    ),
}

# "Save time" and its family: the skill says to name the task instead.
RE_GENERIC_ROI = {
    "en": re.compile(
        r"\bsav(?:e|es|ing)\s+(?:you\s+|your\s+(?:team|staff|business)\s+)?"
        r"(?:time|money|hours|\d+)\b"
        r"|\bautomat\w*\s+your\s+(?:business|workflows?|operations|processes|company)\b"
        r"|\b(?:increas|boost|improv|maximi[sz]|grow)\w*\s+(?:your\s+)?"
        r"(?:efficiency|productivity|revenue|profits?|sales|roi|margins?)\b"
        r"|\broi\b|\d+\s*(?:%|percent\b)",
        re.IGNORECASE,
    ),
    "es": re.compile(
        r"\bahorr\w*\s+(?:tiempo|dinero|horas|\d+)\b"
        r"|\bautomatiz\w*\s+(?:tu|su)\s+(?:negocio|empresa|despacho|restaurante)\b"
        r"|\b(?:aument|mejor|increment|maximiz|impuls)\w*\s+(?:la\s+|tu\s+|su\s+|sus\s+|tus\s+)?"
        r"(?:eficiencia|productividad|ventas|ingresos|rentabilidad|m[aá]rgenes)\b"
        r"|\bretorno de (?:la )?inversi[oó]n\b|\d+\s*(?:%|por\s*ciento\b)",
        re.IGNORECASE,
    ),
}

# Proof no email may claim on its own: clients, results, testimonials.
RE_CLAIMS_CLIENTS = {
    "en": re.compile(
        r"\bour\s+(?:clients|customers)\b|\bclients\s+like\s+you\b"
        r"|\b(?:companies|firms|businesses|teams|restaurants|owners|agencies)\s+like\s+yours?\b"
        r"|\bwe(?:['’]ve|\s+have)?\s+helped\b|\bi(?:['’]ve|\s+have)?\s+helped\s+(?:other|dozens"
        r"|hundreds|many|several)\b|\btestimonials?\b|\bcase\s+stud(?:y|ies)\b",
        re.IGNORECASE,
    ),
    "es": re.compile(
        r"\bnuestros\s+clientes\b|\b(?:empresas|negocios|despachos|firmas|restaurantes)\s+como"
        r"\s+(?:el\s+|la\s+)?(?:tuy[oa]|suy[oa])s?\b|\bhemos\s+ayudado\b"
        r"|\bhe\s+ayudado\s+a\s+(?:otr|decenas|cientos|muchos|varios)\w*|\btestimonios?\b"
        r"|\bcasos?\s+de\s+[eé]xito\b",
        re.IGNORECASE,
    ),
}

# A call to action that asks for time. Read only on the questions and the last line, so a scene
# such as "the Monday meeting" or "who answers a call at 9" in the problem line stays legal.
RE_TIME_ASK = {
    "en": re.compile(
        r"\b(?:quick|short|brief|phone|zoom|video|intro|discovery)\s+(?:call|chat|meeting)\b"
        r"|\b(?:on|for|have|set\s+up|book|schedule|grab|jump\s+on|hop\s+on)\s+a\s+"
        r"(?:call|chat|meeting)\b|\ba\s+(?:call|chat|meeting)\s*\?"
        r"|\b(?:have|got|find|spare)\s+(?:some\s+|a\s+few\s+minutes\s+of\s+)?time\b"
        r"|\b\d+\s*(?:min|mins|minutes)\b|\b(?:five|ten|fifteen|twenty|thirty)\s+minutes\b"
        r"|\bcalendar\b|\bcalendly\b|\bschedul\w*|\bzoom\b|\bmeet\s+(?:up|with)\b",
        re.IGNORECASE,
    ),
    "es": re.compile(
        r"\b(?:videollamada|reunirnos|juntarnos|agend\w+|calendario|calendly|zoom)\b"
        r"|\b(?:llamada|reuni[oó]n|charla)\s+(?:breve|corta|r[aá]pida)\b"
        r"|\b(?:breve|corta|r[aá]pida)\s+(?:llamada|reuni[oó]n|charla)\b"
        r"|\b(?:tienes|tiene|tengas|tenga|tendr[ií]as?)\s+(?:un\s+)?(?:rato|tiempo|momento)\b"
        r"|\b\d+\s*min(?:utos)?\b|\b(?:cinco|diez|quince|veinte|treinta)\s+minutos\b",
        re.IGNORECASE,
    ),
}
# "This week" asks for time only next to a verb of meeting: "what lands on your desk this week?"
# is a scene, "free to talk this week?" is a request for a slot.
RE_WHEN = {
    "en": re.compile(r"\b(?:this|next)\s+week\b|\btomorrow\b", re.IGNORECASE),
    "es": re.compile(r"\besta\s+semana\b|\bla\s+(?:pr[oó]xima|otra)\s+semana\b", re.IGNORECASE),
}
RE_MEET_VERB = {
    "en": re.compile(
        r"\b(?:talk|chat|speak|meet|connect|call|free|available|catch\s+up)\b", re.IGNORECASE
    ),
    "es": re.compile(
        r"\b(?:hablar|hablamos|llamar|te\s+llamo|reunir\w*|conversar|charlar|libre|disponible)\b",
        re.IGNORECASE,
    ),
}

# Spain's Spanish in a Latin American campaign: vosotros forms and words of Spain only.
RE_SPAIN_SPANISH = re.compile(
    r"\bvosotr[oa]s\b|\bvuestr[oa]s?\b|\bos\b|\bsois\b|\b\w+(?:áis|éis)\b"
    r"|\bhosteler[ií]a\b|\bgestor[ií]as?\b|\basesor[ií]as?\b|\bordenador\w*",
    re.IGNORECASE,
)


def subject_problems(subject: str) -> list[str]:
    """1 to 4 words without its "Re: ", and no numbers: it must look like an internal email."""
    subject = RE_SUBJECT_PREFIX.sub("", subject).strip()
    problems = []
    if len(subject.split()) > SUBJECT_MAX_WORDS:
        problems.append("subject_over_4_words")
    if RE_DIGIT.search(subject):
        problems.append("subject_number")
    return problems


def opening_problems(body: str) -> list[str]:
    """The first line is about them: never "I", "My name is", "I hope", "Soy Ana", "Espero"."""
    return ["forbidden_opening"] if RE_FORBIDDEN_OPENING.search(body) else []


def wording_problems(parts: Sequence[str], language: str) -> list[str]:
    """Buzzwords, generic ROI phrases and invented proof, each with the words that matched."""
    problems: list[str] = []
    for part in parts:
        problems += [f"buzzword:{m.group(0)}" for m in RE_BUZZWORDS[language].finditer(part)]
        problems += [f"generic_roi:{m.group(0)}" for m in RE_GENERIC_ROI[language].finditer(part)]
        if RE_CLAIMS_CLIENTS[language].search(part):
            problems.append("claims_clients")
    return problems


def cta_problems(sentences: Sequence[str], questions: Sequence[str], language: str) -> list[str]:
    """The only question is the last line, and neither it nor the last line asks for time."""
    if not sentences:
        return []
    problems = []
    last = sentences[-1]
    if questions and last not in questions:
        problems.append("cta_not_last")
    if any(_asks_for_time(sentence, language) for sentence in {*questions, last}):
        problems.append("asks_for_time")
    return problems


def _asks_for_time(sentence: str, language: str) -> bool:
    if RE_TIME_ASK[language].search(sentence):
        return True
    return bool(RE_WHEN[language].search(sentence) and RE_MEET_VERB[language].search(sentence))


def length_problems(words: int, step: int) -> list[str]:
    """Never over 100 words; touch 2 at most 50. Step 1's 80 stays in the validator."""
    problems = []
    if words > HARD_MAX_WORDS:
        problems.append("over_100_words")
    if step == TOUCH_2_STEP and words > TOUCH_2_MAX_WORDS:
        problems.append("over_50_words_step_2")
    return problems


def spain_spanish_problems(parts: Sequence[str]) -> list[str]:
    """Neutral Latin American Spanish: "ustedes", never vosotros, no words of Spain only."""
    return [
        f"spain_spanish:{m.group(0)}" for part in parts for m in RE_SPAIN_SPANISH.finditer(part)
    ]

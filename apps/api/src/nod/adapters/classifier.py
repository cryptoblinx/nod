"""What a reply is: fixed keyword rules (dry run) or the language model (`classifier_llm`).

Both read the reply without the mail it quotes: the footer of our own email says
"unsubscribe", and a reply that quotes it is not an opt-out.
"""

import re
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from nod.adapters import quotes
from nod.adapters.calls import CallRecorder
from nod.adapters.classifier_llm import LLMReplyClassifier
from nod.adapters.dsn import DSN_SENDERS
from nod.adapters.llm.factory import build_llm_client
from nod.adapters.mail_reader import IncomingMail
from nod.config import Settings

BOUNCE_SENDERS = DSN_SENDERS
STOP_WORD = "stop"
OPT_OUT_PHRASES = ("unsubscribe", "remove me")
# Asks for a person: a call, someone to talk to, a price. Whole words, so "recall" is not a call.
HUMAN_ASK = re.compile(r"\b(call|talk to|price|pricing)\b")


class ReplyClassifier(Protocol):
    def classify(self, mail: IncomingMail) -> str: ...


def _is_stop(value: str) -> bool:
    return value.strip().strip(".!").strip().lower() == STOP_WORD


class DryRunClassifier:
    """The first rule that matches wins, in the order of how much harm a miss would do."""

    def classify(self, mail: IncomingMail) -> str:
        sender = mail.from_address.strip().lower().partition("@")[0]
        subject = mail.subject.lower()
        text = quotes.strip(mail.text).lower()  # never the mail it quotes
        everything = f"{subject}\n{text}"
        if mail.is_dsn or sender in BOUNCE_SENDERS:
            return "bounce"
        if "do not contact" in everything:
            return "do_not_contact"
        if (
            any(phrase in everything for phrase in OPT_OUT_PHRASES)
            or _is_stop(subject)
            or _is_stop(text)
        ):
            return "unsubscribe"
        if "out of office" in everything:
            return "out_of_office"
        if "not interested" in everything:
            return "not_interested"
        if HUMAN_ASK.search(everything):
            return "wants_human"
        return "interested"


def build_classifier(settings: Settings, session_factory: sessionmaker[Session]) -> ReplyClassifier:
    if settings.reply_classifier == "llm":
        return LLMReplyClassifier(build_llm_client(settings), CallRecorder(session_factory))
    return DryRunClassifier()

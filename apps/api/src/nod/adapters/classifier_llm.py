"""The model classifier: one cheap-tier model call per reply, `uncertain` on anything wrong.

It reads the reply without the mail it quotes (`quotes.strip`), capped at 4 000
characters. A delivery status notification is a `bounce` without any call. Every call leaves an
agent_calls row, a failed one too; a reply it cannot classify is `uncertain`, which stores the mail
and does nothing else. Logs carry the task id, the code and the exception type, never the mail.
"""

import hashlib
import logging
import re

from nod.adapters import quotes
from nod.adapters.calls import CallRecorder
from nod.adapters.llm.base import LLMClient, LLMReply, Tier
from nod.adapters.mail_reader import IncomingMail
from nod.domain.drafting.prompts_classify import LABEL_DEFINITIONS, classify_system_prompt

__all__ = ["LABELS", "LLMReplyClassifier"]

log = logging.getLogger("nod.classifier")

LABELS = tuple(label for label, _ in LABEL_DEFINITIONS)
COMMAND = "classify_reply"
TASK = "classify_reply"
TIER: Tier = "cheap"
UNSURE = "uncertain"
BOUNCE = "bounce"
MAX_TEXT_CHARS = 4000
MAX_SUBJECT_CHARS = 200
MAX_TOKENS = 4000  # the label is short, but thinking is always on and counts
_WRAPPING = re.compile(r"""^[\s"'`.!*_]+|[\s"'`.!*_]+$""")


def _task_id(mail: IncomingMail) -> str:
    return hashlib.sha256(mail.message_id_smtp.encode("utf-8")).hexdigest()[:32]


def _label(answer: str) -> str | None:
    label = _WRAPPING.sub("", answer).lower()
    return label if label in LABELS else None


def _user_message(mail: IncomingMail, text: str) -> str:
    subject = " ".join(mail.subject.split())[:MAX_SUBJECT_CHARS]
    return f"Subject: {subject}\n\n{text[:MAX_TEXT_CHARS]}"


class LLMReplyClassifier:
    def __init__(self, client: LLMClient, recorder: CallRecorder):
        self._client = client
        self._recorder = recorder

    def classify(self, mail: IncomingMail) -> str:
        if mail.is_dsn:
            return BOUNCE
        text = quotes.strip(mail.text)
        if not text and not mail.subject.strip():
            return UNSURE
        task_id = _task_id(mail)
        try:
            reply = self._client.complete(
                tier=TIER,
                system=classify_system_prompt(),
                user=_user_message(mail, text),
                max_tokens=MAX_TOKENS,
                task=TASK,
                task_id=task_id,
            )
        except Exception as exc:  # any model failure: the reply is stored, nothing else happens
            # Only the exception type is logged: its message may carry the provider's output.
            log.warning("classifier call failed task_id=%s error=%s", task_id, type(exc).__name__)
            self._record(getattr(exc, "reply", None), ok=False)
            return UNSURE
        return self._verdict(reply, task_id)

    def _verdict(self, reply: LLMReply, task_id: str) -> str:
        label = _label(reply.text)
        self._record(reply, ok=label is not None)
        if label is None:
            log.warning("classifier answer not a label task_id=%s", task_id)
            return UNSURE
        return label

    def _record(self, reply: LLMReply | None, *, ok: bool) -> None:
        self._recorder.record(command=COMMAND, message_id=None, reply=reply, ok=ok, model=TIER)

"""Who writes the draft: nobody (disabled), a fixed text (dry run) or a language model.

A drafter only returns text. Validation, the footer and storing the draft belong to the caller.
A request with `kind = reply` asks for the agent's answer to a reply: it carries the thread,
and the draft's subject is only a suggestion (the caller keeps the thread's own subject).
"""

import logging
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from nod.adapters.calls import CallRecorder
from nod.adapters.llm.base import LLMClient, LLMError, Tier
from nod.adapters.llm.factory import build_llm_client
from nod.config import Settings
from nod.constants import FIRST_STEP, REPLY
from nod.domain.drafting.prompts import (
    draft_system_prompt,
    draft_user_prompt,
    humanizer_prompt,
)
from nod.domain.drafting.prompts_reply import reply_system_prompt, reply_user_prompt

log = logging.getLogger("nod.drafter")

TASK = "draft_email"
TIER: Tier = "strong"  # writing and humanizing use the operator's strong model
REPLY_TASK = "reply_email"  # the task of an answer to a reply
# Room for the model's thinking: on current models it is always on and counts against max_tokens
# (a strong model); 600 cut every draft before its Subject line.
DRAFT_MAX_TOKENS = 8000
HUMANIZE_MAX_TOKENS = 8000
SUBJECT_PREFIX = "subject:"
QUOTE_CHARS = "\"'“”‘’"


class DrafterDisabled(RuntimeError):
    """No drafter is configured (NOD_DRAFTER=disabled)."""


class DraftFormatError(ValueError):
    """The model did not answer as 'Subject: ...', a blank line and a body."""


@dataclass(frozen=True)
class LeadContext:
    lead_id: UUID
    company: str
    website: str | None
    region: str | None
    signal_title: str | None
    signal_url: str | None
    signal_summary: str | None
    person_hint: str | None
    country: str | None = None
    city: str | None = None
    employees: int | None = None
    campaign: str | None = None  # the key of the campaign the lead belongs to


@dataclass(frozen=True)
class DraftRequest:
    message_id: int
    step_number: int
    campaign_name: str
    language: str
    signature: str
    target_title: str | None
    instructions: str
    contact_name: str | None
    contact_job_title: str | None
    lead: LeadContext
    previous: tuple[tuple[str, str], ...]
    redo_note: str | None
    # For an answer to a reply (`kind = reply`): the thread so far as (author, text) pairs,
    # oldest first. `step_number` is then the assistant's turn number.
    kind: str = "cold"
    thread: tuple[tuple[str, str], ...] = ()
    # The owner's standing notes for this playbook and kind of mail, oldest first.
    lesson_notes: tuple[str, ...] = ()
    # The campaign's own texts about the sender: what they offer, and the only proof the email
    # may use (none when empty). Operator text: it goes into the system prompt, never the JSON.
    offer: str = ""
    proof: str = ""


@dataclass(frozen=True)
class Draft:
    subject: str
    body: str


class Drafter(Protocol):
    def draft(self, request: DraftRequest) -> Draft: ...


def parse_draft(text: str) -> Draft:
    lines = text.strip().splitlines()
    if not lines or not lines[0].lower().startswith(SUBJECT_PREFIX):
        raise DraftFormatError("the draft does not start with a Subject line")
    subject = lines[0][len(SUBJECT_PREFIX) :].strip()
    if not subject:
        raise DraftFormatError("the Subject line is empty")
    if len(lines) < 3 or lines[1].strip():
        raise DraftFormatError("the Subject line is not followed by a blank line")
    body = "\n".join(lines[2:]).strip()
    if not body:
        raise DraftFormatError("the draft has no body")
    return Draft(subject=subject, body=body)


def parse_reply_draft(text: str) -> Draft:
    """An answer: an optional 'Subject:' line, then the body. A missing subject comes back empty."""
    stripped = text.strip()
    lines = stripped.splitlines()
    subject = ""
    if lines and lines[0].lower().startswith(SUBJECT_PREFIX):
        subject = lines[0][len(SUBJECT_PREFIX) :].strip()
        stripped = "\n".join(lines[1:]).strip()
    if not stripped:
        raise DraftFormatError("the answer has no body")
    return Draft(subject=subject, body=stripped)


class DisabledDrafter:
    def draft(self, request: DraftRequest) -> Draft:
        raise DrafterDisabled("no drafter is configured")


class DryRunDrafter:
    """Deterministic text built from the lead's own data; passes validate_email. Costs nothing."""

    def draft(self, request: DraftRequest) -> Draft:
        lead = request.lead
        if request.kind == REPLY:
            body = (
                f"Thanks for getting back to me. Happy to say more about how this would work "
                f"for {lead.company}. Which part of the work would you like to look at first?"
            )
            return Draft(subject="", body=body)
        seat = f"the {lead.signal_title} seat" if lead.signal_title else "the open seat"
        # The guide's order: observation, problem, what the offer does, the interest CTA.
        # The company name keeps each close its own: the validator refuses a close used today.
        if request.step_number == FIRST_STEP:
            body = (
                f"Hi {request.contact_name or 'there'}, {lead.company} has {seat} open. "
                "That usually means the work waits on one desk until Friday afternoon, and "
                "someone finishes it by hand. I take that kind of repeat work off a desk, "
                f"and I can show it working on a week of {lead.company} work. "
                f"Worth a look?\n\n{request.signature}"
            )
            return Draft(subject=DRY_RUN_SUBJECT, body=body)
        angle, question = _DRY_RUN_FOLLOW_UPS[min(request.step_number, max(_DRY_RUN_FOLLOW_UPS))]
        body = (
            f"One more thought on {seat} at {lead.company}. When a seat sits empty, the work "
            f"lands on whoever is closest to it. {angle.format(company=lead.company)} {question}"
            f"\n\n{request.signature}"
        )
        return Draft(subject=f"Re: {DRY_RUN_SUBJECT}", body=body)


DRY_RUN_SUBJECT = "your open seat"  # 1 to 4 words and no numbers, whatever the opening's title
# Each dry-run follow-up brings its own angle and question: the guide refuses a thread that repeats.
_DRY_RUN_FOLLOW_UPS = {
    2: (
        "The first pass on it at {company} can be done for them, so they only check.",
        "Would that help?",
    ),
    3: ("I can show it working on one week of {company} work, names taken out.", "Worth a try?"),
    4: ("If the timing is wrong at {company}, that is fine.", "Should I leave it here for now?"),
}


class LLMDrafter:
    """Two model passes: write the draft, then humanize its body. Each pass leaves a cost row."""

    def __init__(self, client: LLMClient, recorder: CallRecorder) -> None:
        self._client = client
        self._recorder = recorder

    def draft(self, request: DraftRequest) -> Draft:
        if request.kind == REPLY:
            first = self._pass(
                request,
                command="write_draft",
                system=reply_system_prompt(request),
                user=reply_user_prompt(request),
                max_tokens=DRAFT_MAX_TOKENS,
            )
            parsed = parse_reply_draft(first)
        else:
            first = self._pass(
                request,
                command="write_draft",
                system=draft_system_prompt(request),
                user=draft_user_prompt(request),
                max_tokens=DRAFT_MAX_TOKENS,
            )
            parsed = parse_draft(first)
        second = self._pass(
            request,
            command="humanize",
            system=humanizer_prompt(),
            user=parsed.body,
            max_tokens=HUMANIZE_MAX_TOKENS,
        )
        body = second.strip().strip(QUOTE_CHARS).strip()
        if not body:
            raise DraftFormatError("the humanizer returned an empty body")
        return Draft(subject=parsed.subject, body=body)

    def _pass(
        self, request: DraftRequest, *, command: str, system: str, user: str, max_tokens: int
    ) -> str:
        try:
            reply = self._client.complete(
                tier=TIER,
                system=system,
                user=user,
                max_tokens=max_tokens,
                task=REPLY_TASK if request.kind == REPLY else TASK,
                task_id=str(request.message_id),
            )
        except LLMError as exc:
            # Only the exception type is logged: its message may carry provider output.
            log.warning(
                "model call failed command=%s message_id=%d error=%s",
                command,
                request.message_id,
                type(exc).__name__,
            )
            self._recorder.record(
                command=command,
                message_id=request.message_id,
                reply=exc.reply,  # a billed, unusable answer keeps its tokens and cost
                ok=False,
                model=TIER,
            )
            raise
        self._recorder.record(
            command=command,
            message_id=request.message_id,
            reply=reply,
            ok=True,
            model=TIER,
        )
        return reply.text


def build_drafter(settings: Settings, session_factory: sessionmaker[Session]) -> Drafter:
    if settings.drafter == "dry_run":
        return DryRunDrafter()
    if settings.drafter == "llm":
        return LLMDrafter(build_llm_client(settings), CallRecorder(session_factory))
    return DisabledDrafter()

"""The recorder: one agent_calls row per model call, failed or not."""

import logging
from decimal import Decimal

from sqlalchemy.orm import Session, sessionmaker

from nod.adapters.llm.base import LLMReply
from nod.db.models.agent_calls import AgentCall

log = logging.getLogger("nod.llm")


class CallRecorder:
    """Writes the agent_calls row in its own session and commits it.

    The caller's transaction may roll back (a draft that is undone); the cost was spent anyway.
    """

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def record(
        self,
        *,
        command: str,
        message_id: int | None,
        reply: LLMReply | None,
        ok: bool,
        model: str,
        cost_usd: Decimal | None = None,
    ) -> None:
        """One row per call. `cost_usd` is for a call with no model reply (an email check).

        A reply's own cost may be None (no price known): the row keeps NULL, never 0. A call that
        failed before any reply cost nothing we know of, so it is 0 unless a cost is given.
        """
        cost = reply.cost_usd if reply else (cost_usd if cost_usd is not None else Decimal(0))
        with self._session_factory() as session:
            session.add(
                AgentCall(
                    model=(reply.model if reply and reply.model else model)[:200],
                    command=command,
                    message_id=message_id,
                    tokens_in=reply.input_tokens if reply else 0,
                    tokens_out=reply.output_tokens if reply else 0,
                    cost_usd=cost,
                    ok=ok,
                )
            )
            session.commit()
        log.info("agent call recorded command=%s message_id=%s ok=%s", command, message_id, ok)

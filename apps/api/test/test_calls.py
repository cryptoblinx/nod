from decimal import Decimal

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from nod.adapters.calls import CallRecorder
from nod.adapters.llm.base import LLMReply
from nod.db.engine import make_session_factory
from nod.db.models.agent_calls import AgentCall


def test_the_recorder_writes_the_row_in_its_own_session(db: Session, engine: Engine) -> None:
    recorder = CallRecorder(make_session_factory(engine))
    reply = LLMReply("t", "claude-x", 12, 34, Decimal("0.0123"))
    recorder.record(command="humanize", message_id=7, reply=reply, ok=True, model="strong")
    row = db.scalars(select(AgentCall)).one()
    assert (row.command, row.message_id, row.tokens_in, row.tokens_out) == ("humanize", 7, 12, 34)
    assert (row.model, row.cost_usd, row.ok) == ("claude-x", Decimal("0.0123"), True)


def test_the_recorder_writes_a_failed_call_with_zero_cost(db: Session, engine: Engine) -> None:
    recorder = CallRecorder(make_session_factory(engine))
    recorder.record(command="write_draft", message_id=7, reply=None, ok=False, model="strong")
    row = db.scalars(select(AgentCall)).one()
    assert (row.ok, row.cost_usd, row.tokens_in, row.tokens_out) == (False, 0, 0, 0)
    assert row.model == "strong"


def test_a_reply_with_unknown_cost_leaves_the_cost_null(db: Session, engine: Engine) -> None:
    recorder = CallRecorder(make_session_factory(engine))
    reply = LLMReply("t", "local-model", 0, 0, None)
    recorder.record(command="write_draft", message_id=7, reply=reply, ok=True, model="strong")
    row = db.scalars(select(AgentCall)).one()
    assert (row.cost_usd, row.tokens_in, row.tokens_out) == (None, 0, 0)

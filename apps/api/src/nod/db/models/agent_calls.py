from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Integer,
    Numeric,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from nod.db.base import Base
from nod.db.models.checks import one_of

COMMANDS = (
    "write_draft",
    "humanize",
    "classify_reply",
    "verify",
    "extract_person",
)


class AgentCall(Base):
    __tablename__ = "agent_calls"
    __table_args__ = (
        CheckConstraint(one_of("command", COMMANDS), name="command_value"),
        CheckConstraint(
            "tokens_in >= 0 AND tokens_out >= 0 AND cost_usd >= 0",
            name="usage_non_negative",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    model: Mapped[str] = mapped_column(String(200))
    command: Mapped[str] = mapped_column(String(24))
    # No foreign key on purpose: the row outlives a draft that was undone.
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    tokens_in: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    tokens_out: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    # NULL is unknown (the provider reported no cost and no price is configured), never 0.
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    ok: Mapped[bool] = mapped_column(Boolean)

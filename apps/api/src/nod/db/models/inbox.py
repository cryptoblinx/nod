from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from nod.db.base import Base
from nod.db.models.checks import one_of

CLASSIFICATIONS = (
    "interested",
    "not_interested",
    "unsubscribe",
    "do_not_contact",
    "out_of_office",
    "bounce",
    "wants_human",
    "uncertain",
)
# Who dealt with a reply that needed an answer.
HANDLED_BY = ("owner", "agent", "manual")
OUTCOME_KINDS = ("reply", "meeting", "diagnostic_sold", "not_interested", "unsubscribe")
MAX_REPLY_CHARS = 5000


class Reply(Base):
    __tablename__ = "replies"
    __table_args__ = (
        CheckConstraint(
            one_of("classification", CLASSIFICATIONS, nullable=True), name="classification_value"
        ),
        CheckConstraint(f"char_length(body) <= {MAX_REPLY_CHARS}", name="body_length"),
        CheckConstraint(one_of("handled_by", HANDLED_BY, nullable=True), name="handled_by_value"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # Null when the reply could not be matched to one of our messages or contacts.
    message_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id"), index=True)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("contacts.id"), index=True)
    message_id_smtp: Mapped[str] = mapped_column(String(255), unique=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    classification: Mapped[str | None] = mapped_column(String(24))
    body: Mapped[str] = mapped_column(Text)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handled_by: Mapped[str | None] = mapped_column(String(8))


class Outcome(Base):
    __tablename__ = "outcomes"
    __table_args__ = (
        CheckConstraint(one_of("kind", OUTCOME_KINDS), name="kind_value"),
        CheckConstraint("amount IS NULL OR amount >= 0", name="amount_non_negative"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    occurred_on: Mapped[date] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    actor: Mapped[str] = mapped_column(String(80))

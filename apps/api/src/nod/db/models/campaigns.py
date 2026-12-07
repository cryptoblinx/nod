from datetime import datetime, time

from sqlalchemy import (
    ARRAY,
    CHAR,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from nod.db.base import Base
from nod.db.models.checks import one_of

CAMPAIGN_STATUSES = ("active", "paused")
LANGUAGES = ("en", "es")
VARIANTS = ("A", "B", "C")


class Campaign(Base):
    __tablename__ = "campaigns"
    __table_args__ = (
        CheckConstraint("window_start < window_end", name="window_order"),
        CheckConstraint("daily_limit > 0", name="daily_limit_positive"),
        CheckConstraint(one_of("language", LANGUAGES), name="language_value"),
        CheckConstraint(one_of("status", CAMPAIGN_STATUSES), name="status_value"),
        # Unique regardless of case: "Accountants" and "accountants" are one campaign.
        Index("uq_campaigns_name", func.lower(text("name")), unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # What the owner calls the campaign.
    name: Mapped[str] = mapped_column(Text)
    playbook: Mapped[str] = mapped_column(Text)
    segment: Mapped[str | None] = mapped_column(String(32))
    mailbox_id: Mapped[int] = mapped_column(ForeignKey("mailboxes.id"))
    window_start: Mapped[time] = mapped_column(Time, server_default="08:00")
    window_end: Mapped[time] = mapped_column(Time, server_default="17:00")
    # ISO weekdays: 1 = Monday ... 7 = Sunday.
    weekdays: Mapped[list[int]] = mapped_column(
        ARRAY(SmallInteger), server_default=text("'{1,2,3,4,5}'")
    )
    default_timezone: Mapped[str] = mapped_column(Text, server_default="UTC")
    daily_limit: Mapped[int] = mapped_column(Integer, server_default=text("25"))
    target_title: Mapped[str | None] = mapped_column(Text)
    signature: Mapped[str | None] = mapped_column(Text)
    # What the sender offers, and the only proof an email may use: the operator's own words,
    # given to the drafter. Without an offer nothing is drafted for the campaign.
    offer: Mapped[str | None] = mapped_column(Text)
    proof: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str] = mapped_column(CHAR(2), server_default="en")
    diagnostic_script_ready: Mapped[bool] = mapped_column(Boolean, server_default=false())
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Sequence(Base):
    __tablename__ = "sequences"

    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), unique=True)
    name: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SequenceStep(Base):
    __tablename__ = "sequence_steps"
    __table_args__ = (
        UniqueConstraint("sequence_id", "step", "variant"),
        CheckConstraint("step BETWEEN 1 AND 5", name="step_range"),
        CheckConstraint(one_of("variant", VARIANTS), name="variant_value"),
        CheckConstraint("wait_days >= 0", name="wait_non_negative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    sequence_id: Mapped[int] = mapped_column(ForeignKey("sequences.id"))
    step: Mapped[int] = mapped_column(SmallInteger)
    variant: Mapped[str] = mapped_column(CHAR(1))
    wait_days: Mapped[int] = mapped_column(Integer)
    instructions: Mapped[str] = mapped_column(Text)

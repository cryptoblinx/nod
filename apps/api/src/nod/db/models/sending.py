from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from nod.db.base import Base
from nod.db.models.checks import one_of

READ_STATUSES = ("ok", "paused", "error", "not_connected")
SEND_STATUSES = ("ok", "paused", "error")
SEND_MODES = ("disabled", "dry_run", "live")
SUPPRESSION_KINDS = ("email", "domain")
SUPPRESSION_REASONS = (
    "unsubscribed",
    "hard_bounce",
    "do_not_contact",
    "customer",
    "manual",
    "spam_complaint",
)


class Mailbox(Base):
    __tablename__ = "mailboxes"
    __table_args__ = (
        CheckConstraint("address = lower(btrim(address))", name="address_normalized"),
        CheckConstraint(one_of("read_status", READ_STATUSES), name="read_status_value"),
        CheckConstraint(one_of("send_status", SEND_STATUSES), name="send_status_value"),
        CheckConstraint(one_of("send_mode", SEND_MODES), name="send_mode_value"),
        # domain.scheduling.MAILBOX_MAX_DAILY: a daily limit is a ceiling in code.
        CheckConstraint("daily_limit BETWEEN 1 AND 30", name="daily_limit_range"),
        CheckConstraint("spacing_minutes >= 0", name="spacing_non_negative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    address: Mapped[str] = mapped_column(String(320), unique=True)
    display_name: Mapped[str] = mapped_column(Text)
    domain: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    timezone: Mapped[str] = mapped_column(Text, server_default="UTC")
    read_status: Mapped[str] = mapped_column(String(16), server_default="not_connected")
    send_status: Mapped[str] = mapped_column(String(16), server_default="ok")
    send_mode: Mapped[str] = mapped_column(String(16), server_default="disabled")
    daily_limit: Mapped[int] = mapped_column(Integer, server_default=text("30"))
    ramp_start: Mapped[date | None] = mapped_column(Date)
    spacing_minutes: Mapped[int] = mapped_column(Integer, server_default=text("5"))
    pause_reason: Mapped[str | None] = mapped_column(Text)
    # When the mailbox left `ok`; kept while it stays paused, cleared by a resume. The panel keys
    # its card on it, so it must not move with the writes a live mailbox gets (cursors).
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consecutive_send_errors: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    # Where the mail reader stopped in this mailbox (a provider cursor, opaque to us).
    read_cursor: Mapped[str | None] = mapped_column(Text)
    # When `read_cursor` was last written: how far back a reader that loses its place must read.
    read_cursor_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Where the reader stopped in the sent folder (what the owner answers by hand), likewise opaque.
    sent_cursor: Mapped[str | None] = mapped_column(Text)
    resumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SendCounter(Base):
    """Messages sent from a mailbox on one local day; the daily limit reads it."""

    __tablename__ = "send_counters"
    __table_args__ = (CheckConstraint("sent >= 0", name="sent_non_negative"),)

    mailbox_id: Mapped[int] = mapped_column(ForeignKey("mailboxes.id"), primary_key=True)
    local_date: Mapped[date] = mapped_column(Date, primary_key=True)
    sent: Mapped[int] = mapped_column(Integer, server_default=text("0"))


class Suppression(Base):
    __tablename__ = "suppression"
    __table_args__ = (
        UniqueConstraint("kind", "value"),
        CheckConstraint(one_of("kind", SUPPRESSION_KINDS), name="kind_value"),
        CheckConstraint("value = lower(btrim(value))", name="value_normalized"),
        CheckConstraint(one_of("reason", SUPPRESSION_REASONS), name="reason_value"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    value: Mapped[str] = mapped_column(String(320))
    reason: Mapped[str] = mapped_column(String(24))
    source: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

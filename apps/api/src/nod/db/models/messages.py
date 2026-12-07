from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from nod.db.base import Base
from nod.db.models.checks import one_of

MESSAGE_STATUSES = (
    "draft",
    "in_review",
    "approved",
    "scheduled",
    "sending",
    "sent",
    "bounced",
    "discarded",
    "uncertain",
)
APPROVERS = ("owner", "auto")
# A cold email we start, or the answer to a reply a person sent us.
MESSAGE_KINDS = ("cold", "reply")


class Footer(Base):
    """One immutable version of the commercial footer; a change is a new row, never an update."""

    __tablename__ = "footers"
    __table_args__ = (
        CheckConstraint("btrim(postal_address) <> ''", name="address_present"),
        CheckConstraint("body LIKE '%{unsubscribe_url}%'", name="has_unsubscribe_placeholder"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, unique=True)
    company: Mapped[str] = mapped_column(Text)
    postal_address: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(one_of("status", MESSAGE_STATUSES), name="status_value"),
        CheckConstraint(one_of("approved_by", APPROVERS, nullable=True), name="approved_by_value"),
        CheckConstraint("step_number BETWEEN 1 AND 5", name="step_number_range"),
        CheckConstraint(one_of("kind", MESSAGE_KINDS), name="kind_value"),
        # A cold email follows a sequence step; an answer to a reply belongs to no sequence.
        CheckConstraint("(kind = 'cold') = (step_id IS NOT NULL)", name="step_matches_kind"),
        CheckConstraint(
            "status NOT IN ('approved', 'scheduled', 'sending', 'sent', 'uncertain', "
            "'bounced') OR (approved_by IS NOT NULL AND approved_at IS NOT NULL "
            "AND approved_hash IS NOT NULL AND approved_hash = content_hash "
            "AND message_id_smtp IS NOT NULL)",
            name="approval_complete",
        ),
        CheckConstraint(
            "approved_by IS DISTINCT FROM 'auto' OR NOT corrected", name="auto_never_corrected"
        ),
        CheckConstraint("status <> 'sent' OR sent_at IS NOT NULL", name="sent_has_ts"),
        CheckConstraint(
            "status <> 'scheduled' OR scheduled_for IS NOT NULL", name="scheduled_has_time"
        ),
        Index(
            "uq_messages_contact_step_live",
            "contact_id",
            "step_number",
            unique=True,
            postgresql_where=text("status <> 'discarded' AND kind = 'cold'"),
        ),
        # For an answer, `step_number` is the agent's turn number in the thread (1, 2).
        Index(
            "uq_messages_contact_reply_live",
            "contact_id",
            "step_number",
            unique=True,
            postgresql_where=text("status <> 'discarded' AND kind = 'reply'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id"))
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), index=True)
    step_id: Mapped[int | None] = mapped_column(ForeignKey("sequence_steps.id"), index=True)
    step_number: Mapped[int] = mapped_column(SmallInteger)
    kind: Mapped[str] = mapped_column(String(16), server_default="cold")
    # Read on every claim and every schedule.
    mailbox_id: Mapped[int] = mapped_column(ForeignKey("mailboxes.id"), index=True)
    subject: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    footer_version: Mapped[int] = mapped_column(ForeignKey("footers.version"))
    content_hash: Mapped[str] = mapped_column(CHAR(64))
    approved_hash: Mapped[str | None] = mapped_column(CHAR(64))
    status: Mapped[str] = mapped_column(String(16))
    problems: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    redo_note: Mapped[str | None] = mapped_column(Text)
    expires_on: Mapped[date | None] = mapped_column(Date)
    approved_by: Mapped[str | None] = mapped_column(String(8))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    corrected: Mapped[bool] = mapped_column(Boolean, server_default=false())
    sample: Mapped[bool] = mapped_column(Boolean, server_default=false())
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # OUR Message-ID, minted before the send and kept for the whole life of the message.
    message_id_smtp: Mapped[str | None] = mapped_column(String(255), unique=True)
    # The id the mail provider reports for the sent message (not ours, not unique).
    provider_id: Mapped[str | None] = mapped_column(String(255))
    thread_id: Mapped[str | None] = mapped_column(String(255))
    in_reply_to: Mapped[str | None] = mapped_column(String(255))
    reason: Mapped[str | None] = mapped_column(String(64))
    draft_attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

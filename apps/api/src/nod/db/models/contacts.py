from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from nod.db.base import Base
from nod.db.models.checks import one_of

JOB_LEVELS = ("business_owner", "coo", "director", "manager")
SOURCES = ("apollo", "web", "manual", "dry_run")
CONTACT_STATUSES = ("awaiting_person", "ready", "rejected", "risky")
# How far the address was checked: nothing yet, a verdict from the verifier, or no verdict.
VERIFICATIONS = ("unverified", "deliverable", "undeliverable", "accept_all", "unknown")


class Contact(Base):
    __tablename__ = "contacts"
    __table_args__ = (
        CheckConstraint("country ~ '^[A-Z]{2}$'", name="country_format"),
        CheckConstraint("legal_basis = 'can_spam_opt_out'", name="legal_basis_value"),
        CheckConstraint("email IS NULL OR email = lower(btrim(email))", name="email_normalized"),
        CheckConstraint(one_of("job_level", JOB_LEVELS, nullable=True), name="job_level_value"),
        CheckConstraint(one_of("source", SOURCES, nullable=True), name="source_value"),
        CheckConstraint(one_of("status", CONTACT_STATUSES), name="status_value"),
        CheckConstraint(one_of("verification", VERIFICATIONS), name="verification_value"),
        CheckConstraint(
            "status <> 'ready' OR (email IS NOT NULL AND source IS NOT NULL AND "
            "((source = 'manual' AND btrim(coalesce(source_detail, '')) <> '') "
            "OR (source <> 'manual' AND verification IN ('deliverable', 'accept_all'))))",
            name="ready_has_source",
        ),
        Index(
            "uq_contacts_lead_pending",
            "lead_id",
            unique=True,
            postgresql_where=text("status = 'awaiting_person'"),
        ),
        Index(
            "uq_contacts_email",
            "email",
            unique=True,
            postgresql_where=text("email IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    lead_id: Mapped[UUID] = mapped_column(ForeignKey("leads.id"), index=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), index=True)
    name: Mapped[str | None] = mapped_column(Text)
    job_title: Mapped[str | None] = mapped_column(Text)
    job_level: Mapped[str | None] = mapped_column(String(16))
    email: Mapped[str | None] = mapped_column(String(320))
    email_verified: Mapped[bool] = mapped_column(Boolean, server_default=false())
    linkedin_url: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(String(16))
    source_detail: Mapped[str | None] = mapped_column(Text)
    legal_basis: Mapped[str] = mapped_column(String(32), server_default="can_spam_opt_out")
    country: Mapped[str] = mapped_column(CHAR(2))
    us_state: Mapped[str | None] = mapped_column(CHAR(2))
    status: Mapped[str] = mapped_column(String(24))
    rejection_reason: Mapped[str | None] = mapped_column(String(32))
    unsubscribe_token: Mapped[str] = mapped_column(String(64), unique=True)
    variant: Mapped[str | None] = mapped_column(CHAR(1))
    sequence_stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stop_reason: Mapped[str | None] = mapped_column(String(32))
    verification: Mapped[str] = mapped_column(String(24), server_default="unverified")
    # How many times a provider candidate was checked for this contact and did not make it ready.
    search_attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    # From this moment the agent never writes in this contact's thread again.
    agent_stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

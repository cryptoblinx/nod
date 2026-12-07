from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CHAR,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from nod.db.base import Base
from nod.db.models.checks import one_of

LEAD_STATUSES = ("qualified", "contacted", "replied", "meeting", "discarded")
LEAD_ORIGINS = ("import", "test")


class Lead(Base):
    """A company nod writes to. It carries its one signal (the reason to write) inline."""

    __tablename__ = "leads"
    __table_args__ = (
        CheckConstraint(one_of("status", LEAD_STATUSES), name="status_value"),
        CheckConstraint(one_of("origin", LEAD_ORIGINS), name="origin_value"),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), index=True)
    company: Mapped[str] = mapped_column(Text)
    website: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str] = mapped_column(CHAR(2), server_default="US")
    # The US state code in the United States; anywhere else, the region as the sheet wrote it.
    region: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(Text)
    employees: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, server_default="qualified")
    status_reason: Mapped[str | None] = mapped_column(Text)
    signal_title: Mapped[str | None] = mapped_column(Text)
    signal_url: Mapped[str | None] = mapped_column(Text)
    signal_summary: Mapped[str | None] = mapped_column(Text)
    person_hint: Mapped[str | None] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(Text)
    dedupe_key: Mapped[str] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

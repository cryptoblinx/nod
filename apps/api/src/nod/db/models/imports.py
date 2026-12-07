"""Sheets of leads that the owner uploads from the panel, and their rows.

Saving a sheet creates nod's own leads (`leads`); each row keeps the id of the lead it made, or of
the lead that already existed for its company.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from nod.db.base import Base

MAX_FILENAME = 200


class LeadImport(Base):
    """One uploaded sheet."""

    __tablename__ = "lead_imports"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # The nod campaign the rows' leads belong to.
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), index=True)
    filename: Mapped[str] = mapped_column(String(MAX_FILENAME))
    sheet_rows: Mapped[int] = mapped_column(Integer)
    saved_rows: Mapped[int] = mapped_column(Integer)
    created_by: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LeadImportRow(Base):
    """A row that passed the preview: a company with a job posting, maybe with a person."""

    __tablename__ = "lead_import_rows"
    __table_args__ = (
        CheckConstraint("country ~ '^[A-Z]{2}$'", name="country_format"),
        CheckConstraint("us_state IS NULL OR us_state ~ '^[A-Z]{2}$'", name="us_state_format"),
        CheckConstraint("link ~ '^https?://'", name="link_http"),
        CheckConstraint("email IS NULL OR email = lower(btrim(email))", name="email_normalized"),
        CheckConstraint("email IS NULL OR person IS NOT NULL", name="email_has_person"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    import_id: Mapped[int] = mapped_column(ForeignKey("lead_imports.id"), index=True)
    sheet_row: Mapped[int] = mapped_column(Integer)
    company: Mapped[str] = mapped_column(Text)
    country: Mapped[str] = mapped_column(CHAR(2), server_default="US")
    # The state of a row in the United States; a row anywhere else has none.
    us_state: Mapped[str | None] = mapped_column(CHAR(2))
    reason: Mapped[str] = mapped_column(Text)
    # One posting is imported once, whatever sheet it comes in.
    link: Mapped[str] = mapped_column(Text, unique=True)
    posting_title: Mapped[str | None] = mapped_column(Text)
    website: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(Text)
    person: Mapped[str | None] = mapped_column(Text)
    job_title: Mapped[str | None] = mapped_column(Text)
    email: Mapped[str | None] = mapped_column(String(320))
    # The contact made from person and email once nod took the lead, or why it was not made.
    contact_id: Mapped[int | None] = mapped_column(BigInteger)
    contact_result: Mapped[str | None] = mapped_column(String(32))
    # The lead this row made, or the one that already existed for its company.
    lead_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("leads.id"), index=True
    )

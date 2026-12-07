from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Integer, String, false, func, text
from sqlalchemy.orm import Mapped, mapped_column

from nod.db.base import Base
from nod.db.models.checks import one_of

ACTIONS = ("send_email", "classify_reply", "reply_email")
LEVELS = ("with_approval", "autonomous")


class Autonomy(Base):
    """One row per change of an action's autonomy level; the current one has the highest id."""

    __tablename__ = "autonomy"
    __table_args__ = (
        CheckConstraint(one_of("action", ACTIONS), name="action_value"),
        CheckConstraint(one_of("level", LEVELS), name="level_value"),
        CheckConstraint("clean_approvals >= 0", name="clean_approvals_non_negative"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    action: Mapped[str] = mapped_column(String(24))
    level: Mapped[str] = mapped_column(String(16))
    clean_approvals: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    proposed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the owner put the `autonomous` proposal off ("later"); the engine stays quiet for 7 days.
    proposal_snoozed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    frozen: Mapped[bool] = mapped_column(Boolean, server_default=false())
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    change_reason: Mapped[str] = mapped_column(String(32))
    changed_by: Mapped[str] = mapped_column(String(80))

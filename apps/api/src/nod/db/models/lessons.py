from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from nod.db.base import Base
from nod.db.models.checks import one_of

LESSON_KINDS = ("cold", "reply")
LESSON_SOURCES = ("redo", "reject", "manual")
MAX_LESSON_CHARS = 300


class Lesson(Base):
    """A note from the owner's redo or reject that the drafters read before writing the next mail.

    One short instruction per row, per playbook and kind of mail. `message_id` names the message it
    came from, if any, without a foreign key: the lesson outlives the draft.
    """

    __tablename__ = "lessons"
    __table_args__ = (
        UniqueConstraint("playbook", "kind", "body"),
        CheckConstraint(one_of("kind", LESSON_KINDS), name="kind_value"),
        CheckConstraint(one_of("source", LESSON_SOURCES), name="source_value"),
        CheckConstraint(f"char_length(body) BETWEEN 1 AND {MAX_LESSON_CHARS}", name="body_length"),
        Index(
            "ix_lessons_active", "playbook", "kind", "created_at", postgresql_where=text("active")
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    playbook: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(16))
    body: Mapped[str] = mapped_column(Text)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[str] = mapped_column(String(80))

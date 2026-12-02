"""Travel-owned grants for the isolated read-only answer context source."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from personal_travel.db.base import Base
from personal_travel.models.common import UUIDPrimaryKeyMixin


class AnswerContextGrant(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "answer_context_grants"
    __table_args__ = (CheckConstraint("version >= 1", name="version_positive"),)

    owner_id: Mapped[str] = mapped_column(String(128), index=True)
    trip_id: Mapped[UUID] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    registration: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    include_dates: Mapped[bool] = mapped_column(Boolean)
    version: Mapped[int] = mapped_column(Integer, default=1)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)

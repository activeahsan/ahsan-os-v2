"""Content-free HealthKit sample identities and validated numerical observations."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import String, Integer, Float, DateTime, UniqueConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from .database import Base


class HealthObservation(Base):
    __tablename__ = 'health_observations'
    __table_args__ = (UniqueConstraint('user_id', 'sample_id', name='uq_health_owner_sample'),)
    observation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    origin_event_id: Mapped[str | None] = mapped_column(ForeignKey('events.event_id'))
    event_id: Mapped[str | None] = mapped_column(ForeignKey('events.event_id'))
    sample_id: Mapped[str] = mapped_column(String(64), nullable=False)
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source_key: Mapped[str | None] = mapped_column(String(64))
    source_label: Mapped[str | None] = mapped_column(String(32))
    category: Mapped[int | None] = mapped_column(Integer)
    value: Mapped[float | None] = mapped_column(Float)
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

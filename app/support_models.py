"""Persistent audit of successful support operations (SR-08)."""
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column
from app.models import Base


class SupportAudit(Base):
    __tablename__ = 'support_audit'
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey('accounts.id'), index=True)
    action: Mapped[str] = mapped_column(String(24))
    job_id: Mapped[UUID | None] = mapped_column(ForeignKey('jobs.id'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

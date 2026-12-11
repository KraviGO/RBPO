from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class Order(Base):
    __tablename__ = "billing_orders"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), index=True)
    plan: Mapped[str] = mapped_column(String(12))
    amount: Mapped[int]
    currency: Mapped[str] = mapped_column(String(3))
    period_days: Mapped[int]
    provider_session_id: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(12), default="created")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (CheckConstraint("status IN ('created', 'paid')", name="ck_order_status"),)


class PaymentEvent(Base):
    __tablename__ = "billing_payment_events"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    order_id: Mapped[UUID | None] = mapped_column(ForeignKey("billing_orders.id"))
    result: Mapped[str] = mapped_column(String(12))
    reason: Mapped[str | None] = mapped_column(String(32))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (CheckConstraint("result IN ('accepted', 'rejected')", name="ck_event_result"),)


class MinuteAccount(Base):
    __tablename__ = "minute_accounts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    period: Mapped[str] = mapped_column(String(7))
    reserved: Mapped[int] = mapped_column(default=0)
    spent: Mapped[int] = mapped_column(default=0)

    __table_args__ = (
        UniqueConstraint("owner_id", "period", name="uq_minute_account_period"),
        CheckConstraint("reserved >= 0 AND spent >= 0", name="ck_minutes_non_negative"),
    )


class MinuteReservation(Base):
    __tablename__ = "minute_reservations"

    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    period: Mapped[str] = mapped_column(String(7))
    minutes: Mapped[int]
    state: Mapped[str] = mapped_column(String(12), default="open")

    __table_args__ = (CheckConstraint("state IN ('open', 'spent', 'returned')", name="ck_reservation_state"),)

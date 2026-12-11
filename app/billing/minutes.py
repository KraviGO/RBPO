import math
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.billing.models import MinuteAccount, MinuteReservation


def period_of(moment: datetime) -> str:
    return moment.strftime("%Y-%m")


def minutes_for(seconds: float) -> int:
    return max(math.ceil(seconds / 60), 1)


def reserve(db: Session, *, owner_id: UUID, job_id: UUID, seconds: float, monthly_limit: int, moment: datetime) -> int:
    need = minutes_for(seconds)
    period = period_of(moment)
    db.execute(
        insert(MinuteAccount)
        .values(owner_id=owner_id, period=period, reserved=0, spent=0)
        .on_conflict_do_nothing(constraint="uq_minute_account_period")
    )
    reserved = db.execute(
        update(MinuteAccount)
        .where(
            MinuteAccount.owner_id == owner_id,
            MinuteAccount.period == period,
            MinuteAccount.spent + MinuteAccount.reserved + need <= monthly_limit,
        )
        .values(reserved=MinuteAccount.reserved + need)
        .returning(MinuteAccount.id)
    ).first()
    if reserved is None:
        raise HTTPException(403, "minutes_limit_exceeded")
    db.add(MinuteReservation(job_id=job_id, owner_id=owner_id, period=period, minutes=need, state="open"))
    db.flush()
    return need


def settle(db: Session, *, job_id: UUID, success: bool) -> bool:
    closed = db.execute(
        update(MinuteReservation)
        .where(MinuteReservation.job_id == job_id, MinuteReservation.state == "open")
        .values(state="spent" if success else "returned")
        .returning(MinuteReservation.owner_id, MinuteReservation.period, MinuteReservation.minutes)
    ).first()
    if closed is None:
        return False
    db.execute(
        update(MinuteAccount)
        .where(MinuteAccount.owner_id == closed.owner_id, MinuteAccount.period == closed.period)
        .values(
            reserved=MinuteAccount.reserved - closed.minutes,
            spent=MinuteAccount.spent + (closed.minutes if success else 0),
        )
    )
    return True


def balance(db: Session, owner_id: UUID, moment: datetime) -> tuple[int, int]:
    account = db.scalar(
        select(MinuteAccount).where(MinuteAccount.owner_id == owner_id, MinuteAccount.period == period_of(moment))
    )
    return (account.reserved, account.spent) if account else (0, 0)

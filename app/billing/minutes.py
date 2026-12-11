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


def reserve_retry(db: Session, job, upload, workspace) -> bool:
    """Reserve minutes again when support retries a job lost by the worker (SR-08, SR-10, D-03).

    Runs inside the caller's transaction and never commits. The reservation row is keyed
    by job_id, so a retry reopens the reservation the worker returned instead of adding
    a second one. Returns False when the current plan or monthly limit does not allow it.
    """
    from app.access import workspace_plan
    from app.db import now

    plan = workspace_plan(db, workspace)
    if upload.media_type == "video" and not plan.video:
        return False
    if upload.duration_seconds > plan.max_duration_seconds:
        return False
    previous = db.scalar(
        select(MinuteReservation).where(MinuteReservation.job_id == job.id).with_for_update()
    )
    if previous is not None and previous.state != "returned":
        return False
    need = minutes_for(upload.duration_seconds)
    period = period_of(now())
    db.execute(
        insert(MinuteAccount)
        .values(owner_id=workspace.owner_id, period=period, reserved=0, spent=0)
        .on_conflict_do_nothing(constraint="uq_minute_account_period")
    )
    reserved = db.execute(
        update(MinuteAccount)
        .where(
            MinuteAccount.owner_id == workspace.owner_id,
            MinuteAccount.period == period,
            MinuteAccount.spent + MinuteAccount.reserved + need <= plan.monthly_minutes,
        )
        .values(reserved=MinuteAccount.reserved + need)
        .returning(MinuteAccount.id)
    ).first()
    if reserved is None:
        return False
    if previous is None:
        db.add(MinuteReservation(job_id=job.id, owner_id=workspace.owner_id, period=period,
                                 minutes=need, state="open"))
    else:
        previous.owner_id = workspace.owner_id
        previous.period = period
        previous.minutes = need
        previous.state = "open"
    db.flush()
    return True

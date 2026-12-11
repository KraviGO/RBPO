import argparse
from dataclasses import dataclass
from datetime import timedelta
import logging
import time
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.billing.minutes import settle
from app.config import settings
from app.db import engine, now
from app.logging_setup import configure_logging, log_event
from app.models import Job, TranscriptVersion, Upload
from app.storage import object_path
from worker.recognition import RecognitionError, recognize


@dataclass(frozen=True)
class Attempt:
    job_id: UUID
    upload_id: UUID
    token: UUID
    duration_seconds: float


def claim_next(lease_seconds: float) -> Attempt | None:
    with Session(engine()) as db, db.begin():
        current = now()
        lost = db.scalars(
            update(Job)
            .where(Job.status == "processing", Job.lease_until <= current)
            .values(
                status="error", attempt_id=None, lease_until=None,
                error_code="worker_lost", finished_at=current,
            )
            .returning(Job.id)
        ).all()
        for job_id in lost:
            settle(db, job_id=job_id, success=False)
        row = db.execute(
            select(Job, Upload.duration_seconds)
            .join(Upload, Upload.id == Job.upload_id)
            .where(Job.status == "queued")
            .order_by(Job.created_at, Job.id)
            .limit(1)
            .with_for_update(of=Job, skip_locked=True)
        ).one_or_none()
        if row is None:
            return None
        job, seconds = row
        token = uuid4()
        job.status = "processing"
        job.attempt_id = token
        job.lease_until = now() + timedelta(seconds=lease_seconds)
        return Attempt(job.id, job.upload_id, token, seconds)


def finish(attempt: Attempt, *, segments: list[dict] | None = None, error_code: str | None = None) -> bool:
    if (segments is None) == (error_code is None):
        raise ValueError("Provide either recognition segments or an error code.")
    with Session(engine()) as db, db.begin():
        job = db.scalar(select(Job).where(Job.id == attempt.job_id).with_for_update())
        current = now()
        if job is None or job.status != "processing" or job.attempt_id != attempt.token or job.lease_until <= current:
            return False
        if segments is not None:
            db.add(TranscriptVersion(
                job_id=job.id, version=1, author_id=None, created_at=current, segments=segments,
            ))
        job.status = "ready" if segments is not None else "error"
        job.error_code = error_code
        job.finished_at = current
        job.attempt_id = None
        job.lease_until = None
        settle(db, job_id=job.id, success=segments is not None)
    return True


def run_once() -> bool:
    config = settings()
    attempt = claim_next(config.decode_seconds + config.recognition_seconds + 15)
    if attempt is None:
        return False

    path = object_path(config.storage, attempt.upload_id)
    try:
        if not path.is_file():
            raise RecognitionError("source_not_found")
        segments = recognize(path, attempt.duration_seconds, config)
    except RecognitionError as error:
        finish(attempt, error_code=str(error))
    else:
        finish(attempt, segments=segments)
    return True


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description="Process the TranscribAI media queue.")
    parser.add_argument("--once", action="store_true", help="Process at most one job.")
    args = parser.parse_args()
    try:
        if args.once:
            run_once()
            return
        while True:
            if not run_once():
                time.sleep(settings().worker_poll_seconds)
    except KeyboardInterrupt:
        return
    except Exception as error:
        log_event(logging.getLogger("worker.main"), "worker.fatal", logging.ERROR,
                  exc_type=type(error).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()

"""Support retry reserves minutes again through app/billing (SR-08, SR-10; D-01, D-03)."""
import pytest
from argon2 import PasswordHasher
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.billing.minutes import period_of
from app.billing.models import MinuteAccount, MinuteReservation
from app.config import settings
from app.db import engine, now
from app.models import Account, Job, Upload, Workspace
from app.storage import object_path


PASSWORD = "Synthetic-support-password-42"


@pytest.fixture
def retry(client):
    with Session(engine()) as db, db.begin():
        staff = Account(email="retry-support@example.test", is_support=True,
                        password_hash=PasswordHasher().hash(PASSWORD))
        owner = Account(email="retry-owner@example.test", is_support=False)
        db.add_all([staff, owner])
        db.flush()
        workspace = Workspace(owner_id=owner.id, personal=True)
        db.add(workspace)
        db.flush()
        owner_id, workspace_id = owner.id, workspace.id
    login = client.post("/support/login", json={"email": "retry-support@example.test", "password": PASSWORD})
    assert login.status_code == 200
    headers = {"Authorization": "Bearer " + login.json()["access_token"]}

    def lost_job(seconds=120.0, state="returned", spent=0):
        """A job the worker marked worker_lost; its reservation was already returned."""
        period = period_of(now())
        with Session(engine()) as db, db.begin():
            upload = Upload(workspace_id=workspace_id, media_type="audio", size_bytes=100,
                            duration_seconds=seconds)
            db.add(upload)
            db.flush()
            source = object_path(settings().storage, upload.id)
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(b"SOURCE")
            job = Job(upload_id=upload.id, status="error", error_code="worker_lost",
                      created_at=now(), finished_at=now())
            db.add(job)
            db.flush()
            db.add(MinuteAccount(owner_id=owner_id, period=period,
                                 reserved=2 if state == "open" else 0, spent=spent))
            if state is not None:
                db.add(MinuteReservation(job_id=job.id, owner_id=owner_id, period=period,
                                         minutes=2, state=state))
            return job.id

    def snapshot(job_id):
        with Session(engine()) as db:
            account = db.scalar(select(MinuteAccount).where(MinuteAccount.owner_id == owner_id))
            reservation = db.get(MinuteReservation, job_id)
            job = db.get(Job, job_id)
            return (account.reserved, account.spent,
                    reservation.state if reservation else None,
                    reservation.minutes if reservation else None,
                    job.status)

    return client, headers, lost_job, snapshot


def test_retry_reopens_returned_reservation(retry):
    client, headers, lost_job, snapshot = retry
    job_id = lost_job(seconds=150.0)
    response = client.post(f"/support/jobs/{job_id}/retry", headers=headers)
    assert response.status_code == 202
    assert snapshot(job_id) == (3, 0, "open", 3, "queued")


def test_retry_without_previous_reservation_creates_one(retry):
    client, headers, lost_job, snapshot = retry
    job_id = lost_job(seconds=60.0, state=None)
    assert client.post(f"/support/jobs/{job_id}/retry", headers=headers).status_code == 202
    assert snapshot(job_id) == (1, 0, "open", 1, "queued")


@pytest.mark.parametrize("case", ["limit", "open", "spent", "plan"])
def test_retry_denied_without_changes(retry, case):
    client, headers, lost_job, snapshot = retry
    job_id = {
        "limit": lambda: lost_job(spent=29),          # Free: 30 minutes, 29 + 2 > 30
        "open": lambda: lost_job(state="open"),       # minutes are still reserved
        "spent": lambda: lost_job(state="spent"),     # reservation already closed as spent
        "plan": lambda: lost_job(seconds=601.0),      # Free: files up to 600 seconds
    }[case]()
    before = snapshot(job_id)
    assert client.post(f"/support/jobs/{job_id}/retry", headers=headers).status_code == 409
    assert snapshot(job_id) == before

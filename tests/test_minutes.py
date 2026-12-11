from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.billing.minutes import balance, period_of, reserve, settle
from app.billing.models import MinuteAccount, MinuteReservation
from app.db import engine, now
from app.models import Job, Upload
from test_media_flow import enqueue, personal, submit, wav_bytes
from test_stage3_integration import signed_in
from test_workspaces import set_pro
from worker.main import claim_next, finish, run_once


def owner(client, email="owner@example.com"):
    account_id, user = signed_in(client, email)
    return UUID(account_id), user, personal(client, user)


def prefill(owner_id, spent):
    with Session(engine()) as db, db.begin():
        db.execute(insert(MinuteAccount).values(owner_id=owner_id, period=period_of(now()), reserved=0, spent=spent))


def minutes_of(owner_id):
    with Session(engine()) as db:
        return balance(db, owner_id, now())


def reservation_state(job_id):
    with Session(engine()) as db:
        return db.scalar(select(MinuteReservation.state).where(MinuteReservation.job_id == UUID(job_id)))


def counts():
    with Session(engine()) as db:
        return db.scalar(select(func.count()).select_from(Upload)), db.scalar(select(func.count()).select_from(Job))


def test_upload_reserves_server_measured_minutes(client):
    owner_id, user, workspace = owner(client)
    job = enqueue(client, user, workspace, wav_bytes(seconds=1.5))
    assert minutes_of(owner_id) == (1, 0)
    assert reservation_state(job) == "open"


def test_upload_over_monthly_limit_is_rejected_without_side_effects(client):
    owner_id, user, workspace = owner(client)
    prefill(owner_id, 29)
    enqueue(client, user, workspace)
    before = counts()
    response = submit(client, user, workspace)
    assert (response.status_code, response.json()["detail"]) == (403, "minutes_limit_exceeded")
    assert counts() == before
    assert minutes_of(owner_id) == (1, 29)


def test_success_spends_and_failure_returns_once(client):
    owner_id, user, workspace = owner(client)
    ready = enqueue(client, user, workspace)
    assert run_once()
    failed = enqueue(client, user, workspace)
    attempt = claim_next(60)
    assert finish(attempt, error_code="recognition_failed")
    assert not finish(attempt, error_code="recognition_failed")
    assert not finish(attempt, segments=[{"start": 0, "end": 1, "text": "late"}])
    assert (reservation_state(ready), reservation_state(failed)) == ("spent", "returned")
    assert minutes_of(owner_id) == (0, 1)


def test_lost_worker_returns_minutes_and_late_result_changes_nothing(client):
    owner_id, user, workspace = owner(client)
    job = enqueue(client, user, workspace)
    attempt = claim_next(60)
    with Session(engine()) as db, db.begin():
        db.execute(update(Job).where(Job.id == UUID(job)).values(lease_until=now() - timedelta(seconds=1)))
    assert claim_next(60) is None
    assert reservation_state(job) == "returned"
    assert not finish(attempt, segments=[{"start": 0, "end": 1, "text": "late"}])
    assert minutes_of(owner_id) == (0, 0)


def test_concurrent_reservations_stay_within_limit(client):
    owner_id, _, workspace = owner(client)
    prefill(owner_id, 26)
    jobs = []
    with Session(engine()) as db, db.begin():
        for _ in range(8):
            upload = Upload(id=uuid4(), workspace_id=UUID(workspace), media_type="audio", size_bytes=1, duration_seconds=60)
            db.add(upload)
            db.flush()
            job = Job(id=uuid4(), upload_id=upload.id, status="queued", created_at=now())
            db.add(job)
            jobs.append(job.id)

    def attempt(job_id):
        try:
            with Session(engine()) as db, db.begin():
                reserve(db, owner_id=owner_id, job_id=job_id, seconds=60, monthly_limit=30, moment=now())
            return "accepted"
        except HTTPException as error:
            return error.detail

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, jobs))
    assert results.count("accepted") == 4
    assert results.count("minutes_limit_exceeded") == 4
    reserved, spent = minutes_of(owner_id)
    assert reserved + spent == 30


def test_shared_workspace_upload_charges_owner(client):
    owner_id, owner_headers, _ = owner(client)
    editor_id, editor = signed_in(client, "editor@example.com")
    set_pro(str(owner_id))
    workspace = client.post("/workspaces", headers=owner_headers, json={"name": "Team"}).json()["id"]
    token = client.post(f"/workspaces/{workspace}/invites", headers=owner_headers, json={"role": "editor"}).json()["token"]
    assert client.post("/workspaces/invites/accept", headers=editor, json={"token": token}).status_code == 200
    enqueue(client, editor, workspace)
    assert minutes_of(owner_id) == (1, 0)
    assert minutes_of(UUID(editor_id)) == (0, 0)


def test_expired_pro_falls_back_to_free_limit(client):
    owner_id, user, workspace = owner(client)
    set_pro(str(owner_id))
    prefill(owner_id, 40)
    enqueue(client, user, workspace)
    set_pro(str(owner_id), active=False)
    response = submit(client, user, workspace)
    assert (response.status_code, response.json()["detail"]) == (403, "minutes_limit_exceeded")
    assert minutes_of(owner_id) == (1, 40)


def test_settle_unknown_job_is_noop(database):
    with Session(engine()) as db, db.begin():
        assert settle(db, job_id=uuid4(), success=True) is False

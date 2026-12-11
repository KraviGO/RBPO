import io
from uuid import UUID
import wave

from argon2 import PasswordHasher
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import engine, now
from app.models import Account, Job, Plan, Upload
from app.seed import seed_demo, seed_support
from app.storage import object_path


def wav_bytes(seconds=0.3, sample_rate=8000):
    output = io.BytesIO()
    with wave.open(output, "wb") as track:
        track.setnchannels(1)
        track.setsampwidth(1)
        track.setframerate(sample_rate)
        track.writeframes(b"\x80" * round(seconds * sample_rate))
    return output.getvalue()


def auth(email, *, pro=False):
    return {"Authorization": f"Bearer {seed_demo(email, pro)}"}


def personal(client, user):
    response = client.get("/workspaces/personal", headers=user)
    assert response.status_code == 200
    return response.json()["id"]


def submit(client, user, workspace, data=None, **headers):
    return client.post(
        f"/workspaces/{workspace}/uploads", content=wav_bytes() if data is None else data,
        headers={**user, "Content-Type": "application/octet-stream", **headers},
    )


def enqueue(client, user, workspace, data=None):
    response = submit(client, user, workspace, data)
    assert response.status_code == 202, response.text
    return response.json()["id"]


def test_seeded_plans_and_support_password(database, monkeypatch):
    monkeypatch.setenv("TRANSCRIBO_SUPPORT_EMAIL", "support@example.test")
    monkeypatch.setenv("TRANSCRIBO_SUPPORT_PASSWORD", "test-password-for-argon2")
    settings.cache_clear()
    seed_support()
    seed_support()
    with Session(engine()) as db:
        plans = {plan.code: plan.monthly_minutes for plan in db.scalars(select(Plan))}
        support = db.scalar(select(Account).where(Account.is_support.is_(True)))
        assert plans == {"free": 30, "pro": 600}
        assert PasswordHasher().verify(support.password_hash, "test-password-for-argon2")
        assert support.password_hash != "test-password-for-argon2"


@pytest.mark.parametrize(("payload", "status", "code"), [
    (b"not an audio record", 415, "invalid_media"),
    (b"x" * 65_537, 413, "file_too_large"),
    (b"", 422, "empty_file"),
    (wav_bytes(601, 100), 422, "duration_limit_exceeded"),
], ids=["fake-format", "size-limit", "empty", "duration-limit"])
def test_rejected_upload_leaves_no_job_or_artifact(client, payload, status, code):
    user = auth("files@example.test")
    workspace = personal(client, user)
    response = submit(client, user, workspace, payload, **{"Content-Type": "audio/wav"})
    assert (response.status_code, response.json()["detail"]) == (status, code)
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(Job)) == 0
        assert db.scalar(select(func.count()).select_from(Upload)) == 0
    assert not any(path.is_file() for path in settings().storage.rglob("*"))


def test_valid_upload_uses_server_key(client):
    user = auth("files@example.test")
    workspace = personal(client, user)
    upload = submit(client, user, workspace, **{"Content-Disposition": 'attachment; filename="record.wav"'})
    assert upload.status_code == 202
    with Session(engine()) as db:
        job = db.get(Job, UUID(upload.json()["id"]))
        assert job.status == "queued"
        source = object_path(settings().storage, job.upload_id)
        assert source.read_bytes() == wav_bytes()
        assert list((settings().storage / "files").iterdir()) == [source]


def test_upload_accepts_exact_size_and_duration_limits(client):
    user = auth("boundaries@example.test")
    workspace = personal(client, user)
    at_size_limit = wav_bytes((65_536 - 44) / 8000)
    assert len(at_size_limit) == 65_536
    second_at_duration_limit = wav_bytes(600, 100)
    first = enqueue(client, user, workspace, at_size_limit)
    second = enqueue(client, user, workspace, second_at_duration_limit)
    assert first != second
    with Session(engine()) as db:
        uploads = list(db.scalars(select(Upload)))
        assert len({upload.id for upload in uploads}) == 2
        durations = sorted(upload.duration_seconds for upload in uploads)
        assert durations == pytest.approx([(65_536 - 44) / 8000, 600.0], abs=1e-5)
    assert sorted(path.stat().st_size for path in (settings().storage / "files").iterdir()) == [
        len(second_at_duration_limit), 65_536,
    ]

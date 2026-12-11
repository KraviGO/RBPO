from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import io
import subprocess
from uuid import UUID
import wave

from argon2 import PasswordHasher
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.db import engine, now
from app.models import Account, Job, Membership, Plan, TranscriptVersion, Upload, Workspace
from app.seed import seed_demo, seed_support
from app.storage import object_path
from worker.main import claim_next, finish, run_once
from worker.recognition import RecognitionError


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


def test_valid_upload_uses_server_key_and_publishes_one_version(client):
    user = auth("files@example.test")
    workspace = personal(client, user)
    upload = submit(client, user, workspace, **{"Content-Disposition": 'attachment; filename="record.wav"'})
    assert upload.status_code == 202
    job_id = upload.json()["id"]
    assert client.get(f"/jobs/{job_id}", headers=user).json()["status"] == "queued"
    assert client.get(f"/transcripts/{job_id}", headers=user).status_code == 404
    with Session(engine()) as db:
        job = db.get(Job, UUID(job_id))
        assert object_path(settings().storage, job.upload_id).read_bytes() == wav_bytes()
        assert list((settings().storage / "files").iterdir()) == [object_path(settings().storage, job.upload_id)]
    assert run_once()
    assert not run_once()
    assert client.get(f"/jobs/{job_id}", headers=user).json()["status"] == "ready"
    result = client.get(f"/transcripts/{job_id}", headers=user).json()
    assert result["version"] == 1
    assert result["text"] == "Учебная расшифровка"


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


def test_another_account_cannot_read_or_change_a_job_or_transcript(client):
    owner = auth("owner@example.test")
    outsider = auth("outsider@example.test")
    workspace = personal(client, owner)
    job = enqueue(client, owner, workspace)
    assert run_once()
    assert client.get(f"/jobs/{job}").status_code == 401
    assert client.get(f"/jobs/{job}", headers=owner).status_code == 200
    assert client.get(f"/transcripts/{job}", headers=owner).status_code == 200
    for route in [f"/jobs/{job}", f"/transcripts/{job}", f"/transcripts/{job}/versions", f"/transcripts/{job}/export/txt"]:
        assert client.get(route, headers=outsider).status_code == 404
    assert client.patch(f"/transcripts/{job}", json={"expected_version": 1, "texts": ["Новый текст"]},
                        headers=outsider).status_code == 404
    assert submit(client, outsider, workspace).status_code == 404


def test_worker_lease_prevents_late_result_and_next_job_is_processed(client):
    user = auth("worker@example.test")
    workspace = personal(client, user)
    lost_job = enqueue(client, user, workspace)
    next_job = enqueue(client, user, workspace)
    first = claim_next(120)
    assert str(first.job_id) == lost_job
    assert client.get(f"/jobs/{lost_job}", headers=user).json()["status"] == "processing"
    with Session(engine()) as db, db.begin():
        db.execute(update(Job).where(Job.id == first.job_id).values(lease_until=now() - timedelta(seconds=1)))
    assert not finish(first, segments=[{"start": 0.0, "end": 0.1, "text": "Поздний результат"}])
    assert run_once()
    assert client.get(f"/jobs/{lost_job}", headers=user).json() == {
        "id": lost_job, "status": "error", "error_code": "worker_lost",
    }
    assert client.get(f"/transcripts/{lost_job}", headers=user).status_code == 404
    assert client.get(f"/jobs/{next_job}", headers=user).json()["status"] == "ready"


def test_missing_source_fails_without_partial_transcript(client):
    user = auth("owner@example.test")
    job_id = enqueue(client, user, personal(client, user))
    with Session(engine()) as db:
        object_path(settings().storage, db.get(Job, UUID(job_id)).upload_id).unlink()
    assert run_once()
    assert client.get(f"/jobs/{job_id}", headers=user).json()["error_code"] == "source_not_found"
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(TranscriptVersion)) == 0


def test_processing_timeout_is_visible_and_does_not_publish_partial_result(client, monkeypatch):
    user = auth("timeout@example.test")
    job = enqueue(client, user, personal(client, user))

    def timed_out(*_args):
        raise RecognitionError("processing_timeout")

    monkeypatch.setattr("worker.main.recognize", timed_out)
    assert run_once()
    assert client.get(f"/jobs/{job}", headers=user).json() == {
        "id": job, "status": "error", "error_code": "processing_timeout",
    }
    assert client.get(f"/transcripts/{job}", headers=user).status_code == 404


def test_concurrent_claims_assign_a_job_once_and_duplicate_completion_is_rejected(client):
    user = auth("owner@example.test")
    enqueue(client, user, personal(client, user))
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(claim_next, [60, 60]))
    claimed = [attempt for attempt in attempts if attempt is not None]
    assert len(claimed) == 1
    segments = [{"start": 0.0, "end": 0.1, "text": "Результат"}]
    assert finish(claimed[0], segments=segments)
    assert not finish(claimed[0], segments=segments)


def test_transcript_edit_preserves_history_and_rejects_stale_version(client):
    user = auth("owner@example.test")
    job = enqueue(client, user, personal(client, user))
    assert run_once()
    url = f"/transcripts/{job}"
    edit = {"expected_version": 1, "texts": ["Исправленный текст"]}
    response = client.patch(url, headers=user, json=edit)
    assert response.status_code == 200
    version = response.json()
    assert version["version"] == 2
    assert version["created_at"]
    with Session(engine()) as db:
        assert version["author_id"] == str(db.scalar(select(Account.id).where(Account.email == "owner@example.test")))
    assert client.patch(url, headers=user, json=edit).status_code == 409
    history = client.get(f"{url}/versions", headers=user).json()
    assert [item["text"] for item in history] == ["Учебная расшифровка", "Исправленный текст"]
    assert history[0]["segments"][0]["end"] == history[1]["segments"][0]["end"]
    assert client.get(f"{url}/export/txt", headers=user).text == "Исправленный текст\n"
    assert client.get(f"{url}/export/srt", headers=user).status_code == 403


def test_pro_workspace_viewer_can_export_srt_but_cannot_edit(client):
    owner = auth("pro@example.test", pro=True)
    viewer = auth("viewer@example.test")
    with Session(engine()) as db, db.begin():
        owner_id = db.scalar(select(Account.id).where(Account.email == "pro@example.test"))
        viewer_id = db.scalar(select(Account.id).where(Account.email == "viewer@example.test"))
        workspace = Workspace(owner_id=owner_id, personal=False)
        db.add(workspace)
        db.flush()
        workspace_id = str(workspace.id)
        db.add(Membership(workspace_id=workspace.id, account_id=viewer_id, role="viewer"))
    job = enqueue(client, owner, workspace_id)
    assert run_once()
    url = f"/transcripts/{job}"
    assert client.get(url, headers=viewer).status_code == 200
    assert client.get(f"{url}/versions", headers=viewer).status_code == 403
    assert client.patch(url, headers=viewer, json={"expected_version": 1, "texts": ["Правка"]}).status_code == 403
    srt = client.get(f"{url}/export/srt", headers=viewer)
    assert srt.status_code == 200
    assert srt.text == "1\n00:00:00,000 --> 00:00:00,300\nУчебная расшифровка\n"
    with Session(engine()) as db, db.begin():
        db.execute(update(Account).where(Account.id == owner_id).values(pro_until=now() - timedelta(seconds=1)))
    assert client.get(f"{url}/export/srt", headers=viewer).status_code == 403
    assert client.get(f"{url}/export/txt", headers=viewer).status_code == 200


def test_video_is_classified_from_content_and_audio_is_extracted(client, tmp_path):
    video = tmp_path / "lesson.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=64x64:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000", "-t", "0.5",
            "-c:v", "mpeg4", "-c:a", "aac", str(video),
        ],
        check=True,
    )
    payload = video.read_bytes()
    free = auth("free@example.test")
    pro = auth("pro@example.test", pro=True)
    assert submit(client, free, personal(client, free), payload, **{"Content-Type": "audio/wav"}).status_code == 403
    job = enqueue(client, pro, personal(client, pro), payload)
    assert run_once()
    assert client.get(f"/transcripts/{job}", headers=pro).json()["text"] == "Учебная расшифровка"

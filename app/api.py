from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated
from uuid import UUID, uuid4

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from app.access import current_account, require_access
from app.billing.minutes import reserve
from app.config import Settings, settings
from app.db import engine, now, session
from app.media import InvalidMedia, Media, probe
from app.models import Job, TranscriptVersion, Upload, Workspace
from app.storage import object_path

router = APIRouter()
Actor = Annotated[UUID, Depends(current_account)]
Database = Annotated[Session, Depends(session)]


class EditTranscript(BaseModel):
    expected_version: int = Field(ge=1)
    texts: list[Annotated[str, Field(min_length=1, max_length=4_000)]] = Field(min_length=1, max_length=20_000)


def load_workspace(db: Session, workspace_id: UUID, *, lock: bool = False) -> Workspace:
    workspace = db.get(Workspace, workspace_id, with_for_update=lock)
    if workspace is None:
        raise HTTPException(404, "not_found")
    return workspace


def check_media(media: Media, max_seconds: int, allow_video: bool) -> None:
    if media.kind == "video" and not allow_video:
        raise HTTPException(403, "video_not_available_on_plan")
    if media.seconds > max_seconds:
        raise HTTPException(422, "duration_limit_exceeded")


@router.get("/workspaces/personal")
def personal_workspace(actor: Actor, db: Database):
    workspace = db.scalar(select(Workspace).where(Workspace.owner_id == actor, Workspace.personal.is_(True)))
    if workspace is None:
        raise HTTPException(404, "not_found")
    return {"id": workspace.id}


@router.post(
    "/workspaces/{workspace_id}/uploads",
    status_code=202,
    openapi_extra={"requestBody": {"required": True, "content": {
        "application/octet-stream": {"schema": {"type": "string", "format": "binary"}},
    }}},
)
async def upload(workspace_id: UUID, request: Request, actor: Actor):
    config = settings()

    def authorize():
        with Session(engine()) as db:
            require_access(db, load_workspace(db, workspace_id), actor, "upload")

    await run_in_threadpool(authorize)
    async with request.app.state.upload_slots:
        return await receive_upload(workspace_id, request, actor, config)


async def receive_upload(
    workspace_id: UUID, request: Request, actor: UUID, config: Settings,
):
    config.storage.mkdir(mode=0o700, parents=True, exist_ok=True)
    incoming = config.storage / "incoming"
    incoming.mkdir(mode=0o700, exist_ok=True)
    temporary = None
    size = 0
    try:
        try:
            with anyio.fail_after(config.upload_seconds):
                with NamedTemporaryFile(dir=incoming, delete=False) as output:
                    temporary = Path(output.name)
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > config.upload_max_bytes:
                            raise HTTPException(413, "file_too_large")
                        if chunk:
                            await run_in_threadpool(output.write, chunk)
        except (TimeoutError, ClientDisconnect) as error:
            raise HTTPException(408, "upload_interrupted") from error
        if size == 0:
            raise HTTPException(422, "empty_file")
        try:
            media = await run_in_threadpool(probe, temporary, config)
        except InvalidMedia as error:
            raise HTTPException(415, "invalid_media") from error
        return await run_in_threadpool(enqueue_upload, workspace_id, actor, temporary, size, media, config.storage)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def enqueue_upload(
    workspace_id: UUID, actor: UUID, temporary: Path, size: int, media: Media, root: Path,
):
    upload_id = uuid4()
    job_id = uuid4()
    destination = object_path(root, upload_id)
    with Session(engine()) as db, db.begin():
        workspace = load_workspace(db, workspace_id, lock=True)
        plan = require_access(db, workspace, actor, "upload")
        check_media(media, plan.max_duration_seconds, plan.video)
        db.add(Upload(
            id=upload_id, workspace_id=workspace.id, media_type=media.kind,
            size_bytes=size, duration_seconds=media.seconds,
        ))
        db.flush()
        db.add(Job(id=job_id, upload_id=upload_id, status="queued", created_at=now()))
        db.flush()
        reserve(db, owner_id=workspace.owner_id, job_id=job_id, seconds=media.seconds,
                monthly_limit=plan.monthly_minutes, moment=now())
        destination.parent.mkdir(mode=0o700, exist_ok=True)
        temporary.replace(destination)
    return {"id": job_id, "status": "queued"}


def job_in_workspace(db: Session, job_id: UUID, *, lock: bool = False):
    query = (
        select(Job, Workspace)
        .join(Upload, Upload.id == Job.upload_id)
        .join(Workspace, Workspace.id == Upload.workspace_id)
        .where(Job.id == job_id)
    )
    if lock:
        query = query.with_for_update(of=(Job, Workspace))
    row = db.execute(query).one_or_none()
    if row is None:
        raise HTTPException(404, "not_found")
    return row


@router.get("/jobs/{job_id}")
def job_status(job_id: UUID, actor: Actor, db: Database):
    job, workspace = job_in_workspace(db, job_id)
    require_access(db, workspace, actor, "status")
    return {"id": job.id, "status": job.status, "error_code": job.error_code}


def latest_version(db: Session, job: Job) -> TranscriptVersion:
    if job.status != "ready":
        raise HTTPException(404, "not_found")
    transcript = db.scalar(
        select(TranscriptVersion)
        .where(TranscriptVersion.job_id == job.id)
        .order_by(TranscriptVersion.version.desc()).limit(1)
    )
    if transcript is None:
        raise HTTPException(404, "not_found")
    return transcript


def version_data(version: TranscriptVersion) -> dict:
    return {
        "version": version.version,
        "author_id": version.author_id,
        "created_at": version.created_at,
        "segments": version.segments,
        "text": "\n".join(segment["text"] for segment in version.segments),
    }


@router.get("/transcripts/{job_id}")
def read_transcript(job_id: UUID, actor: Actor, db: Database):
    job, workspace = job_in_workspace(db, job_id)
    require_access(db, workspace, actor, "read")
    return version_data(latest_version(db, job))


@router.get("/transcripts/{job_id}/versions")
def transcript_history(job_id: UUID, actor: Actor, db: Database):
    job, workspace = job_in_workspace(db, job_id)
    require_access(db, workspace, actor, "history")
    latest_version(db, job)
    versions = db.scalars(
        select(TranscriptVersion).where(TranscriptVersion.job_id == job_id).order_by(TranscriptVersion.version)
    )
    return [version_data(version) for version in versions]


@router.patch("/transcripts/{job_id}")
def edit_transcript(job_id: UUID, edit: EditTranscript, actor: Actor, db: Database):
    with db.begin():
        job, workspace = job_in_workspace(db, job_id, lock=True)
        require_access(db, workspace, actor, "edit")
        previous = latest_version(db, job)
        if previous.version != edit.expected_version:
            raise HTTPException(409, "version_conflict")
        if len(edit.texts) != len(previous.segments) or any(not text.strip() for text in edit.texts):
            raise HTTPException(422, "invalid_segments")
        version = TranscriptVersion(
            job_id=job_id, version=previous.version + 1, author_id=actor, created_at=now(),
            segments=[dict(segment, text=text.strip()) for segment, text in zip(previous.segments, edit.texts)],
        )
        db.add(version)
        result = version_data(version)
    return result


def srt_time(seconds: float) -> str:
    minutes, remainder = divmod(round(seconds * 1000), 60_000)
    hours, minutes = divmod(minutes, 60)
    seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{milliseconds:03}"


@router.get("/transcripts/{job_id}/export/{format}")
def export_transcript(job_id: UUID, format: str, actor: Actor, db: Database):
    job, workspace = job_in_workspace(db, job_id)
    plan = require_access(db, workspace, actor, "export")
    version = latest_version(db, job)
    if format == "txt":
        content = "\n".join(segment["text"] for segment in version.segments)
    elif format == "srt":
        if not plan.srt:
            raise HTTPException(403, "format_not_available_on_plan")
        blocks = []
        for index, segment in enumerate(version.segments, 1):
            start = srt_time(segment["start"])
            end = srt_time(segment["end"])
            text = " ".join(segment["text"].split())
            blocks.append(f"{index}\n{start} --> {end}\n{text}")
        content = "\n\n".join(blocks)
    else:
        raise HTTPException(404, "format_not_found")
    return Response(
        content + "\n", media_type="text/plain",
        headers={"Content-Disposition": f'attachment; filename="transcript.{format}"'},
    )

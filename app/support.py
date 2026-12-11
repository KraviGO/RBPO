"""Separate support API for the M2 Account/Job schema. SR-08, D-01."""
from datetime import timedelta
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID

from argon2.exceptions import VerificationError, InvalidHashError
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import bearer, token_digest, unauthorized
from app.auth import DUMMY_HASH, TTL_SECONDS, SafeValidationRoute, hasher
from app.config import settings
from app.storage import object_path
from app.db import now, session
from app.models import Account, Job, LoginSession, TranscriptVersion, Upload, Workspace
from app.support_models import SupportAudit


router = APIRouter(prefix='/support', tags=['support'], route_class=SafeValidationRoute)
Database = Annotated[Session, Depends(session)]
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


class SupportLogin(BaseModel):
    model_config = ConfigDict(extra='forbid')
    email: str = Field(min_length=1, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=128)


class JobMetadata(BaseModel):
    id: UUID
    status: str
    duration_seconds: float
    error_code: str | None
    owner_id: UUID


def support_actor(db: Session, credentials: HTTPAuthorizationCredentials | None,
                  *, lock: bool = False) -> UUID:
    if (credentials is None or credentials.scheme.casefold() != 'bearer'
            or len(credentials.credentials) != 45 or not credentials.credentials.startswith('s_')
            or not credentials.credentials.isascii()):
        raise unauthorized()
    stmt = select(Account.id, Account.is_support).join(
        LoginSession, LoginSession.account_id == Account.id).where(
        LoginSession.token_hash == token_digest(credentials.credentials),
        LoginSession.expires_at > now(),
    )
    if lock:
        stmt = stmt.with_for_update(of=Account)
    row = db.execute(stmt).one_or_none()
    if row is None:
        raise unauthorized()
    if not row.is_support:
        raise HTTPException(403, 'support_required')
    return row.id


def audit(db: Session, actor: UUID, action: str, job_id: UUID | None = None):
    db.add(SupportAudit(actor_id=actor, action=action, job_id=job_id, created_at=now()))


@router.post('/login')
def login(data: SupportLogin, response: Response, db: Database):
    # Only seeded support accounts may obtain a service session. No impersonation.
    with db.begin():
        account = db.scalar(select(Account).where(
            Account.email == data.email.strip().lower(), Account.is_support.is_(True)).with_for_update())
        try:
            valid = hasher.verify(account.password_hash if account and account.password_hash else DUMMY_HASH,
                              data.password.get_secret_value())
        except (VerificationError, InvalidHashError):
            valid = False
        if not valid or account is None or not account.password_hash:
            raise unauthorized()
        # Distinct token namespace: user auth accepts only 43-character tokens.
        token = 's_' + token_urlsafe(32)
        db.add(LoginSession(token_hash=token_digest(token), account_id=account.id,
                            expires_at=now() + timedelta(seconds=TTL_SECONDS)))
        audit(db, account.id, 'login')
    response.headers['Cache-Control'] = 'no-store'
    return {'access_token': token, 'token_type': 'bearer', 'expires_in': TTL_SECONDS}


@router.get('/jobs', response_model=list[JobMetadata])
def list_jobs(response: Response, db: Database, credentials: Credentials,
              limit: Annotated[int, Query(ge=1, le=100)] = 50,
              offset: Annotated[int, Query(ge=0)] = 0):
    with db.begin():
        actor = support_actor(db, credentials, lock=True)
        rows = db.execute(select(Job.id, Job.status, Upload.duration_seconds,
                                 Job.error_code, Workspace.owner_id)
                          .join(Upload, Upload.id == Job.upload_id)
                          .join(Workspace, Workspace.id == Upload.workspace_id)
                          .order_by(Job.created_at.desc(), Job.id).limit(limit).offset(offset)).all()
        result = [JobMetadata(**row._mapping) for row in rows]
        audit(db, actor, 'list_jobs')
    response.headers['Cache-Control'] = 'no-store'
    return result


@router.post('/jobs/{job_id}/retry', status_code=202)
def retry(job_id: UUID, request: Request, db: Database, credentials: Credentials):
    with db.begin():
        actor = support_actor(db, credentials, lock=True)
        job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
        if job is None:
            raise HTTPException(404, 'not_found')
        if job.status != 'error' or job.error_code != 'worker_lost':
            raise HTTPException(409, 'retry_not_allowed')
        if db.scalar(select(TranscriptVersion.job_id).where(
                TranscriptVersion.job_id == job.id).limit(1)) is not None:
            raise HTTPException(409, 'retry_not_allowed')
        upload = db.get(Upload, job.upload_id)
        workspace = db.get(Workspace, upload.workspace_id)
        if workspace is None or not object_path(settings().storage, upload.id).is_file():
            raise HTTPException(409, 'retry_not_allowed')
        # M3 must implement this trusted transactional operation. It must check
        # the source, current plan, balance and reservation lifecycle, and reserve
        # exactly once for this attempt; no commit/rollback or external side effect.
        reserve = getattr(request.app.state, 'reserve_retry_minutes', None)
        if reserve is None:
            raise HTTPException(503, 'retry_unavailable')
        if reserve(db, job, upload, workspace) is not True:
            raise HTTPException(409, 'retry_not_allowed')
        job.status = 'queued'
        job.error_code = None
        job.finished_at = None
        job.attempt_id = None
        job.lease_until = None
        audit(db, actor, 'retry', job.id)
    return {'id': job_id, 'status': 'queued'}

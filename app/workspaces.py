"""Shared workspace and invitation API. All routes require a verified actor."""
import secrets
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.access import Action, has_active_pro, require_access, token_digest, workspace_role
from app.auth import DB, SafeValidationRoute
from app.auth_guard import CurrentUserId
from app.models import Membership, Workspace, WorkspaceInvite

router = APIRouter(prefix='/workspaces', tags=['workspaces'], route_class=SafeValidationRoute)
Role = Literal['editor', 'viewer']


class StrictInput(BaseModel):
    model_config = ConfigDict(extra='forbid')


class WorkspaceCreate(StrictInput):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class InviteCreate(StrictInput):
    role: Role


class InviteAccept(StrictInput):
    token: SecretStr = Field(min_length=43, max_length=43)


def require_pro(db: DB, owner_id: UUID) -> None:
    if not has_active_pro(db, owner_id):
        raise HTTPException(403, 'Active Pro required')


def get_workspace(db: DB, workspace_id: UUID, *, lock: bool = False) -> Workspace:
    stmt = select(Workspace).where(Workspace.id == workspace_id, Workspace.personal.is_(False))
    if lock:
        stmt = stmt.with_for_update()
    workspace = db.scalar(stmt.execution_options(populate_existing=True))
    if workspace is None:
        raise HTTPException(404, 'Not found')
    return workspace


def workspace_result(workspace: Workspace, role: str) -> dict:
    return {'id': workspace.id, 'name': workspace.name, 'role': role}


@router.post('', status_code=201)
def create_workspace(data: WorkspaceCreate, db: DB, actor_id: CurrentUserId):
    require_pro(db, actor_id)
    workspace = Workspace(owner_id=actor_id, personal=False, name=data.name)
    db.add(workspace)
    db.flush()
    result = workspace_result(workspace, 'owner')
    db.commit()
    return result


@router.get('/{workspace_id}')
def read_workspace(workspace_id: UUID, db: DB, actor_id: CurrentUserId):
    workspace = get_workspace(db, workspace_id, lock=True)
    require_access(db, workspace, actor_id, Action.READ_WORKSPACE)
    return workspace_result(workspace, workspace_role(db, workspace, actor_id))


@router.post('/{workspace_id}/invites', status_code=201)
def create_invite(workspace_id: UUID, data: InviteCreate,
                  response: Response, db: DB, actor_id: CurrentUserId):
    workspace = get_workspace(db, workspace_id, lock=True)
    require_access(db, workspace, actor_id, Action.INVITE)
    token = secrets.token_urlsafe(32)
    invite = WorkspaceInvite(workspace_id=workspace.id, role=data.role,
                             token_hash=token_digest(token), status='active')
    db.add(invite)
    db.flush()
    result = {'id': invite.id, 'role': invite.role, 'token': token, 'status': 'active'}
    db.commit()
    response.headers['Cache-Control'] = 'no-store'
    return result


@router.post('/invites/accept')
def accept_invite(data: InviteAccept, db: DB, actor_id: CurrentUserId):
    token = data.token.get_secret_value()
    if not token.isascii():
        raise HTTPException(404, 'Not found')
    token_hash = token_digest(token)
    workspace_id = db.scalar(select(WorkspaceInvite.workspace_id).where(
        WorkspaceInvite.token_hash == token_hash))
    if workspace_id is None:
        raise HTTPException(404, 'Not found')
    # All membership mutations lock the same workspace row on PostgreSQL.
    workspace = get_workspace(db, workspace_id, lock=True)
    invite = db.scalar(select(WorkspaceInvite).where(WorkspaceInvite.token_hash == token_hash))
    if invite is None or invite.status != 'active':
        raise HTTPException(409, 'Invitation unavailable')
    require_pro(db, workspace.owner_id)
    if actor_id == workspace.owner_id or db.get(Membership, (workspace.id, actor_id)) is not None:
        raise HTTPException(409, 'Already a member')
    # Compare-and-set also prevents replay if the database ignores FOR UPDATE.
    changed = db.execute(update(WorkspaceInvite).where(
        WorkspaceInvite.id == invite.id, WorkspaceInvite.status == 'active'
    ).values(status='used')).rowcount
    if changed != 1:
        db.rollback()
        raise HTTPException(409, 'Invitation unavailable')
    db.add(Membership(workspace_id=workspace.id, account_id=actor_id, role=invite.role))
    result = workspace_result(workspace, invite.role)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # A concurrent membership insertion must not consume this invitation.
        if db.get(Membership, (workspace_id, actor_id)) is not None:
            raise HTTPException(409, 'Already a member') from None
        raise
    return result


@router.delete('/{workspace_id}/invites/{invite_id}', status_code=204)
def revoke_invite(workspace_id: UUID, invite_id: UUID, db: DB, actor_id: CurrentUserId):
    workspace = get_workspace(db, workspace_id, lock=True)
    require_access(db, workspace, actor_id, Action.REVOKE_INVITE)
    invite = db.scalar(select(WorkspaceInvite).where(
        WorkspaceInvite.id == invite_id, WorkspaceInvite.workspace_id == workspace_id))
    if invite is None:
        raise HTTPException(404, 'Not found')
    changed = db.execute(update(WorkspaceInvite).where(
        WorkspaceInvite.id == invite_id, WorkspaceInvite.status == 'active'
    ).values(status='revoked')).rowcount
    if changed != 1:
        db.rollback()
        raise HTTPException(409, 'Invitation unavailable')
    db.commit()
    return Response(status_code=204)


@router.delete('/{workspace_id}/members/{user_id}', status_code=204)
def remove_member(workspace_id: UUID, user_id: UUID, db: DB, actor_id: CurrentUserId):
    workspace = get_workspace(db, workspace_id, lock=True)
    require_access(db, workspace, actor_id, Action.REMOVE_MEMBER)
    member = db.get(Membership, (workspace_id, user_id))
    if member is None:
        raise HTTPException(404, 'Not found')
    db.delete(member)
    db.commit()
    return Response(status_code=204)

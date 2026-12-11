"""Shared workspace and invitation API. All routes require a verified actor."""
import secrets
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.auth import DB, SafeValidationRoute, digest
from app.auth_guard import CurrentUserId
from app.workspace_models import Workspace, WorkspaceInvite, WorkspaceMember

router = APIRouter(prefix='/workspaces', tags=['workspaces'], route_class=SafeValidationRoute)
Role = Literal['editor', 'viewer']


class StrictInput(BaseModel):
    model_config = ConfigDict(extra='forbid')


class WorkspaceCreate(StrictInput):
    name: str = Field(min_length=1, max_length=120)


class InviteCreate(StrictInput):
    role: Role


class InviteAccept(StrictInput):
    token: SecretStr = Field(min_length=43, max_length=43)


def require_pro(request: Request, db: DB, owner_id: int) -> None:
    # M3 must install a trusted server-side callable (db, owner_id) -> bool.
    # It must check current paid subscription and coordinate concurrent changes
    # in the same transaction. No client input or fallback grants Pro.
    checker = getattr(request.app.state, 'has_active_pro', None)
    if checker is None or checker(db, owner_id) is not True:
        raise HTTPException(403, 'Active Pro required')


def get_workspace(db: DB, workspace_id: int, *, lock: bool = False) -> Workspace:
    stmt = select(Workspace).where(Workspace.id == workspace_id)
    if lock:
        stmt = stmt.with_for_update()
    workspace = db.scalar(stmt)
    if workspace is None:
        raise HTTPException(404, 'Not found')
    return workspace


def workspace_role(db: DB, workspace: Workspace, actor_id: int) -> str:
    if workspace.owner_id == actor_id:
        return 'owner'
    member = db.get(WorkspaceMember, (workspace.id, actor_id))
    if member is None or member.role not in ('editor', 'viewer'):
        raise HTTPException(404, 'Not found')
    return member.role


def owner_workspace(db: DB, workspace_id: int, actor_id: int) -> Workspace:
    workspace = get_workspace(db, workspace_id, lock=True)
    if workspace_role(db, workspace, actor_id) != 'owner':
        raise HTTPException(403, 'Owner required')
    return workspace


def workspace_result(workspace: Workspace, role: str) -> dict:
    return {'id': workspace.id, 'name': workspace.name, 'role': role}


@router.post('', status_code=201)
def create_workspace(data: WorkspaceCreate, request: Request, db: DB, actor_id: CurrentUserId):
    require_pro(request, db, actor_id)
    workspace = Workspace(owner_id=actor_id, name=data.name)
    db.add(workspace)
    db.flush()
    result = workspace_result(workspace, 'owner')
    db.commit()
    return result


@router.get('/{workspace_id}')
def read_workspace(workspace_id: int, db: DB, actor_id: CurrentUserId):
    workspace = get_workspace(db, workspace_id)
    return workspace_result(workspace, workspace_role(db, workspace, actor_id))


@router.post('/{workspace_id}/invites', status_code=201)
def create_invite(workspace_id: int, data: InviteCreate, request: Request,
                  response: Response, db: DB, actor_id: CurrentUserId):
    workspace = owner_workspace(db, workspace_id, actor_id)
    require_pro(request, db, workspace.owner_id)
    token = secrets.token_urlsafe(32)
    invite = WorkspaceInvite(workspace_id=workspace.id, role=data.role,
                             token_hash=digest(token), status='active')
    db.add(invite)
    db.flush()
    result = {'id': invite.id, 'role': invite.role, 'token': token, 'status': 'active'}
    db.commit()
    response.headers['Cache-Control'] = 'no-store'
    return result


@router.post('/invites/accept')
def accept_invite(data: InviteAccept, request: Request, db: DB, actor_id: CurrentUserId):
    token = data.token.get_secret_value()
    if not token.isascii():
        raise HTTPException(404, 'Not found')
    token_hash = digest(token)
    workspace_id = db.scalar(select(WorkspaceInvite.workspace_id).where(
        WorkspaceInvite.token_hash == token_hash))
    if workspace_id is None:
        raise HTTPException(404, 'Not found')
    # All membership mutations lock the same workspace row on PostgreSQL.
    workspace = get_workspace(db, workspace_id, lock=True)
    invite = db.scalar(select(WorkspaceInvite).where(WorkspaceInvite.token_hash == token_hash))
    if invite is None or invite.status != 'active':
        raise HTTPException(409, 'Invitation unavailable')
    require_pro(request, db, workspace.owner_id)
    if actor_id == workspace.owner_id or db.get(WorkspaceMember, (workspace.id, actor_id)) is not None:
        raise HTTPException(409, 'Already a member')
    # Compare-and-set also prevents replay if the database ignores FOR UPDATE.
    changed = db.execute(update(WorkspaceInvite).where(
        WorkspaceInvite.id == invite.id, WorkspaceInvite.status == 'active'
    ).values(status='used')).rowcount
    if changed != 1:
        db.rollback()
        raise HTTPException(409, 'Invitation unavailable')
    db.add(WorkspaceMember(workspace_id=workspace.id, user_id=actor_id, role=invite.role))
    result = workspace_result(workspace, invite.role)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # A concurrent membership insertion must not consume this invitation.
        if db.get(WorkspaceMember, (workspace_id, actor_id)) is not None:
            raise HTTPException(409, 'Already a member') from None
        raise
    return result


@router.delete('/{workspace_id}/invites/{invite_id}', status_code=204)
def revoke_invite(workspace_id: int, invite_id: int, db: DB, actor_id: CurrentUserId):
    owner_workspace(db, workspace_id, actor_id)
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
def remove_member(workspace_id: int, user_id: int, db: DB, actor_id: CurrentUserId):
    owner_workspace(db, workspace_id, actor_id)
    member = db.get(WorkspaceMember, (workspace_id, user_id))
    if member is None:
        raise HTTPException(404, 'Not found')
    db.delete(member)
    db.commit()
    return Response(status_code=204)

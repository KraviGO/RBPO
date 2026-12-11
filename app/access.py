"""Central workspace authorization (SR-06, SR-07, D-01).

Call with a verified actor and server-loaded resource scope, in the same
transaction as the protected operation. Never construct Scope from request data.
"""
from dataclasses import dataclass
from enum import Enum
from typing import Callable

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.workspace_models import Workspace, WorkspaceMember


class Action(str, Enum):
    READ_WORKSPACE = 'read_workspace'
    READ_TRANSCRIPT = 'read_transcript'
    EDIT_TRANSCRIPT = 'edit_transcript'
    UPLOAD_FILE = 'upload_file'
    EXPORT_TRANSCRIPT = 'export_transcript'
    READ_SOURCE = 'read_source'
    READ_VERSIONS = 'read_versions'
    READ_JOB = 'read_job'
    DELETE_SOURCE = 'delete_source'
    INVITE = 'invite'
    REVOKE_INVITE = 'revoke_invite'
    REMOVE_MEMBER = 'remove_member'
    CHANGE_ROLE = 'change_role'


READ = frozenset({Action.READ_WORKSPACE, Action.READ_TRANSCRIPT, Action.EXPORT_TRANSCRIPT})
EDITOR = READ | {Action.EDIT_TRANSCRIPT, Action.UPLOAD_FILE,
                 Action.READ_VERSIONS, Action.READ_JOB}
OWNER = EDITOR | {Action.READ_SOURCE, Action.DELETE_SOURCE, Action.INVITE, Action.REVOKE_INVITE,
                  Action.REMOVE_MEMBER, Action.CHANGE_ROLE}
PERSONAL = EDITOR | {Action.READ_SOURCE, Action.DELETE_SOURCE}
ROLE_ACTIONS = {'owner': OWNER, 'editor': EDITOR, 'viewer': READ}
PRO_REQUIRED = frozenset({Action.INVITE, Action.CHANGE_ROLE})


@dataclass(frozen=True)
class Scope:
    # Exactly one must be set, using persisted object relationships.
    workspace_id: int | None = None
    personal_owner_id: int | None = None


@dataclass(frozen=True)
class Grant:
    role: str
    owner_id: int
    active_pro: bool

    @property
    def export_formats(self) -> frozenset[str]:
        return frozenset({'txt', 'srt', 'docx'} if self.active_pro else {'txt'})


def not_found() -> HTTPException:
    return HTTPException(404, 'Not found')


def active_pro(request: Request, db: Session, owner_id: int) -> bool:
    checker = getattr(request.app.state, 'has_active_pro', None)
    # Missing provider never grants Pro. M3 must coordinate subscription locks.
    return checker is not None and checker(db, owner_id) is True


def get_workspace(db: Session, workspace_id: int, *, lock: bool = False) -> Workspace:
    stmt = select(Workspace).where(Workspace.id == workspace_id)
    if lock:
        stmt = stmt.with_for_update()
    workspace = db.scalar(stmt.execution_options(populate_existing=True))
    if workspace is None:
        raise not_found()
    return workspace


def workspace_role(db: Session, workspace: Workspace, actor_id: int) -> str:
    if workspace.owner_id == actor_id:
        return 'owner'
    member = db.get(WorkspaceMember, (workspace.id, actor_id), populate_existing=True)
    if member is None or member.role not in ('editor', 'viewer'):
        raise not_found()
    return member.role


def authorize(request: Request, db: Session, actor_id: int, scope: Scope,
              action: Action, *, export_format: str | None = None) -> Grant:
    """Authorize before content access or mutation; no commit here.

    Shared-space operations lock the same row as membership changes (3.10).
    Keep the transaction open until the protected operation finishes.
    Upload limits, object state and minute accounting remain separate checks.
    """
    if not isinstance(action, Action):
        raise HTTPException(403, 'Forbidden')
    if (scope.workspace_id is None) == (scope.personal_owner_id is None):
        raise not_found()
    if scope.workspace_id is not None:
        workspace = get_workspace(db, scope.workspace_id, lock=True)
        role = workspace_role(db, workspace, actor_id)
        owner_id = workspace.owner_id
        allowed = ROLE_ACTIONS[role]
    else:
        if actor_id != scope.personal_owner_id:
            raise not_found()
        role, owner_id, allowed = 'owner', actor_id, PERSONAL
    if action not in allowed:
        raise HTTPException(403, 'Forbidden')
    pro = active_pro(request, db, owner_id)
    if action in PRO_REQUIRED and not pro:
        raise HTTPException(403, 'Active Pro required')
    if role == 'editor' and not pro and action in {Action.EDIT_TRANSCRIPT, Action.UPLOAD_FILE}:
        raise HTTPException(403, 'Active Pro required')
    grant = Grant(role, owner_id, pro)
    if action == Action.EXPORT_TRANSCRIPT and export_format not in grant.export_formats:
        raise HTTPException(403, 'Export format unavailable')
    return grant


def authorize_object(request: Request, db: Session, actor_id: int, object_id: int,
                     action: Action, *, load_scope: Callable[[Session, int], Scope | None],
                     claimed_workspace_id: int | None = None,
                     export_format: str | None = None) -> Grant:
    """load_scope is a trusted repository function: resolve actual object FK.

    It must lock the object or guarantee immutable scope until operation ends.
    A client workspace ID is only a consistency check, never an authority.
    """
    scope = load_scope(db, object_id)
    if scope is None or (claimed_workspace_id is not None and
                         claimed_workspace_id != scope.workspace_id):
        raise not_found()
    return authorize(request, db, actor_id, scope, action, export_format=export_format)

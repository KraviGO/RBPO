"""Central user authorization (SR-06, SR-07, D-01)."""
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from uuid import UUID

from fastapi import HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import now
from app.models import Account, LoginSession, Membership, Plan, Workspace

bearer = HTTPBearer(auto_error=False, scheme_name="Session")


@dataclass(frozen=True)
class AuthenticatedAccount:
    id: UUID
    email: str


def token_digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def unauthorized() -> HTTPException:
    return HTTPException(401, "Invalid credentials", headers={"WWW-Authenticate": "Bearer"})


def find_account(db: Session, credentials: HTTPAuthorizationCredentials | None) -> AuthenticatedAccount:
    if credentials is not None:
        token = credentials.credentials
        if credentials.scheme.casefold() == "bearer" and len(token) == 43 and token.isascii():
            account = db.execute(
                select(Account.id, Account.email)
                .join(LoginSession, LoginSession.account_id == Account.id)
                .where(
                    LoginSession.token_hash == token_digest(token),
                    LoginSession.expires_at > now(),
                    Account.is_support.is_(False),
                )
            ).one_or_none()
            if account is not None:
                return AuthenticatedAccount(id=account.id, email=account.email)
    raise unauthorized()


def authenticated_account(request: Request) -> AuthenticatedAccount:
    account = getattr(request.state, "authenticated_account", None)
    if account is None:
        raise unauthorized()
    return account


def current_account(request: Request) -> UUID:
    return authenticated_account(request).id


class Action(str, Enum):
    READ_WORKSPACE = "read_workspace"
    READ_TRANSCRIPT = "read"
    EDIT_TRANSCRIPT = "edit"
    UPLOAD_FILE = "upload"
    EXPORT_TRANSCRIPT = "export"
    READ_SOURCE = "read_source"
    READ_VERSIONS = "history"
    READ_JOB = "status"
    DELETE_SOURCE = "delete_source"
    INVITE = "invite"
    REVOKE_INVITE = "revoke_invite"
    REMOVE_MEMBER = "remove_member"
    CHANGE_ROLE = "change_role"
    DELETE_WORKSPACE = "delete_workspace"


READ = frozenset({Action.READ_WORKSPACE, Action.READ_TRANSCRIPT, Action.EXPORT_TRANSCRIPT})
EDITOR = READ | {Action.EDIT_TRANSCRIPT, Action.UPLOAD_FILE, Action.READ_VERSIONS, Action.READ_JOB}
PERSONAL = EDITOR | {Action.READ_SOURCE, Action.DELETE_SOURCE}
OWNER = PERSONAL | {Action.INVITE, Action.REVOKE_INVITE, Action.REMOVE_MEMBER,
                    Action.CHANGE_ROLE, Action.DELETE_WORKSPACE}
ROLE_ACTIONS = {"owner": OWNER, "editor": EDITOR, "viewer": READ}
PRO_REQUIRED = frozenset({Action.INVITE, Action.CHANGE_ROLE})


def has_active_pro(db: Session, owner_id: UUID) -> bool:
    owner = db.get(Account, owner_id, populate_existing=True)
    return owner is not None and owner.pro_until is not None and owner.pro_until > now()


def workspace_plan(db: Session, workspace: Workspace) -> Plan:
    plan = db.get(Plan, "pro" if has_active_pro(db, workspace.owner_id) else "free", populate_existing=True)
    if plan is None:
        raise HTTPException(503, "plan_unavailable")
    return plan


def workspace_role(db: Session, workspace: Workspace, account_id: UUID) -> str:
    actor = db.get(Account, account_id, populate_existing=True)
    if actor is None or actor.is_support:
        raise HTTPException(404, "not_found")
    if workspace.owner_id == account_id:
        return "owner"
    membership = None if workspace.personal else db.get(
        Membership, (workspace.id, account_id), populate_existing=True)
    if membership is None or membership.role not in ("editor", "viewer"):
        raise HTTPException(404, "not_found")
    return membership.role


def require_access(db: Session, workspace: Workspace, account_id: UUID, action: Action | str) -> Plan:
    """Use a server-loaded workspace, in the protected operation's transaction.

    Keep the workspace lock until the operation completes. Existing API string
    actions are supported; unknown actions fail closed. Billing remains separate.
    """
    try:
        action = Action(action)
    except (ValueError, TypeError):
        raise HTTPException(403, "action_forbidden") from None
    workspace = db.scalar(select(Workspace).where(Workspace.id == workspace.id)
                          .with_for_update().execution_options(populate_existing=True))
    if workspace is None:
        raise HTTPException(404, "not_found")
    role = workspace_role(db, workspace, account_id)
    allowed = PERSONAL if workspace.personal else ROLE_ACTIONS[role]
    if action not in allowed:
        raise HTTPException(403, "action_forbidden")
    plan = workspace_plan(db, workspace)
    if plan.code != "pro":
        if action in PRO_REQUIRED or (role == "editor" and action in {Action.EDIT_TRANSCRIPT, Action.UPLOAD_FILE}):
            raise HTTPException(403, "action_forbidden")
    return plan

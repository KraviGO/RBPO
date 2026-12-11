from dataclasses import dataclass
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


def has_active_pro(db: Session, owner_id: UUID) -> bool:
    owner = db.get(Account, owner_id)
    return owner is not None and owner.pro_until is not None and owner.pro_until > now()


def workspace_plan(db: Session, workspace: Workspace) -> Plan:
    return db.get(Plan, "pro" if has_active_pro(db, workspace.owner_id) else "free")


def workspace_role(db: Session, workspace: Workspace, account_id: UUID) -> str:
    if workspace.owner_id == account_id:
        return "owner"
    membership = None if workspace.personal else db.get(Membership, (workspace.id, account_id))
    if membership is None:
        raise HTTPException(404, "not_found")
    return membership.role


def require_access(db: Session, workspace: Workspace, account_id: UUID, action: str) -> Plan:
    role = workspace_role(db, workspace, account_id)
    plan = workspace_plan(db, workspace)
    allowed = {
        "read": {"owner", "editor", "viewer"},
        "history": {"owner", "editor"},
        "status": {"owner", "editor"},
        "upload": {"owner", "editor"} if plan.code == "pro" else {"owner"},
        "edit": {"owner", "editor"} if workspace.personal or plan.code == "pro" else set(),
    }
    if role not in allowed[action]:
        raise HTTPException(403, "action_forbidden")
    return plan

from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine, now
from app.models import Account, LoginSession, Membership, Plan, Workspace

bearer = HTTPBearer(auto_error=False, scheme_name="Session")


def token_digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def current_account(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> UUID:
    if credentials is not None and 1 <= len(credentials.credentials) <= 256:
        with Session(engine()) as db:
            account = db.scalar(
                select(Account.id)
                .join(LoginSession, LoginSession.account_id == Account.id)
                .where(
                    LoginSession.token_hash == token_digest(credentials.credentials),
                    LoginSession.expires_at > now(),
                    Account.is_support.is_(False),
                )
            )
            if account is not None:
                return account
    raise HTTPException(401, "authentication_required", headers={"WWW-Authenticate": "Bearer"})


def workspace_plan(db: Session, workspace: Workspace) -> Plan:
    owner = db.get(Account, workspace.owner_id)
    active_pro = owner.pro_until is not None and owner.pro_until > now()
    return db.get(Plan, "pro" if active_pro else "free")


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

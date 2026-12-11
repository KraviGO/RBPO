"""Default-deny authentication for HTTP API routes (D-01, SR-05, SR-08)."""
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.access import bearer, current_account, find_account
from app.db import engine
from app.support import support_actor


PUBLIC_ROUTES = frozenset({
    ("POST", "/auth/register"),
    ("POST", "/auth/login"),
    ("POST", "/support/login"),
    ("GET", "/tariffs"),
    ("GET", "/health"),
    ("POST", "/billing/webhook"),
    # Static return page after the provider redirect: no order data, no state change (D-03).
    ("GET", "/billing/return"),
})
SUPPORT_ROUTES = frozenset({
    ("GET", "/support/jobs"),
    ("POST", "/support/jobs/{job_id}/retry"),
})


def require_authentication(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    route = request.scope.get("route")
    key = (request.method, route.path) if isinstance(route, APIRoute) else None
    if key in PUBLIC_ROUTES:
        return
    with Session(engine()) as db:
        if key in SUPPORT_ROUTES:
            # Never populate the ordinary user identity for a service session.
            # Service handlers recheck the role in their own transaction.
            support_actor(db, credentials)
            return
        request.state.authenticated_account = find_account(db, credentials)


CurrentUserId = Annotated[UUID, Depends(current_account)]

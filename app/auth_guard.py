"""Default-deny authentication for HTTP API routes (D-01, SR-05)."""
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.access import bearer, current_account, find_account
from app.db import engine


PUBLIC_ROUTES = frozenset({
    ("POST", "/auth/register"),
    ("POST", "/auth/login"),
    ("GET", "/tariffs"),
    ("GET", "/health"),
    ("POST", "/billing/webhook"),
})


def require_authentication(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    route = request.scope.get("route")
    if isinstance(route, APIRoute) and (request.method, route.path) in PUBLIC_ROUTES:
        return
    with Session(engine()) as db:
        request.state.authenticated_account = find_account(db, credentials)


CurrentUserId = Annotated[UUID, Depends(current_account)]

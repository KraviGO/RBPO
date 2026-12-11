"""Default-deny authentication for HTTP API routes (D-01, SR-05)."""
from typing import Annotated

from fastapi import Depends, Request
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials

from app.auth import DB, bearer, get_current_user, unauthorized


# Exact method and registered route path, not a prefix or client-supplied ID.
PUBLIC_ROUTES = frozenset({
    ('POST', '/auth/register'),
    ('POST', '/auth/login'),
    ('GET', '/tariffs'),
    ('GET', '/health'),
})


def require_authentication(
    request: Request,
    db: DB,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    """Install as a global FastAPI dependency before registering routes."""
    route = request.scope.get('route')
    if isinstance(route, APIRoute) and (request.method, route.path) in PUBLIC_ROUTES:
        return

    user = get_current_user(db, credentials)
    # Only the validated session supplies the actor, never query/body/path data.
    request.state.authenticated_user_id = user.id


def get_current_user_id(request: Request) -> int:
    """Fail closed if the global guard did not establish an identity."""
    user_id = getattr(request.state, 'authenticated_user_id', None)
    if user_id is None:
        raise unauthorized()
    return user_id


CurrentUserId = Annotated[int, Depends(get_current_user_id)]

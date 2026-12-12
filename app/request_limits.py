"""Request body size limits applied before a handler reads the body (SR-02, SR-09, SR-11).

Without a limit Starlette keeps the whole body in memory before signature or schema
checks run, so an unauthenticated client could exhaust API memory through public
routes such as the payment webhook, registration or login. Media uploads are exempt:
they stream to disk with their own limit (`TRANSCRIBO_UPLOAD_MAX_BYTES`, D-02).
"""
import re

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.billing.config import billing_settings
from app.config import settings

TOO_LARGE = "payload_too_large"
UPLOAD_ROUTE = re.compile(r"^/workspaces/[^/]+/uploads/?$")
TRANSCRIPT_ROUTE = re.compile(r"^/transcripts/[^/]+/?$")


def body_limit(method: str, path: str) -> int | None:
    """Maximum accepted body size in bytes, or None for routes with their own streaming limit."""
    if method == "POST" and UPLOAD_ROUTE.match(path):
        return None
    if method == "POST" and path.rstrip("/") == "/billing/webhook":
        return billing_settings().payment_webhook_max_bytes
    if method == "PATCH" and TRANSCRIPT_ROUTE.match(path):
        return settings().transcript_edit_max_bytes
    return settings().request_max_bytes


class BodySizeLimit:
    """Pure ASGI middleware: rejects by Content-Length, then counts streamed chunks."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = body_limit(scope["method"], scope["path"])
        if limit is None:
            await self.app(scope, receive, send)
            return

        declared = declared_length(scope)
        if declared is None or declared > limit:
            # Invalid or oversized Content-Length: answer without reading the body.
            await JSONResponse({"detail": TOO_LARGE}, status_code=413)(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # Chunked bodies have no Content-Length. FastAPI and handlers re-raise
                    # HTTPException, so the client gets 413 and the handler never sees the body.
                    raise HTTPException(413, TOO_LARGE)
            return message

        await self.app(scope, limited_receive, send)


def declared_length(scope: Scope) -> int | None:
    """Content-Length as an int, 0 when absent, None when malformed or repeated."""
    values = [value for name, value in scope.get("headers", []) if name == b"content-length"]
    if not values:
        return 0
    if len(values) > 1 or not values[0].isdigit():
        return None
    return int(values[0])

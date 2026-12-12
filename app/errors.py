import logging
import time
import traceback
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.logging_setup import log_event

logger = logging.getLogger("app.errors")

# API responses carry private data (transcripts, orders, balances) and are never meant to be
# rendered, framed or cached by a browser or proxy. Values set by a route take precedence,
# e.g. the payment return page and transcript export headers.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
}
# Swagger UI and ReDoc load scripts and styles, so a deny-all policy would break them.
DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc"})


def apply_security_headers(request: Request, response) -> None:
    for name, value in SECURITY_HEADERS.items():
        if name == "Content-Security-Policy" and request.url.path in DOCS_PATHS:
            continue
        if name not in response.headers:
            response.headers[name] = value


def request_id(request: Request) -> str:
    value = getattr(request.state, "request_id", None)
    if value is None:
        value = request.state.request_id = uuid.uuid4().hex
    return value


def route_of(request: Request) -> str:
    return getattr(request.scope.get("route"), "path", "unmatched")


def frames(error: BaseException) -> list[str]:
    return [f"{frame.filename.rsplit('/', 1)[-1]}:{frame.lineno}:{frame.name}"
            for frame in traceback.extract_tb(error.__traceback__)]


async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": "Invalid request"},
                        headers={"X-Request-ID": request_id(request)})


async def unhandled_error(request: Request, error: Exception) -> JSONResponse:
    log_event(logger, "request.unhandled_error", logging.ERROR, request_id=request_id(request),
              route=route_of(request), exc_type=type(error).__name__, frames=frames(error))
    response = JSONResponse(status_code=500, content={"detail": "internal_error"},
                            headers={"X-Request-ID": request_id(request)})
    # Unhandled errors bypass the HTTP middleware below, so headers are added here too.
    apply_security_headers(request, response)
    return response


def install_error_handling(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(Exception, unhandled_error)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        started = time.monotonic()
        current = request_id(request)
        response = await call_next(request)
        response.headers["X-Request-ID"] = current
        apply_security_headers(request, response)
        log_event(logger, "request.completed", request_id=current, method=request.method,
                  route=route_of(request), status_code=response.status_code,
                  duration_ms=round((time.monotonic() - started) * 1000, 1))
        return response

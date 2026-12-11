import logging
import time
import traceback
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.logging_setup import log_event

logger = logging.getLogger("app.errors")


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
    return JSONResponse(status_code=500, content={"detail": "internal_error"},
                        headers={"X-Request-ID": request_id(request)})


def install_error_handling(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(Exception, unhandled_error)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        started = time.monotonic()
        current = request_id(request)
        response = await call_next(request)
        response.headers["X-Request-ID"] = current
        log_event(logger, "request.completed", request_id=current, method=request.method,
                  route=route_of(request), status_code=response.status_code,
                  duration_ms=round((time.monotonic() - started) * 1000, 1))
        return response

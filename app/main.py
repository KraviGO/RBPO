from contextlib import asynccontextmanager

import anyio
from fastapi import Depends, FastAPI, Request
from fastapi.openapi.docs import (
    get_redoc_html,
    get_swagger_ui_html,
    get_swagger_ui_oauth2_redirect_html,
)
from fastapi.responses import JSONResponse

from app.api import router as media_router
from app.auth import router as auth_router
from app.auth_guard import require_authentication
from app.billing.router import router as billing_router
from app.config import settings
from app.billing.minutes import reserve_retry
from app.support import router as support_router
from app.errors import install_error_handling
from app.logging_setup import configure_logging
from app.request_limits import BodySizeLimit
from app.workspaces import router as workspace_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.upload_slots = anyio.Semaphore(settings().upload_concurrency)
    yield


def install_api_docs(app: FastAPI) -> None:
    # FastAPI's built-in documentation routes do not run the app's dependencies.
    # Register them as API routes so they use the same session check as other routes.
    @app.api_route("/openapi.json", methods=["GET", "HEAD"], include_in_schema=False)
    def openapi_schema(request: Request):
        root_path = request.scope.get("root_path", "").rstrip("/")
        schema = app.openapi()
        if root_path and all(server["url"] != root_path for server in schema.get("servers", [])):
            schema = {**schema, "servers": [{"url": root_path}, *schema.get("servers", [])]}
        return JSONResponse(schema)

    @app.api_route("/docs", methods=["GET", "HEAD"], include_in_schema=False)
    def swagger_ui(request: Request):
        root_path = request.scope.get("root_path", "").rstrip("/")
        return get_swagger_ui_html(
            openapi_url=f"{root_path}/openapi.json",
            title=f"{app.title} - Swagger UI",
            oauth2_redirect_url=f"{root_path}/docs/oauth2-redirect",
        )

    @app.api_route("/redoc", methods=["GET", "HEAD"], include_in_schema=False)
    def redoc(request: Request):
        root_path = request.scope.get("root_path", "").rstrip("/")
        return get_redoc_html(openapi_url=f"{root_path}/openapi.json", title=f"{app.title} - ReDoc")

    @app.api_route("/docs/oauth2-redirect", methods=["GET", "HEAD"], include_in_schema=False)
    def swagger_oauth2_redirect():
        return get_swagger_ui_oauth2_redirect_html()


def create_app() -> FastAPI:
    configure_logging()
    app = FastAPI(
        title="TranscribAI",
        dependencies=[Depends(require_authentication)],
        lifespan=lifespan,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    install_api_docs(app)
    # Added before the error middleware so 413 responses still get request ID, headers and a log entry.
    app.add_middleware(BodySizeLimit)
    install_error_handling(app)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    app.include_router(auth_router)
    app.include_router(media_router)
    app.include_router(workspace_router)
    app.include_router(support_router)
    app.state.reserve_retry_minutes = reserve_retry
    app.include_router(billing_router)
    return app


app = create_app()

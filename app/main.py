from contextlib import asynccontextmanager

import anyio
from fastapi import Depends, FastAPI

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


def create_app() -> FastAPI:
    configure_logging()
    app = FastAPI(title="TranscribAI", dependencies=[Depends(require_authentication)], lifespan=lifespan)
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

from contextlib import asynccontextmanager

import anyio
from fastapi import Depends, FastAPI

from app.api import router as media_router
from app.auth import router as auth_router
from app.auth_guard import require_authentication
from app.config import settings
from app.support import router as support_router
from app.workspaces import router as workspace_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.upload_slots = anyio.Semaphore(settings().upload_concurrency)
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="TranscribAI", dependencies=[Depends(require_authentication)], lifespan=lifespan)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    app.include_router(auth_router)
    app.include_router(media_router)
    app.include_router(workspace_router)
    app.include_router(support_router)
    return app


app = create_app()

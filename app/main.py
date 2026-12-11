import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth import router as auth_router
from app.auth_guard import require_authentication
from app.workspaces import router as workspaces_router


def create_app(database_url: str | None = None) -> FastAPI:
    url = database_url or os.environ['DATABASE_URL']
    engine = create_engine(url, hide_parameters=True, pool_pre_ping=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        title='TranscribAI',
        dependencies=[Depends(require_authentication)],
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    app.include_router(auth_router)
    app.include_router(workspaces_router)
    return app

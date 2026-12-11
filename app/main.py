from contextlib import asynccontextmanager

import anyio
from fastapi import FastAPI

from app.api import router
from app.config import settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.upload_slots = anyio.Semaphore(settings().upload_concurrency)
    yield


app = FastAPI(title="TranscribAI", lifespan=lifespan)
app.include_router(router)


@app.get("/health")
def health():
    return {"status": "ok"}

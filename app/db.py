from datetime import datetime, timezone
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import settings


@lru_cache
def engine():
    return create_engine(settings().database_url, hide_parameters=True, pool_pre_ping=True)


def now() -> datetime:
    return datetime.now(timezone.utc)


def session():
    with Session(engine()) as db:
        yield db

from pathlib import Path
import os
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.billing.config import billing_settings
from app.config import settings
from app.db import engine
from app.main import create_app


@pytest.fixture
def database(monkeypatch, tmp_path):
    url = os.getenv("TRANSCRIBO_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TRANSCRIBO_TEST_DATABASE_URL to run PostgreSQL integration tests.")
    schema = f"test_{uuid4().hex}"
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    isolated = make_url(url).update_query_dict({"options": f"-csearch_path={schema}"})
    monkeypatch.setenv("TRANSCRIBO_DATABASE_URL", isolated.render_as_string(hide_password=False))
    monkeypatch.setenv("TRANSCRIBO_STORAGE", str(tmp_path / "storage"))
    monkeypatch.setenv("TRANSCRIBO_UPLOAD_MAX_BYTES", "65536")
    monkeypatch.setenv("TRANSCRIBO_RECOGNIZER", "stub")
    settings.cache_clear()
    engine.cache_clear()
    try:
        config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        command.upgrade(config, "head")
        yield
    finally:
        engine().dispose()
        engine.cache_clear()
        settings.cache_clear()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@pytest.fixture
def client(database):
    with TestClient(create_app()) as client:
        yield client


@pytest.fixture
def payment_secret(monkeypatch):
    from billing_support import SECRET

    monkeypatch.setenv("TRANSCRIBO_PAYMENT_WEBHOOK_SECRET", SECRET)
    billing_settings.cache_clear()
    yield SECRET
    billing_settings.cache_clear()

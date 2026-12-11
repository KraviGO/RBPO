import json
import logging

from fastapi.testclient import TestClient
from pydantic import BaseModel
import pytest

from app.logging_setup import AllowlistJsonFormatter
from app.main import create_app
from test_media_flow import enqueue, personal
from test_stage3_integration import signed_in
from worker.main import run_once

PASSWORD_MARKER = "password-marker-7f3a"
TEXT_MARKER = "transcript-marker-91c2"
INTERNAL_MARKER = "internal-marker-5d10"


class Probe(BaseModel):
    password: str
    age: int


@pytest.fixture
def probe_client(database):
    app = create_app()

    @app.post("/__probe/validate")
    def validate(data: Probe):
        return {"ok": True}

    @app.get("/__probe/fail")
    def fail():
        raise RuntimeError(f"{INTERNAL_MARKER} SELECT text FROM transcripts WHERE text='{TEXT_MARKER}' /srv/app/db.py")

    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def logs_of(caplog) -> list[dict]:
    formatter = AllowlistJsonFormatter()
    return [json.loads(formatter.format(record)) for record in caplog.records]


def test_validation_error_does_not_echo_input(probe_client, caplog):
    caplog.set_level(logging.INFO)
    _, user = signed_in(probe_client, "probe@example.com")
    response = probe_client.post("/__probe/validate", headers=user, json={"password": PASSWORD_MARKER, "age": "x"})
    assert (response.status_code, response.json()) == (422, {"detail": "Invalid request"})
    assert len(response.headers["X-Request-ID"]) == 32
    assert PASSWORD_MARKER not in response.text
    assert PASSWORD_MARKER not in json.dumps(logs_of(caplog))


def test_internal_error_hides_details_and_is_traceable(probe_client, caplog):
    caplog.set_level(logging.INFO)
    _, user = signed_in(probe_client, "probe@example.com")
    response = probe_client.get("/__probe/fail", headers=user)
    assert (response.status_code, response.json()) == (500, {"detail": "internal_error"})
    for marker in (INTERNAL_MARKER, TEXT_MARKER, "SELECT", "Traceback", "/srv/app"):
        assert marker not in response.text
    entries = logs_of(caplog)
    dumped = json.dumps(entries)
    assert INTERNAL_MARKER not in dumped and TEXT_MARKER not in dumped
    errors = [entry for entry in entries if entry["event"] == "request.unhandled_error"]
    assert errors[0]["request_id"] == response.headers["X-Request-ID"]
    assert errors[0]["exc_type"] == "RuntimeError"


def test_every_response_carries_request_id(client):
    for response in (client.get("/health"), client.get("/jobs/not-a-uuid"), client.get("/missing")):
        assert len(response.headers["X-Request-ID"]) == 32


def test_credentials_and_transcript_text_stay_out_of_logs(client, caplog):
    caplog.set_level(logging.DEBUG)
    password = "Synthetic-password-" + PASSWORD_MARKER
    client.post("/auth/register", json={"email": "user@example.com", "password": password})
    token = client.post("/auth/login", json={"email": "user@example.com", "password": password}).json()["access_token"]
    user = {"Authorization": f"Bearer {token}"}
    job = enqueue(client, user, personal(client, user))
    assert run_once()
    edit = client.patch(f"/transcripts/{job}", headers=user, json={"expected_version": 1, "texts": [TEXT_MARKER]})
    assert edit.status_code == 200
    dumped = json.dumps(logs_of(caplog))
    for marker in (PASSWORD_MARKER, token, TEXT_MARKER, "Учебная расшифровка"):
        assert marker not in dumped


def test_foreign_log_records_lose_free_text(caplog):
    caplog.set_level(logging.INFO)
    logging.getLogger("sqlalchemy.engine").warning("password=%s", PASSWORD_MARKER)
    entry = logs_of(caplog)[-1]
    assert entry["event"] == "external_log"
    assert PASSWORD_MARKER not in json.dumps(entry)

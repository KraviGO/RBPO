"""F-08: request bodies are bounded before handlers read them (found during DAST review, S12)."""
import json

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.billing.config import billing_settings
from app.billing.models import PaymentEvent
from app.db import engine
from billing_support import notification, place_order, signed
from test_stage3_integration import signed_in

WEBHOOK_LIMIT = 16 * 1024


def events() -> int:
    with Session(engine()) as db:
        return db.scalar(select(func.count()).select_from(PaymentEvent))


def plan_of(client, user) -> str:
    return client.get("/billing/me", headers=user).json()["plan"]


def padded(body: bytes, size: int) -> bytes:
    # Trailing whitespace keeps the JSON valid, so only the size differs between cases.
    return body + b" " * (size - len(body))


def test_signed_webhook_at_limit_is_processed(client, payment_secret):
    _, user = signed_in(client, "limit-ok@example.com")
    body = padded(notification(place_order(client, user)), WEBHOOK_LIMIT)
    response = client.post("/billing/webhook", content=body, headers=signed(body))
    assert (response.status_code, response.json()) == (200, {"result": "accepted"})
    assert plan_of(client, user) == "pro"


def test_signed_webhook_over_limit_is_rejected_unread(client, payment_secret):
    assert billing_settings().payment_webhook_max_bytes == WEBHOOK_LIMIT
    _, user = signed_in(client, "limit-over@example.com")
    order = place_order(client, user)
    body = padded(notification(order), WEBHOOK_LIMIT + 1)
    response = client.post("/billing/webhook", content=body, headers=signed(body))
    assert (response.status_code, response.json()) == (413, {"detail": "payload_too_large"})
    assert len(response.headers["X-Request-ID"]) == 32
    assert events() == 0
    assert plan_of(client, user) == "free"
    assert client.get(f"/billing/orders/{order['order_id']}", headers=user).json()["status"] == "created"


def test_chunked_webhook_over_limit_is_rejected(client, payment_secret):
    _, user = signed_in(client, "limit-chunked@example.com")
    body = padded(notification(place_order(client, user)), WEBHOOK_LIMIT * 4)

    def chunks():
        # A generator body is sent with Transfer-Encoding: chunked and no Content-Length.
        for start in range(0, len(body), 4096):
            yield body[start:start + 4096]

    response = client.post("/billing/webhook", content=chunks(), headers=signed(body))
    assert response.status_code == 413
    assert events() == 0
    assert plan_of(client, user) == "free"


def test_unsigned_oversized_webhook_is_rejected_before_signature_check(client, payment_secret):
    response = client.post("/billing/webhook", content=b"x" * (1024 * 1024),
                           headers={"Content-Type": "application/json"})
    assert (response.status_code, response.json()) == (413, {"detail": "payload_too_large"})
    assert events() == 0


def test_public_json_routes_are_bounded(client):
    oversized = json.dumps({"email": "big@example.com", "password": "p" * (70 * 1024)}).encode()
    for path in ("/auth/register", "/auth/login"):
        response = client.post(path, content=oversized, headers={"Content-Type": "application/json"})
        assert (response.status_code, response.json()) == (413, {"detail": "payload_too_large"}), path
        assert "p" * 64 not in response.text
    normal = client.post("/auth/register", json={"email": "small@example.com", "password": "correct horse battery"})
    assert normal.status_code == 201


def test_upload_route_keeps_its_own_streaming_limit(client):
    # The upload limit in tests is 64 KiB (conftest); the generic JSON limit must not replace it.
    _, user = signed_in(client, "upload-limit@example.com")
    workspace = client.get("/workspaces/personal", headers=user).json()["id"]
    response = client.post(f"/workspaces/{workspace}/uploads", content=b"\0" * (65536 + 1),
                           headers={**user, "Content-Type": "application/octet-stream"})
    assert (response.status_code, response.json()) == (413, {"detail": "file_too_large"})

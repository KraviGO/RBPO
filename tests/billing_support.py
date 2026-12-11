import json
import time
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.billing.models import Order
from app.billing.signature import sign
from app.db import engine

SECRET = "billing-test-secret-0123456789abcdef"


def signed(body: bytes, timestamp: int | None = None, secret: str = SECRET) -> dict:
    ts = str(int(time.time()) if timestamp is None else timestamp)
    return {"Content-Type": "application/json", "X-Payment-Timestamp": ts,
            "X-Payment-Signature": sign(secret.encode(), ts, body)}


def provider_session(order_id: str) -> str:
    with Session(engine()) as db:
        return db.scalar(select(Order.provider_session_id).where(Order.id == uuid.UUID(order_id)))


def notification(order: dict, **overrides) -> bytes:
    payload = {
        "event_id": str(uuid.uuid4()),
        "order_id": str(order["order_id"]),
        "session_id": provider_session(str(order["order_id"])),
        "amount": order["amount"],
        "currency": order["currency"],
        "plan": order["plan"],
        "status": "succeeded",
    }
    payload.update(overrides)
    return json.dumps(payload).encode()


def place_order(client, user) -> dict:
    response = client.post("/billing/orders", json={"plan": "pro"}, headers=user)
    assert response.status_code == 201, response.text
    return response.json()

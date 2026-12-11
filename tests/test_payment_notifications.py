import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import time
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.billing.config import billing_settings
from app.billing.models import Order, PaymentEvent
from app.billing.payments import process_notification
from app.db import engine, now
from app.logging_setup import AllowlistJsonFormatter
from app.models import Account
from billing_support import SECRET, notification, place_order, provider_session, signed
from test_stage3_integration import signed_in

pytestmark = pytest.mark.usefixtures("payment_secret")


def state(account_id):
    with Session(engine()) as db:
        pro_until = db.scalar(select(Account.pro_until).where(Account.id == UUID(account_id)))
        statuses = sorted(db.scalars(select(Order.status).where(Order.account_id == UUID(account_id))))
        events = db.scalar(select(func.count()).select_from(PaymentEvent))
    return pro_until, statuses, events


def deliver(client, body, headers):
    return client.post("/billing/webhook", content=body, headers=headers)


def assert_days_ahead(moment, days):
    assert abs((moment - (now() + timedelta(days=days))).total_seconds()) < 60


def test_valid_notification_activates_pro_for_30_days(client):
    account_id, user = signed_in(client, "payer@example.com")
    order = place_order(client, user)
    body = notification(order)
    response = deliver(client, body, signed(body))
    assert response.status_code == 200
    assert response.json() == {"result": "accepted"}
    pro_until, statuses, events = state(account_id)
    assert_days_ahead(pro_until, 30)
    assert (statuses, events) == (["paid"], 1)
    me = client.get("/billing/me", headers=user).json()
    assert (me["plan"], me["limit"], me["available"]) == ("pro", 600, 600)


def test_unauthenticated_notifications_do_not_change_state(client):
    account_id, user = signed_in(client, "payer@example.com")
    order = place_order(client, user)
    body = notification(order)
    ts = int(time.time())
    attempts = [
        {"Content-Type": "application/json"},
        signed(body, secret="another-secret-0123456789abcdefghij"),
        signed(body, ts - 301),
        signed(body, ts + 301),
        {**signed(body), "X-Payment-Timestamp": "not-a-number"},
    ]
    for headers in attempts:
        response = deliver(client, body, headers)
        assert response.status_code == 401
        assert response.json() == {"result": "unauthenticated"}
    tampered = body.replace(b'"amount": 29900', b'"amount": 1')
    assert deliver(client, tampered, signed(body)).status_code == 401
    assert state(account_id) == (None, ["created"], 0)


def test_repeated_notification_extends_once(client):
    account_id, user = signed_in(client, "payer@example.com")
    order = place_order(client, user)
    body = notification(order)
    headers = signed(body)
    assert deliver(client, body, headers).json() == {"result": "accepted"}
    second = deliver(client, body, headers)
    assert (second.status_code, second.json()) == (200, {"result": "duplicate"})
    pro_until, statuses, events = state(account_id)
    assert_days_ahead(pro_until, 30)
    assert (statuses, events) == (["paid"], 1)


def test_concurrent_duplicate_notifications_extend_once(client):
    account_id, user = signed_in(client, "payer@example.com")
    order = place_order(client, user)
    body = notification(order)
    headers = signed(body)

    def attempt(_):
        with Session(engine()) as db:
            return process_notification(
                db, billing_settings(), body=body, timestamp=headers["X-Payment-Timestamp"],
                signature=headers["X-Payment-Signature"], moment=now(), request_id="concurrent",
            ).result

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert sorted(results) == ["accepted"] + ["duplicate"] * 7
    pro_until, statuses, events = state(account_id)
    assert_days_ahead(pro_until, 30)
    assert (statuses, events) == (["paid"], 1)


def test_mismatched_notifications_are_rejected_and_recorded(client):
    account_id, user = signed_in(client, "payer@example.com")
    other_id, other = signed_in(client, "other@example.com")
    order = place_order(client, user)
    other_order = place_order(client, other)
    cases = {
        "amount_mismatch": {"amount": 100},
        "currency_mismatch": {"currency": "USD"},
        "plan_mismatch": {"plan": "free"},
        "payment_not_succeeded": {"status": "failed"},
        "session_mismatch": {"session_id": provider_session(str(other_order["order_id"]))},
        "order_unknown": {"order_id": str(uuid4())},
    }
    for reason, overrides in cases.items():
        body = notification(order, **overrides)
        response = deliver(client, body, signed(body))
        assert (response.status_code, response.json()) == (409, {"result": "rejected", "reason": reason})
    assert state(account_id)[:2] == (None, ["created"])
    assert state(other_id)[:2] == (None, ["created"])
    with Session(engine()) as db:
        reasons = db.scalars(select(PaymentEvent.reason).where(PaymentEvent.result == "rejected")).all()
    assert sorted(reasons) == sorted(cases)


def test_second_payment_for_paid_order_is_rejected(client):
    account_id, user = signed_in(client, "payer@example.com")
    order = place_order(client, user)
    first, second = notification(order), notification(order)
    assert deliver(client, first, signed(first)).status_code == 200
    response = deliver(client, second, signed(second))
    assert (response.status_code, response.json()["reason"]) == (409, "order_not_payable")
    pro_until, _, events = state(account_id)
    assert_days_ahead(pro_until, 30)
    assert events == 2


def test_renewal_extends_from_current_end(client):
    account_id, user = signed_in(client, "payer@example.com")
    for _ in range(2):
        body = notification(place_order(client, user))
        assert deliver(client, body, signed(body)).status_code == 200
    pro_until, statuses, _ = state(account_id)
    assert_days_ahead(pro_until, 60)
    assert statuses == ["paid", "paid"]


def test_return_page_does_not_activate_subscription(client):
    account_id, user = signed_in(client, "payer@example.com")
    order = place_order(client, user)
    for headers in (user, {}):
        response = client.get("/billing/return", params={"order_id": order["order_id"], "status": "succeeded"}, headers=headers)
        assert response.status_code == 200
    assert state(account_id) == (None, ["created"], 0)
    assert client.get(f"/billing/orders/{order['order_id']}", headers=user).json()["status"] == "created"


def test_return_page_opens_without_token_after_provider_redirect(client):
    response = client.get("/billing/return", params={"order_id": str(uuid4())})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    # A stale or foreign token on the browser side must not break the public page.
    assert client.get("/billing/return", headers={"Authorization": "Bearer invalid"}).status_code == 200


def test_return_page_reveals_nothing_about_orders(client):
    _, user = signed_in(client, "payer@example.com")
    order = place_order(client, user)
    probe = "<script>alert(1)</script>"
    pages = {
        client.get("/billing/return", params={"order_id": order["order_id"], "status": "succeeded"}).text,
        client.get("/billing/return", params={"order_id": str(uuid4())}).text,
        client.get("/billing/return", params={"order_id": "not-a-uuid", "status": probe}).text,
        client.get("/billing/return").text,
    }
    # Same page for an existing, unknown or malformed order: no existence oracle, no reflection.
    assert len(pages) == 1
    page = pages.pop()
    for leaked in (order["order_id"], "29900", "299.00", "payer@example.com", "created", probe):
        assert leaked not in page


def test_order_price_is_set_by_server(client):
    _, user = signed_in(client, "payer@example.com")
    response = client.post("/billing/orders", json={"plan": "pro", "amount": 1}, headers=user)
    assert response.status_code == 422
    order = place_order(client, user)
    assert (order["amount"], order["currency"]) == (29900, "RUB")


def test_orders_are_private_and_require_login(client):
    _, user = signed_in(client, "payer@example.com")
    _, other = signed_in(client, "other@example.com")
    order = place_order(client, user)
    assert client.get(f"/billing/orders/{order['order_id']}", headers=other).status_code == 404
    assert client.get(f"/billing/orders/{order['order_id']}").status_code == 401
    assert client.post("/billing/orders", json={"plan": "pro"}).status_code == 401


def test_webhook_without_configured_secret_is_unavailable(client, monkeypatch):
    _, user = signed_in(client, "payer@example.com")
    body = notification(place_order(client, user))
    monkeypatch.setenv("TRANSCRIBO_PAYMENT_WEBHOOK_SECRET", "short")
    billing_settings.cache_clear()
    assert deliver(client, body, signed(body)).status_code == 503


def test_payment_logs_keep_reason_without_secrets(client, caplog):
    caplog.set_level(logging.INFO)
    _, user = signed_in(client, "payer@example.com")
    order = place_order(client, user)
    body = notification(order)
    forged = deliver(client, body, {**signed(body), "X-Payment-Signature": "forged-signature-marker"})
    mismatched = notification(order, amount=1)
    valid = signed(mismatched)
    rejected = deliver(client, mismatched, valid)
    formatter = AllowlistJsonFormatter()
    logs = "\n".join(formatter.format(record) for record in caplog.records)
    for secret in ("forged-signature-marker", valid["X-Payment-Signature"], SECRET):
        assert secret not in logs
    assert f'"request_id": "{forged.headers["X-Request-ID"]}"' in logs
    assert '"reason": "signature_invalid"' in logs
    assert f'"request_id": "{rejected.headers["X-Request-ID"]}"' in logs
    assert '"reason": "amount_mismatch"' in logs

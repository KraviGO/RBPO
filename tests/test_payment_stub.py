import hashlib
import hmac
import time

import pytest
from fastapi.testclient import TestClient

SECRET = "stub-test-secret-0123456789abcdefgh"


@pytest.fixture
def stub(monkeypatch):
    import payment_stub.main as stub_module

    monkeypatch.setattr(stub_module, "SECRET", SECRET)
    monkeypatch.setattr(stub_module, "WEBHOOK_URL", "http://api.test/billing/webhook")
    monkeypatch.setattr(stub_module, "ALLOWED_RETURN_ORIGIN", "http://api.test")
    sent = []

    def fake_post(url, content, headers, timeout):
        sent.append((url, content, headers))

    monkeypatch.setattr(stub_module.httpx, "post", fake_post)
    return TestClient(stub_module.app), sent


FORM = {
    "session_id": "sess-1",
    "order_id": "order-1",
    "amount": "29900",
    "currency": "RUB",
    "plan": "pro",
    "return_url": "http://api.test/billing/return?order_id=order-1",
}


def test_pay_sends_signed_notification(stub):
    client, sent = stub
    before = int(time.time())
    response = client.post("/checkout/pay", data={**FORM, "outcome": "succeeded"}, follow_redirects=False)
    after = time.time()
    assert response.status_code == 303
    assert response.headers["location"] == FORM["return_url"]
    url, body, headers = sent[0]
    assert url == "http://api.test/billing/webhook"
    timestamp = headers["X-Payment-Timestamp"]
    expected = hmac.new(SECRET.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert hmac.compare_digest(expected, headers["X-Payment-Signature"])
    assert before <= int(timestamp) <= after
    assert b'"status":"succeeded"' in body


def test_return_url_outside_api_is_refused(stub):
    client, sent = stub
    data = {**FORM, "return_url": "https://evil.example/phish", "outcome": "succeeded"}
    assert client.get("/checkout", params=data).status_code == 400
    assert client.post("/checkout/pay", data=data).status_code == 400
    assert sent == []


def test_checkout_page_escapes_parameters(stub):
    client, _ = stub
    response = client.get("/checkout", params={**FORM, "order_id": "<script>alert(1)</script>"})
    assert response.status_code == 200
    assert "<script>" not in response.text
    assert "&lt;script&gt;" in response.text


def test_missing_secret_blocks_payment(stub, monkeypatch):
    import payment_stub.main as stub_module

    client, sent = stub
    monkeypatch.setattr(stub_module, "SECRET", "short")
    response = client.post("/checkout/pay", data={**FORM, "outcome": "succeeded"})
    assert response.status_code == 500
    assert sent == []

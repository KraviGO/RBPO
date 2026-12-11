import hashlib
import hmac
import html
import json
import os
import time
import uuid
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Form, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse

SECRET = os.environ.get("TRANSCRIBO_PAYMENT_WEBHOOK_SECRET", "")
WEBHOOK_URL = os.environ.get("TRANSCRIBO_PAYMENT_WEBHOOK_URL", "http://127.0.0.1:8000/billing/webhook")
ALLOWED_RETURN_ORIGIN = os.environ.get("TRANSCRIBO_PAYMENT_RETURN_ORIGIN", "http://127.0.0.1:8000")

app = FastAPI(title="Payment provider stub", docs_url=None, redoc_url=None, openapi_url=None)


def _secret() -> bytes:
    if len(SECRET) < 32:
        raise HTTPException(status_code=500, detail="provider_not_configured")
    return SECRET.encode()


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _check_return_url(return_url: str) -> None:
    if _origin(return_url) != _origin(ALLOWED_RETURN_ORIGIN):
        raise HTTPException(status_code=400, detail="return_url_not_allowed")


def build_notification(session_id: str, order_id: str, amount: int, currency: str, plan: str, status: str) -> tuple[bytes, dict]:
    body = json.dumps(
        {
            "event_id": str(uuid.uuid4()),
            "order_id": order_id,
            "session_id": session_id,
            "amount": amount,
            "currency": currency,
            "plan": plan,
            "status": status,
        },
        separators=(",", ":"),
    ).encode()
    timestamp = str(int(time.time()))
    signature = hmac.new(_secret(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return body, {"Content-Type": "application/json", "X-Payment-Timestamp": timestamp, "X-Payment-Signature": signature}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/checkout", response_class=HTMLResponse)
def checkout(
    session_id: str = Query(max_length=64),
    order_id: str = Query(max_length=64),
    amount: int = Query(ge=0),
    currency: str = Query(max_length=3),
    plan: str = Query(max_length=16),
    return_url: str = Query(max_length=512),
):
    _check_return_url(return_url)
    fields = {"session_id": session_id, "order_id": order_id, "amount": amount, "currency": currency, "plan": plan, "return_url": return_url}
    hidden = "".join(f'<input type="hidden" name="{name}" value="{html.escape(str(value), quote=True)}">' for name, value in fields.items())
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Учебная оплата</title></head>
<body>
<h1>Учебный платёжный провайдер</h1>
<p>Заказ {html.escape(order_id)}: тариф {html.escape(plan)}, {amount / 100:.2f} {html.escape(currency)}</p>
<form method="post" action="/checkout/pay">{hidden}
<button name="outcome" value="succeeded">Оплатить</button>
<button name="outcome" value="failed">Отказаться</button>
</form>
</body></html>"""


@app.post("/checkout/pay")
def pay(
    session_id: str = Form(max_length=64),
    order_id: str = Form(max_length=64),
    amount: int = Form(ge=0),
    currency: str = Form(max_length=3),
    plan: str = Form(max_length=16),
    return_url: str = Form(max_length=512),
    outcome: str = Form(pattern="^(succeeded|failed)$"),
):
    _check_return_url(return_url)
    body, headers = build_notification(session_id, order_id, amount, currency, plan, outcome)
    try:
        httpx.post(WEBHOOK_URL, content=body, headers=headers, timeout=5.0)
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="webhook_delivery_failed")
    return RedirectResponse(return_url, status_code=303)

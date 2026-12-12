"""Сквозная проверка поднятого стенда TranscribAI.

Использует только стандартную библиотеку, поэтому запускается на хосте без установки проекта:
    python3 -I scripts/smoke_stack.py [--expect-stub]
Порты берутся из TRANSCRIBO_API_PORT и TRANSCRIBO_PAYMENT_PORT (как в compose.yaml, по умолчанию
8000 и 8081); полный адрес можно задать через TRANSCRIBO_SMOKE_API и TRANSCRIBO_SMOKE_PAYMENT.
С --expect-stub экспорт должен содержать текст заглушки (стенд с TRANSCRIBO_RECOGNIZER=stub);
без флага проверяется только успешный экспорт, потому что модель распознаёт тон по-разному.

Проверяется: API и провайдер отвечают; регистрация и вход; загрузка записи, обработка
обработчиком и экспорт TXT; оплата Pro через учебного провайдера (подписанное уведомление
проходит по внутренней сети стенда и активирует тариф), страница возврата открывается
без токена. Пароли и токены не печатаются.
"""

from __future__ import annotations

import html.parser
import io
import json
import math
import os
import argparse
import secrets
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave

API = os.environ.get(
    "TRANSCRIBO_SMOKE_API", f"http://127.0.0.1:{os.environ.get('TRANSCRIBO_API_PORT', '8000')}"
).rstrip("/")
PAYMENT = os.environ.get(
    "TRANSCRIBO_SMOKE_PAYMENT", f"http://127.0.0.1:{os.environ.get('TRANSCRIBO_PAYMENT_PORT', '8081')}"
).rstrip("/")
TIMEOUT = 10


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


opener = urllib.request.build_opener(NoRedirect)


def request(method: str, url: str, *, token: str | None = None, body: bytes | None = None,
            content_type: str | None = None) -> tuple[int, dict[str, str], bytes]:
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(req, timeout=TIMEOUT) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


def call_json(method: str, url: str, expected: int, **kwargs) -> dict:
    if "payload" in kwargs:
        kwargs["body"] = json.dumps(kwargs.pop("payload")).encode()
        kwargs["content_type"] = "application/json"
    status, _, body = request(method, url, **kwargs)
    path = urllib.parse.urlsplit(url).path
    if status != expected:
        raise AssertionError(f"{method} {path}: expected {expected}, got {status}")
    return json.loads(body) if body else {}


def wait_health(url: str, seconds: int = 60) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            if call_json("GET", url, 200).get("status") == "ok":
                return
        except (OSError, AssertionError, ValueError):
            pass
        if time.monotonic() > deadline:
            raise AssertionError(f"{url} did not become healthy in {seconds}s")
        time.sleep(1)


def sample_wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
            for i in range(int(seconds * rate))
        )
        output.writeframes(frames)
    return buffer.getvalue()


class FormFields(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "input" and data.get("type") == "hidden" and data.get("name"):
            self.fields[data["name"]] = data.get("value") or ""


def step(name: str) -> None:
    print(f"[ok] {name}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="End-to-end check of a running TranscribAI stand.")
    parser.add_argument("--expect-stub", action="store_true", help="require the stub transcript text")
    args = parser.parse_args()

    wait_health(f"{API}/health")
    step("API /health")
    wait_health(f"{PAYMENT}/health")
    step("payment provider /health")

    status, _, _ = request("GET", f"{API}/workspaces/personal")
    assert status == 401, f"anonymous request must be rejected, got {status}"
    step("anonymous request rejected (401)")

    email = f"smoke-{secrets.token_hex(6)}@example.com"
    password = secrets.token_urlsafe(18)
    call_json("POST", f"{API}/auth/register", 201, payload={"email": email, "password": password})
    token = call_json("POST", f"{API}/auth/login", 200,
                      payload={"email": email, "password": password})["access_token"]
    step("register and login")

    workspace = call_json("GET", f"{API}/workspaces/personal", 200, token=token)["id"]
    job = call_json("POST", f"{API}/workspaces/{workspace}/uploads", 202, token=token,
                    body=sample_wav(), content_type="application/octet-stream")["id"]
    step("upload accepted (202)")

    deadline = time.monotonic() + 180
    while True:
        state = call_json("GET", f"{API}/jobs/{job}", 200, token=token)["status"]
        if state == "ready":
            break
        if state == "error" or time.monotonic() > deadline:
            raise AssertionError(f"job finished with status {state!r}")
        time.sleep(1)
    step("worker processed job (ready)")

    status, _, text = request("GET", f"{API}/transcripts/{job}/export/txt", token=token)
    assert status == 200, f"export failed: {status}"
    if args.expect_stub:
        assert "Учебная расшифровка".encode() in text, "export does not contain the stub transcript"
    step("TXT export" + (" (stub text)" if args.expect_stub else ""))

    assert call_json("GET", f"{API}/billing/me", 200, token=token)["plan"] == "free"
    order = call_json("POST", f"{API}/billing/orders", 201, token=token, payload={"plan": "pro"})
    payment_url = order["payment_url"]
    assert payment_url.startswith(f"{PAYMENT}/checkout?"), "payment_url must point to the provider"
    status, _, page = request("GET", payment_url)
    assert status == 200, f"checkout page: {status}"
    form = FormFields()
    form.feed(page.decode())
    form.fields["outcome"] = "succeeded"
    status, headers, _ = request("POST", f"{PAYMENT}/checkout/pay",
                                 body=urllib.parse.urlencode(form.fields).encode(),
                                 content_type="application/x-www-form-urlencoded")
    assert status == 303, f"provider did not deliver the notification: {status}"
    location = headers.get("location", headers.get("Location", ""))
    assert location.startswith(f"{API}/billing/return"), "provider must redirect back to the API"
    status, _, _ = request("GET", location)
    assert status == 200, f"return page must open without a token, got {status}"
    step("return page opens without token")
    assert call_json("GET", f"{API}/billing/me", 200, token=token)["plan"] == "pro"
    assert call_json("GET", f"{API}/billing/orders/{order['order_id']}", 200,
                     token=token)["status"] == "paid"
    step("signed payment notification activated Pro")

    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as error:
        print(f"SMOKE FAILED: {error}", file=sys.stderr)
        sys.exit(1)

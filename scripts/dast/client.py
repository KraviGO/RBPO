"""Minimal HTTP and test-data helpers for the DAST stand (standard library only)."""
import hashlib
import hmac
import http.client
import io
import json
import math
import struct
import time
import uuid
import wave
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit


@dataclass
class Reply:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self):
        return json.loads(self.body)

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


class Api:
    def __init__(self, base: str, timeout: float = 60):
        parts = urlsplit(base)
        if parts.scheme != "http" or not parts.hostname:
            raise SystemExit(f"Only a plain-HTTP local stand is supported: {base!r}")
        self.host, self.port, self.timeout = parts.hostname, parts.port or 80, timeout

    def request(self, method: str, path: str, *, token: str | None = None, json_body=None,
                body: bytes | None = None, chunks=None, headers: dict | None = None) -> Reply:
        sent = dict(headers or {})
        if token is not None:
            sent["Authorization"] = f"Bearer {token}"
        if json_body is not None:
            body = json.dumps(json_body).encode()
            sent.setdefault("Content-Type", "application/json")
        connection = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            if chunks is not None:
                connection.request(method, path, body=chunks, headers=sent, encode_chunked=True)
            else:
                connection.request(method, path, body=body, headers=sent)
            response = connection.getresponse()
            return Reply(response.status, {k.lower(): v for k, v in response.getheaders()}, response.read())
        finally:
            connection.close()

    def register_and_login(self, email: str, password: str) -> str:
        created = self.request("POST", "/auth/register", json_body={"email": email, "password": password})
        if created.status != 201:
            raise SystemExit(f"Registration failed for {email}: HTTP {created.status}")
        return self.login(email, password)

    def login(self, email: str, password: str) -> str:
        reply = self.request("POST", "/auth/login", json_body={"email": email, "password": password})
        if reply.status != 200:
            raise SystemExit(f"Login failed for {email}: HTTP {reply.status}")
        return reply.json()["access_token"]

    def personal_workspace(self, token: str) -> str:
        return self.request("GET", "/workspaces/personal", token=token).json()["id"]

    def upload_tone(self, token: str, workspace_id: str) -> str:
        reply = self.request("POST", f"/workspaces/{workspace_id}/uploads", token=token, body=tone_wav(),
                             headers={"Content-Type": "application/octet-stream"})
        if reply.status != 202:
            raise SystemExit(f"Upload failed: HTTP {reply.status} {reply.text[:200]}")
        return reply.json()["id"]

    def wait_ready(self, token: str, job_id: str, seconds: float = 90) -> str:
        deadline = time.monotonic() + seconds
        status = "unknown"
        while time.monotonic() < deadline:
            status = self.request("GET", f"/jobs/{job_id}", token=token).json()["status"]
            if status in ("ready", "error"):
                return status
            time.sleep(1)
        return status


def tone_wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    """A generated 440 Hz tone: no real voice recordings on the stand."""
    frames = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
                      for i in range(int(seconds * rate)))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(frames)
    return buffer.getvalue()


def read_env_file(path: str) -> dict[str, str]:
    values = {}
    with open(path, encoding="utf-8") as source:
        for line in source:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                name, value = line.split("=", 1)
                values[name.strip()] = value.strip()
    return values


def session_of(order: dict) -> str:
    """Provider session from the checkout URL the API returns to the order owner."""
    return parse_qs(urlsplit(order["payment_url"]).query)["session_id"][0]


def notification(order: dict, **overrides) -> bytes:
    payload = {
        "event_id": str(uuid.uuid4()),
        "order_id": str(order["order_id"]),
        "session_id": session_of(order),
        "amount": order["amount"],
        "currency": order["currency"],
        "plan": order["plan"],
        "status": "succeeded",
    }
    payload.update(overrides)
    return json.dumps(payload, separators=(",", ":")).encode()


def signed_headers(secret: str, body: bytes, timestamp: int | None = None) -> dict[str, str]:
    ts = str(int(time.time()) if timestamp is None else timestamp)
    signature = hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return {"Content-Type": "application/json", "X-Payment-Timestamp": ts, "X-Payment-Signature": signature}

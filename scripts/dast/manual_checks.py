"""Targeted runtime checks on the DAST stand for behaviour ZAP does not report as alerts.

ZAP passive and active rules do not know the product's access policy, payment protocol or
logging rules, so a clean ZAP report says nothing about them. Each MC-* check sends real
requests to the running images and compares the observed response and state with SR/T.

Exit code: 0 when every check passes, 1 otherwise. Results: manual-checks.json and .md.
"""
import argparse
import json
import secrets
import subprocess
import sys
import time
import uuid
from pathlib import Path

from client import Api, notification, read_env_file, signed_headers

LEAK_PATTERNS = ("Traceback", 'File "', "sqlalchemy", "psycopg", "site-packages", "/app/", "uvicorn")
CLOSED_ROUTES = ("/auth/me", "/billing/me", "/workspaces/personal", f"/jobs/{uuid.uuid4()}",
                 f"/transcripts/{uuid.uuid4()}", f"/billing/orders/{uuid.uuid4()}", "/support/jobs")
# Not in the SR-05 list of open routes; reported as observations, the team decides (F-10).
UNLISTED_PUBLIC = ("/openapi.json", "/docs", "/redoc", "/no-such-route")


class Checks:
    def __init__(self, api: Api, webhook_secret: str):
        self.api = api
        self.secret = webhook_secret
        self.results: list[dict] = []
        self.markers: dict[str, str] = {"webhook secret": webhook_secret}

    def record(self, check_id: str, title: str, links: str, expected: str, observations: list[tuple[str, bool | None]]):
        # ok=None marks an observation that is recorded for triage but is not a pass/fail criterion.
        passed = all(ok for _, ok in observations if ok is not None)
        self.results.append({
            "id": check_id, "title": title, "links": links, "expected": expected, "passed": passed,
            "observations": [{"observation": text, "ok": ok} for text, ok in observations],
        })
        print(f"{'PASS' if passed else 'FAIL'} {check_id} {title}")

    def account(self, label: str) -> tuple[str, str]:
        email = f"mc-{label}-{secrets.token_hex(4)}@example.com"
        password = f"pw-{label}-{secrets.token_hex(8)}"
        self.markers[f"password {label}"] = password
        token = self.api.register_and_login(email, password)
        self.markers[f"token {label}"] = token
        return email, token

    def run(self) -> None:
        _, self.token_a = self.account("a")
        _, self.token_b = self.account("b")
        self.anonymous_closed_routes()
        self.authenticated_routes()
        self.object_isolation()
        self.return_page()
        self.webhook_protocol()
        self.body_limits()
        self.error_responses()
        self.security_headers()

    def anonymous_closed_routes(self):
        observations = []
        for path in CLOSED_ROUTES:
            reply = self.api.request("GET", path)
            challenge = reply.headers.get("www-authenticate", "")
            observations.append((f"GET {path} -> {reply.status}, WWW-Authenticate: {challenge or '-'}",
                                 reply.status == 401 and challenge == "Bearer"))
        forged = self.api.request("GET", "/auth/me", headers={"Authorization": "Bearer " + "A" * 43})
        observations.append((f"forged 43-char token -> {forged.status}", forged.status == 401))
        support = self.api.request("GET", "/support/jobs", token=self.token_a)
        observations.append((f"ordinary user session on /support/jobs -> {support.status}", support.status in (401, 403)))
        for path in UNLISTED_PUBLIC:
            reply = self.api.request("GET", path)
            observations.append((f"observation: anonymous GET {path} -> {reply.status}, "
                                 f"{reply.headers.get('content-type', '-')}", None))
        self.record("MC-01", "Closed routes reject anonymous and forged sessions", "SR-05, SR-08, T-11",
                    "401 with Bearer challenge on closed routes; support routes refuse user sessions", observations)

    def authenticated_routes(self):
        observations = []
        for path in ("/auth/me", "/billing/me", "/workspaces/personal", "/openapi.json"):
            reply = self.api.request("GET", path, token=self.token_a)
            observations.append((f"GET {path} with session -> {reply.status}", reply.status == 200))
        self.record("MC-02", "A valid session reaches closed routes", "SR-05",
                    "200: the authenticated ZAP pass is not limited to 401 responses", observations)

    def object_isolation(self):
        api, a, b = self.api, self.token_a, self.token_b
        workspace = api.personal_workspace(a)
        self.job = job = api.upload_tone(a, workspace)
        status = api.wait_ready(a, job)
        observations = [(f"owner job reached status {status}", status == "ready")]
        text_marker = f"transcript-marker-{secrets.token_hex(6)}"
        self.markers["transcript text"] = text_marker
        current = api.request("GET", f"/transcripts/{job}", token=a)
        segments = len(current.json().get("segments", [])) if current.status == 200 else 0
        edited = api.request("PATCH", f"/transcripts/{job}", token=a,
                             json_body={"expected_version": 1, "texts": [text_marker] * max(segments, 1)})
        observations.append((f"owner edits own transcript -> {edited.status}", edited.status == 200))
        self.order_a = api.request("POST", "/billing/orders", token=a, json_body={"plan": "pro"}).json()

        foreign = [
            ("GET", f"/jobs/{job}", None), ("GET", f"/transcripts/{job}", None),
            ("GET", f"/transcripts/{job}/versions", None), ("GET", f"/transcripts/{job}/export/txt", None),
            ("PATCH", f"/transcripts/{job}", {"expected_version": 2, "texts": ["overwritten by B"]}),
            ("GET", f"/billing/orders/{self.order_a['order_id']}", None),
            ("POST", f"/workspaces/{workspace}/uploads", None),
        ]
        for method, path, payload in foreign:
            reply = api.request(method, path, token=b, json_body=payload)
            leaked = text_marker in reply.text or str(self.order_a["order_id"]) in reply.text
            observations.append((f"other user {method} {path} -> {reply.status}",
                                 reply.status in (403, 404) and not leaked))
        after = api.request("GET", f"/transcripts/{job}", token=a)
        observations.append(("owner transcript unchanged after foreign PATCH",
                             after.status == 200 and after.json()["version"] == 2 and text_marker in after.text))
        self.record("MC-03", "Knowing another user's IDs gives no access", "SR-06, T-06, T-07",
                    "404/403 for every foreign object route, no foreign data in the body, owner data unchanged",
                    observations)

    def billing(self, token: str) -> dict:
        return self.api.request("GET", "/billing/me", token=token).json()

    def return_page(self):
        order_id = str(self.order_a["order_id"])
        reply = self.api.request("GET", f"/billing/return?order_id={order_id}&status=succeeded&q=%3Cscript%3Ex%3C/script%3E")
        observations = [
            (f"GET /billing/return without session -> {reply.status}", reply.status == 200),
            ("page does not reflect order ID or markup", order_id not in reply.text and "<script>x" not in reply.text),
            (f"plan after visiting return page: {self.billing(self.token_a)['plan']}", self.billing(self.token_a)["plan"] == "free"),
        ]
        self.record("MC-04", "Return page neither activates Pro nor reflects input", "SR-09, T-14",
                    "Static 200 page, plan stays free", observations)

    def webhook_protocol(self):
        api, order = self.api, self.order_a
        body = notification(order)
        good = signed_headers(self.secret, body)
        self.markers["valid signature"] = good["X-Payment-Signature"]
        cases = [
            ("no signature", {"Content-Type": "application/json"}, body, 401),
            ("wrong signature", {**good, "X-Payment-Signature": "0" * 64}, body, 401),
            ("timestamp 301 s old", signed_headers(self.secret, body, int(time.time()) - 301), body, 401),
            ("amount changed after signing", good, notification(order, amount=order["amount"] - 1), 401),
        ]
        observations = []
        for label, headers, sent, expected in cases:
            reply = api.request("POST", "/billing/webhook", body=sent, headers=headers)
            observations.append((f"{label} -> {reply.status}", reply.status == expected))
        observations.append((f"plan after rejected notifications: {self.billing(self.token_a)['plan']}",
                             self.billing(self.token_a)["plan"] == "free"))
        cheap = notification(order, amount=1)
        reply = api.request("POST", "/billing/webhook", body=cheap, headers=signed_headers(self.secret, cheap))
        observations.append((f"signed, amount 1 instead of {order['amount']} -> {reply.status} {reply.text}",
                             reply.status == 409 and "amount_mismatch" in reply.text))
        first = api.request("POST", "/billing/webhook", body=body, headers=good)
        until = self.billing(self.token_a)["pro_until"]
        again = api.request("POST", "/billing/webhook", body=body, headers=good)
        observations.append((f"valid notification -> {first.status} {first.text}", first.json().get("result") == "accepted"))
        observations.append((f"same event again -> {again.status} {again.text}", again.json().get("result") == "duplicate"))
        observations.append(("Pro end date unchanged by the duplicate",
                             until is not None and self.billing(self.token_a)["pro_until"] == until))
        self.record("MC-05", "Webhook accepts only an authentic, matching, first delivery", "SR-09, T-12, T-13, T-14",
                    "401 for unauthenticated, 409 for mismatch, accepted once then duplicate", observations)

    def body_limits(self):
        api = self.api
        big = api.request("POST", "/billing/webhook", body=b"x" * (1024 * 1024),
                          headers={"Content-Type": "application/json"})

        def chunks():
            for _ in range(64):
                yield b" " * 16384

        chunked = api.request("POST", "/billing/webhook", chunks=chunks(), headers={"Content-Type": "application/json"})
        login = api.request("POST", "/auth/login", body=json.dumps(
            {"email": "x@example.com", "password": "p" * 200_000}).encode(), headers={"Content-Type": "application/json"})
        observations = [
            (f"1 MiB unsigned webhook body -> {big.status}", big.status == 413),
            (f"1 MiB chunked webhook body -> {chunked.status}", chunked.status == 413),
            (f"200 kB login body -> {login.status}", login.status == 413),
        ]
        self.record("MC-06", "Public routes refuse oversized bodies before reading them", "SR-02, SR-09, T-12",
                    "413 before signature or schema checks; before the F-08 fix the body is read in full (401/422)",
                    observations)

    def error_responses(self):
        api = self.api
        password_marker = f"pw-{secrets.token_hex(3)}"  # shorter than 12 characters: rejected
        self.markers["rejected password"] = password_marker
        replies = {
            "malformed JSON login": api.request("POST", "/auth/login", body=b"{", headers={"Content-Type": "application/json"}),
            "short password registration": api.request("POST", "/auth/register", json_body={
                "email": "short@example.com", "password": password_marker}),
            "wrong credentials": api.request("POST", "/auth/login", json_body={
                "email": "nobody@example.com", "password": "wrong password value"}),
            "non-UUID job ID": api.request("GET", "/jobs/not-a-uuid", token=self.token_a),
            "unknown export format": api.request("GET", f"/transcripts/{self.job}/export/exe", token=self.token_a),
        }
        observations = []
        for label, reply in replies.items():
            leaks = [p for p in LEAK_PATTERNS if p in reply.text] + ([password_marker] if password_marker in reply.text else [])
            observations.append((f"{label} -> {reply.status} {reply.text[:60]!r}; request ID "
                                 f"{'present' if len(reply.headers.get('x-request-id', '')) == 32 else 'missing'}",
                                 400 <= reply.status < 500 and not leaks and len(reply.headers.get("x-request-id", "")) == 32))
        self.record("MC-07", "Error responses carry a public code and request ID only", "SR-11, T-17",
                    "4xx with a short public code, X-Request-ID, no stack, SQL, paths, versions or echoed password",
                    observations)

    def security_headers(self):
        observations = []
        for label, reply in (
            ("GET /health", self.api.request("GET", "/health")),
            ("GET /auth/me anonymous", self.api.request("GET", "/auth/me")),
            ("GET /billing/me", self.api.request("GET", "/billing/me", token=self.token_a)),
            (f"GET /transcripts/{{id}}", self.api.request("GET", f"/transcripts/{self.job}", token=self.token_a)),
        ):
            headers = reply.headers
            observations.append((
                f"{label}: nosniff={headers.get('x-content-type-options', '-')}, "
                f"cache-control={headers.get('cache-control', '-')}, x-frame-options={headers.get('x-frame-options', '-')}",
                headers.get("x-content-type-options") == "nosniff" and "no-store" in headers.get("cache-control", "")
                and headers.get("x-frame-options") == "DENY"))
        self.record("MC-08", "API responses forbid MIME sniffing, framing and caching", "SR-11",
                    "nosniff, no-store and DENY on public, rejected and private responses (F-09)", observations)

    def logs(self, text: str) -> str:
        observations = []
        for label, marker in self.markers.items():
            observations.append((f"{label}: {'FOUND' if marker in text else 'absent'} in API/worker logs", marker not in text))
        self.record("MC-09", "Logs contain no passwords, tokens, signatures, secret or transcript text",
                    "SR-11, T-17", "No test marker from this run appears in the container logs", observations)
        for label, marker in self.markers.items():
            text = text.replace(marker, f"[{label}]")
        return text


def compose_logs(project: str, env_file: str) -> str:
    command = ["docker", "compose", "-p", project, "--env-file", env_file, "logs", "--no-color", "api", "worker"]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def markdown(results: list[dict]) -> str:
    lines = ["| ID | Проверка | SR / T | Ожидается | Итог |", "| --- | --- | --- | --- | --- |"]
    for item in results:
        lines.append(f"| {item['id']} | {item['title']} | {item['links']} | {item['expected']} | "
                     f"{'пройдена' if item['passed'] else '**не пройдена**'} |")
    for item in results:
        lines.append(f"\n**{item['id']}. {item['title']}**\n")
        marks = {True: "✔", False: "✘", None: "ℹ"}
        lines.extend(f"- {marks[o['ok']]} `{o['observation']}`" for o in item["observations"])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--env-file", required=True, help="stand env file with the webhook secret")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--compose-project", help="read API and worker logs from this Compose project")
    parser.add_argument("--logs-file", type=Path, help="read logs from a file instead of Compose")
    args = parser.parse_args()

    checks = Checks(Api(args.base), read_env_file(args.env_file)["TRANSCRIBO_PAYMENT_WEBHOOK_SECRET"])
    checks.run()
    if args.compose_project:
        time.sleep(2)  # let the containers flush their last log lines
        redacted = checks.logs(compose_logs(args.compose_project, args.env_file))
    elif args.logs_file:
        redacted = checks.logs(args.logs_file.read_text(encoding="utf-8", errors="replace"))
    else:
        redacted = None
    args.out.mkdir(parents=True, exist_ok=True)
    if redacted is not None:
        # Markers are replaced by their labels, so a leak never reaches the artifact.
        (args.out / "stand-logs.redacted.txt").write_text(redacted, encoding="utf-8")
    (args.out / "manual-checks.json").write_text(json.dumps(checks.results, indent=1, ensure_ascii=False), encoding="utf-8")
    (args.out / "manual-checks.md").write_text(markdown(checks.results), encoding="utf-8")
    failed = [item["id"] for item in checks.results if not item["passed"]]
    print("Manual checks failed: " + ", ".join(failed) if failed else "All manual checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

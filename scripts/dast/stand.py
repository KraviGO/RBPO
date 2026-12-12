"""Prepare the isolated DAST stand: scan account, test objects, OpenAPI definition, session.

prepare         create a Pro scan account through the real order and webhook flow, one ready
                job and one shared workspace; save the OpenAPI definition with these IDs as
                examples, so ZAP reaches existing objects instead of only 404 paths.
login           obtain a fresh session right before the authenticated pass (TTL is 1 hour).
verify-session  confirm that the scan session is accepted by a closed route (expects 200).

Secrets (password, session token, webhook secret) stay in the --secrets directory created
by run_dast.sh outside the repository; --out receives only non-secret data.
"""
import argparse
import json
import os
import secrets
import sys
from pathlib import Path

from client import Api, notification, read_env_file, signed_headers

EXAMPLE_PATH_IDS = {
    # path template -> {parameter: key in target.json}
    "/workspaces/{workspace_id}/uploads": {"workspace_id": "personal_workspace_id"},
}
DEFAULT_IDS = {"workspace_id": "shared_workspace_id", "job_id": "job_id", "order_id": "order_id", "format": "format"}


def write_private(path: Path, text: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        output.write(text)


def save_auth(secrets_dir: Path, token: str) -> None:
    # Read by `docker run --env-file`, so the token never appears in a process list.
    write_private(secrets_dir / "zap-auth.env",
                  "ZAP_AUTH_HEADER=Authorization\n"
                  f"ZAP_AUTH_HEADER_VALUE=Bearer {token}\n"
                  "ZAP_AUTH_HEADER_SITE=api\n")
    write_private(secrets_dir / "scan-token", token)


def with_examples(openapi: dict, target: dict) -> dict:
    for template, operations in openapi.get("paths", {}).items():
        mapping = {**DEFAULT_IDS, **EXAMPLE_PATH_IDS.get(template, {})}
        for operation in operations.values():
            if not isinstance(operation, dict):
                continue
            for parameter in operation.get("parameters", []):
                key = mapping.get(parameter.get("name"))
                if parameter.get("in") == "path" and key in target:
                    parameter["example"] = target[key]
                    parameter.setdefault("schema", {})["example"] = target[key]
    return openapi


def prepare(api: Api, out: Path, secrets_dir: Path, env_file: Path) -> None:
    webhook_secret = read_env_file(str(env_file))["TRANSCRIBO_PAYMENT_WEBHOOK_SECRET"]
    email = f"zap-{secrets.token_hex(4)}@example.com"
    password = secrets.token_urlsafe(18)
    write_private(secrets_dir / "scan-account.json", json.dumps({"email": email, "password": password}))
    token = api.register_and_login(email, password)

    order = api.request("POST", "/billing/orders", token=token, json_body={"plan": "pro"}).json()
    body = notification(order)
    paid = api.request("POST", "/billing/webhook", body=body, headers=signed_headers(webhook_secret, body))
    if paid.status != 200 or paid.json().get("result") != "accepted":
        raise SystemExit(f"Pro activation through the webhook failed: HTTP {paid.status}")

    personal = api.personal_workspace(token)
    job_id = api.upload_tone(token, personal)
    status = api.wait_ready(token, job_id)
    if status != "ready":
        raise SystemExit(f"Test job did not become ready: {status}")
    shared = api.request("POST", "/workspaces", token=token, json_body={"name": "DAST shared"})
    if shared.status != 201:
        raise SystemExit(f"Shared workspace creation failed: HTTP {shared.status}")

    target = {"personal_workspace_id": personal, "shared_workspace_id": shared.json()["id"],
              "job_id": job_id, "order_id": str(order["order_id"]), "format": "txt", "scan_account": email}
    spec = api.request("GET", "/openapi.json", token=token)
    if spec.status != 200:
        raise SystemExit(f"OpenAPI definition unavailable: HTTP {spec.status}")
    (out / "openapi.json").write_text(json.dumps(with_examples(spec.json(), target), indent=1), encoding="utf-8")
    (out / "target.json").write_text(json.dumps(target, indent=1), encoding="utf-8")
    save_auth(secrets_dir, token)
    print(f"Stand prepared: Pro scan account {email}, job {job_id}, {len(spec.json()['paths'])} paths")


def login(api: Api, secrets_dir: Path) -> None:
    account = json.loads((secrets_dir / "scan-account.json").read_text(encoding="utf-8"))
    save_auth(secrets_dir, api.login(account["email"], account["password"]))
    print("Fresh scan session saved")


def verify_session(api: Api, secrets_dir: Path, out: Path, label: str) -> int:
    token = (secrets_dir / "scan-token").read_text(encoding="utf-8").strip()
    results = {path: api.request("GET", path, token=token).status
               for path in ("/auth/me", "/billing/me", "/workspaces/personal")}
    record = out / "session-check.json"
    data = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
    data[label] = results
    record.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"Session check {label}: {results}")
    return 0 if set(results.values()) == {200} else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("prepare", "login", "verify-session"))
    parser.add_argument("--base", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--secrets", type=Path, required=True)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--label", default="check")
    args = parser.parse_args()
    api = Api(args.base)
    if args.command == "prepare":
        if args.env_file is None:
            parser.error("prepare needs --env-file with TRANSCRIBO_PAYMENT_WEBHOOK_SECRET")
        prepare(api, args.out, args.secrets, args.env_file)
        return 0
    if args.command == "login":
        login(api, args.secrets)
        return 0
    return verify_session(api, args.secrets, args.out, args.label)


if __name__ == "__main__":
    sys.exit(main())

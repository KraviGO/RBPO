"""F-06: API responses forbid MIME sniffing, framing and caching (DAST review, S12)."""
from fastapi.testclient import TestClient

from app.main import create_app
from test_stage3_integration import signed_in

DENY_ALL = "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


def assert_hardened(response, *, csp: str | None = DENY_ALL) -> None:
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert response.headers.get("Content-Security-Policy") == csp


def test_public_authenticated_and_rejected_responses_are_hardened(client):
    assert_hardened(client.get("/health"))
    assert_hardened(client.get("/auth/me"))  # 401 without a session
    assert_hardened(client.post("/auth/login", content=b"{", headers={"Content-Type": "application/json"}))
    _, user = signed_in(client, "headers@example.com")
    for path in ("/auth/me", "/billing/me", "/workspaces/personal", "/openapi.json"):
        response = client.get(path, headers=user)
        assert response.status_code == 200, path
        assert_hardened(response)


def test_route_specific_headers_are_kept(client):
    page = client.get("/billing/return")
    # base-uri and form-action do not fall back to default-src (ZAP 10055-13), so they are explicit.
    assert "base-uri 'none'" in page.headers["Content-Security-Policy"]
    assert "form-action 'none'" in page.headers["Content-Security-Policy"]
    assert page.headers["Content-Security-Policy"] == DENY_ALL
    assert page.headers["Cache-Control"] == "no-store"
    assert page.headers["content-type"].startswith("text/html")


def test_docs_page_keeps_working_without_deny_all_policy(client):
    _, user = signed_in(client, "docs@example.com")
    response = client.get("/docs", headers=user)
    assert response.status_code == 200
    assert_hardened(response, csp=None)


def test_internal_error_response_is_hardened(database):
    app = create_app()

    @app.get("/__probe/crash")
    def crash():
        raise RuntimeError("boom")

    with TestClient(app, raise_server_exceptions=False) as client:
        _, user = signed_in(client, "crash@example.com")
        response = client.get("/__probe/crash", headers=user)
    assert response.status_code == 500
    assert_hardened(response)

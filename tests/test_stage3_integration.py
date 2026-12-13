from test_auth import login, register
from test_media_flow import enqueue
from test_workspaces import set_pro
from worker.main import run_once


def signed_in(client, email):
    account = register(client, email=email)
    assert account.status_code == 201
    session = login(client, email=email)
    assert session.status_code == 200
    return account.json()["id"], {"Authorization": f"Bearer {session.json()['access_token']}"}


def test_registered_account_can_transcribe_and_export_personal_recording(client):
    _, owner = signed_in(client, "uploader@example.com")
    _, outsider = signed_in(client, "outsider@example.com")

    workspace = client.get("/workspaces/personal", headers=owner)
    assert workspace.status_code == 200
    job = enqueue(client, owner, workspace.json()["id"])
    assert run_once()

    assert client.get(f"/jobs/{job}", headers=owner).json()["status"] == "ready"
    assert client.get(f"/transcripts/{job}/export/txt", headers=owner).text == "Учебная расшифровка\n"
    assert client.get(f"/jobs/{job}", headers=outsider).status_code == 404
    assert client.get(f"/transcripts/{job}", headers=outsider).status_code == 404


def test_shared_invitation_assigns_media_role_and_revocation_removes_access(client):
    owner_id, owner = signed_in(client, "owner@example.com")
    viewer_id, viewer = signed_in(client, "viewer@example.com")
    set_pro(owner_id)

    created = client.post("/workspaces", headers=owner, json={"name": "Team"})
    assert created.status_code == 201
    workspace = created.json()["id"]
    invite = client.post(f"/workspaces/{workspace}/invites", headers=owner, json={"role": "viewer"})
    assert invite.status_code == 201
    accepted = client.post("/workspaces/invites/accept", headers=viewer, json={"token": invite.json()["token"]})
    assert accepted.status_code == 200 and accepted.json()["role"] == "viewer"

    job = enqueue(client, owner, workspace)
    assert run_once()
    transcript = f"/transcripts/{job}"
    expected_exports = {}
    for extension in ("txt", "srt"):
        export_path = f"{transcript}/export/{extension}"
        owner_export = client.get(export_path, headers=owner)
        viewer_export = client.get(export_path, headers=viewer)
        assert owner_export.status_code == viewer_export.status_code == 200
        assert "Учебная расшифровка" in viewer_export.text
        assert viewer_export.content == owner_export.content
        expected_exports[export_path] = owner_export.content

    edit = client.patch(transcript, headers=viewer, json={"expected_version": 1, "texts": ["Правка"]})
    assert edit.status_code == 403
    assert client.delete(f"/workspaces/{workspace}/members/{viewer_id}", headers=owner).status_code == 204
    # Membership is revoked while the former viewer's session is still valid.
    session = client.get("/auth/me", headers=viewer)
    assert session.status_code == 200 and session.json()["id"] == viewer_id
    assert client.get(transcript, headers=viewer).status_code == 404

    for export_path, expected_content in expected_exports.items():
        denied = client.get(export_path, headers=viewer)
        assert denied.status_code == 404
        assert denied.json() == {"detail": "not_found"}
        assert "content-disposition" not in denied.headers

        owner_export = client.get(export_path, headers=owner)
        assert owner_export.status_code == 200
        assert owner_export.content == expected_content

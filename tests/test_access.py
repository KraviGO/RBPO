"""D-01 matrix and real API regression tests on the integrated schema."""
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.access import Action, require_access
from app.models import Account, Base, Job, Membership, Plan, TranscriptVersion, Upload, Workspace


@pytest.fixture
def policy_db(monkeypatch):
    # SQLite does not retain timezone offsets; use a fixed naive clock here only.
    clock = datetime(2026, 1, 1)
    monkeypatch.setattr('app.access.now', lambda: clock)
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([Plan(code='free', monthly_minutes=30, max_duration_seconds=600, video=False, srt=False),
                    Plan(code='pro', monthly_minutes=600, max_duration_seconds=7200, video=True, srt=True)])
        accounts = {role: Account(email=f'{role}@example.test', is_support=role == 'support',
                                  pro_until=clock + timedelta(days=1) if role in ('owner', 'viewer') else None)
                    for role in ('owner', 'editor', 'viewer', 'outsider', 'support')}
        db.add_all(accounts.values())
        db.flush()
        shared = Workspace(owner_id=accounts['owner'].id, personal=False)
        personal = Workspace(owner_id=accounts['editor'].id, personal=True)
        db.add_all([shared, personal])
        db.flush()
        db.add_all([Membership(workspace_id=shared.id, account_id=accounts[r].id, role=r)
                    for r in ('editor', 'viewer')])
        db.flush()
        yield db, accounts, shared, personal, clock
    engine.dispose()


@pytest.mark.parametrize('role,allowed', [
    ('owner', {'read_workspace', 'read', 'edit', 'upload', 'export', 'read_source', 'history', 'status',
               'delete_source', 'invite', 'revoke_invite', 'remove_member', 'change_role', 'delete_workspace'}),
    ('editor', {'read_workspace', 'read', 'edit', 'upload', 'export', 'history', 'status'}),
    ('viewer', {'read_workspace', 'read', 'export'}),
    ('outsider', set()), ('support', set()),
])
def test_role_matrix(policy_db, role, allowed):
    db, accounts, shared, _, _ = policy_db
    for action in Action:
        if action.value in allowed:
            assert require_access(db, shared, accounts[role].id, action).code == 'pro'
        else:
            with pytest.raises(HTTPException) as exc:
                require_access(db, shared, accounts[role].id, action)
            assert exc.value.status_code == (404 if role in ('outsider', 'support') else 403)


def test_personal_free_and_foreign_access(policy_db):
    db, accounts, _, personal, _ = policy_db
    for action in (Action.READ_TRANSCRIPT, Action.EDIT_TRANSCRIPT, Action.UPLOAD_FILE,
                   Action.EXPORT_TRANSCRIPT, Action.READ_SOURCE, Action.DELETE_SOURCE, Action.READ_VERSIONS):
        assert require_access(db, personal, accounts['editor'].id, action).code == 'free'
    for action in (Action.INVITE, Action.REVOKE_INVITE, Action.REMOVE_MEMBER, Action.CHANGE_ROLE, Action.DELETE_WORKSPACE):
        with pytest.raises(HTTPException) as exc:
            require_access(db, personal, accounts['editor'].id, action)
        assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        require_access(db, personal, accounts['viewer'].id, Action.READ_TRANSCRIPT)
    assert exc.value.status_code == 404


def test_expired_pro(policy_db):
    db, accounts, shared, _, clock = policy_db
    accounts['owner'].pro_until = clock - timedelta(seconds=1)
    db.flush()
    for action in (Action.READ_TRANSCRIPT, Action.EXPORT_TRANSCRIPT, Action.READ_VERSIONS):
        assert require_access(db, shared, accounts['editor'].id, action).code == 'free'
    for action in (Action.EDIT_TRANSCRIPT, Action.UPLOAD_FILE):
        with pytest.raises(HTTPException) as exc:
            require_access(db, shared, accounts['editor'].id, action)
        assert exc.value.status_code == 403
    for action in (Action.INVITE, Action.CHANGE_ROLE):
        with pytest.raises(HTTPException) as exc:
            require_access(db, shared, accounts['owner'].id, action)
        assert exc.value.status_code == 403
    for action in (Action.UPLOAD_FILE, Action.EDIT_TRANSCRIPT, Action.REMOVE_MEMBER, Action.REVOKE_INVITE):
        assert require_access(db, shared, accounts['owner'].id, action).code == 'free'


def test_removed_member_and_unknown_action(policy_db):
    db, accounts, shared, _, _ = policy_db
    actor = accounts['editor'].id
    assert require_access(db, shared, actor, 'read').code == 'pro'
    db.delete(db.get(Membership, (shared.id, actor)))
    db.flush()
    with pytest.raises(HTTPException) as exc:
        require_access(db, shared, actor, 'read')
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        require_access(db, shared, accounts['owner'].id, 'unknown')
    assert exc.value.status_code == 403


def test_real_transcript_routes(client):
    from app.db import engine, now
    from app.seed import seed_demo
    from sqlalchemy import select

    headers = {r: {'Authorization': f'Bearer {seed_demo(r + "@example.test", r in ("owner", "viewer"))}'}
               for r in ('owner', 'editor', 'viewer', 'outsider')}
    with Session(engine()) as db, db.begin():
        ids = {r: db.scalar(select(Account.id).where(Account.email == r + '@example.test')) for r in headers}
        space = Workspace(owner_id=ids['owner'], personal=False)
        db.add(space)
        db.flush()
        db.add_all([Membership(workspace_id=space.id, account_id=ids[r], role=r) for r in ('editor', 'viewer')])
        upload = Upload(workspace_id=space.id, media_type='audio', size_bytes=100, duration_seconds=1)
        db.add(upload)
        db.flush()
        job = Job(upload_id=upload.id, status='ready', created_at=now(), finished_at=now())
        db.add(job)
        db.flush()
        db.add(TranscriptVersion(job_id=job.id, version=1, created_at=now(),
                                 segments=[{'start': 0, 'end': 1, 'text': 'synthetic protected text'}]))
        job_id, space_id = job.id, space.id
    url = f'/transcripts/{job_id}'
    for r in ('owner', 'editor', 'viewer'):
        assert client.get(url, headers=headers[r]).status_code == 200
    for route in (url, url + '/versions', url + '/export/txt', f'/jobs/{job_id}'):
        response = client.get(route, headers=headers['outsider'])
        assert response.status_code == 404
        assert 'synthetic protected text' not in response.text
    assert client.get(url + '/versions', headers=headers['viewer']).status_code == 403
    assert client.get(url + '/export/srt', headers=headers['viewer']).status_code == 200
    assert client.patch(url, headers=headers['viewer'], json={'expected_version': 1, 'texts': ['denied']}).status_code == 403
    assert client.post(f'/workspaces/{space_id}/invites', headers=headers['editor'], json={'role': 'viewer'}).status_code == 403
    assert client.patch(url, headers=headers['editor'], json={'expected_version': 1, 'texts': ['allowed']}).status_code == 200
    assert client.delete(f'/workspaces/{space_id}/members/{ids["editor"]}', headers=headers['owner']).status_code == 204
    assert client.get(url, headers=headers['editor']).status_code == 404

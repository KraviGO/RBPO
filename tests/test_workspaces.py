"""HTTP tests against the common PostgreSQL schema and session API."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import token_digest
from app.db import engine, now
from app.models import Account, Membership, WorkspaceInvite
from test_auth import login, register


def set_pro(account_id, active=True):
    with Session(engine()) as db, db.begin():
        db.get(Account, UUID(account_id)).pro_until = now() + timedelta(days=1 if active else -1)


@pytest.fixture
def scenario(client):
    users = []
    for name in ('owner', 'editor', 'viewer'):
        email = f'{name}@example.com'
        r = register(client, email=email)
        assert r.status_code == 201
        session = login(client, email=email)
        assert session.status_code == 200
        users.append((r.json()['id'], {'Authorization': 'Bearer ' + session.json()['access_token']}))
    set_pro(users[0][0])
    r = client.post('/workspaces', json={'name': 'Team'}, headers=users[0][1])
    assert r.status_code == 201
    return client, users, r.json()['id']


def invite(scenario, role='editor', actor=0):
    c, users, w = scenario
    return c.post(f'/workspaces/{w}/invites', json={'role': role}, headers=users[actor][1])


def accept(scenario, token, actor=1, **extra):
    c, users, _ = scenario
    return c.post('/workspaces/invites/accept', json={'token': token, **extra}, headers=users[actor][1])


def join(scenario, actor=1, role='editor'):
    r = invite(scenario, role)
    assert r.status_code == 201
    a = accept(scenario, r.json()['token'], actor)
    assert a.status_code == 200
    return r.json()


def test_owner_creates_invite(scenario):
    c, _, w = scenario
    r = invite(scenario)
    assert r.status_code == 201
    assert r.headers['cache-control'] == 'no-store'
    data = r.json()
    with Session(engine()) as db:
        row = db.get(WorkspaceInvite, UUID(data['id']))
        assert (row.workspace_id, row.role, row.status) == (UUID(w), 'editor', 'active')
        assert row.token_hash == token_digest(data['token']) != data['token']


@pytest.mark.parametrize('role', ['editor', 'viewer'])
def test_invited_user_accepts(scenario, role):
    c, users, w = scenario
    data = join(scenario, role=role)
    assert c.get(f'/workspaces/{w}', headers=users[1][1]).json()['role'] == role
    with Session(engine()) as db:
        assert db.get(Membership, (UUID(w), UUID(users[1][0]))).role == role
        assert db.get(WorkspaceInvite, UUID(data['id'])).status == 'used'


def test_repeated_acceptance_denied(scenario):
    c, _, _ = scenario
    data = join(scenario)
    assert accept(scenario, data['token'], actor=2).status_code == 409
    with Session(engine()) as db:
        assert len(db.scalars(select(Membership)).all()) == 1


def test_revoked_invitation_denied(scenario):
    c, users, w = scenario
    data = invite(scenario).json()
    assert c.delete(f'/workspaces/{w}/invites/{data["id"]}', headers=users[0][1]).status_code == 204
    assert accept(scenario, data['token']).status_code == 409
    with Session(engine()) as db:
        assert db.get(WorkspaceInvite, UUID(data['id'])).status == 'revoked'
        assert db.scalar(select(Membership)) is None


@pytest.mark.parametrize('role', ['editor', 'viewer'])
def test_non_owner_cannot_manage_members(scenario, role):
    c, users, w = scenario
    join(scenario, role=role)
    join(scenario, actor=2, role='viewer')
    data = invite(scenario).json()
    assert invite(scenario, actor=1).status_code == 403
    assert c.delete(f'/workspaces/{w}/members/{users[2][0]}', headers=users[1][1]).status_code == 403
    assert c.delete(f'/workspaces/{w}/invites/{data["id"]}', headers=users[1][1]).status_code == 403
    with Session(engine()) as db:
        assert db.get(Membership, (UUID(w), UUID(users[2][0]))) is not None
        assert db.get(WorkspaceInvite, UUID(data['id'])).status == 'active'


def test_owner_removes_member(scenario):
    c, users, w = scenario
    data = join(scenario)
    assert c.get(f'/workspaces/{w}', headers=users[1][1]).status_code == 200
    assert c.delete(f'/workspaces/{w}/members/{users[1][0]}', headers=users[0][1]).status_code == 204
    assert c.get(f'/workspaces/{w}', headers=users[1][1]).status_code == 404
    assert accept(scenario, data['token']).status_code == 409
    with Session(engine()) as db:
        assert db.get(Membership, (UUID(w), UUID(users[1][0]))) is None


def test_free_cannot_create_workspace(scenario):
    c, users, _ = scenario
    assert c.post('/workspaces', json={'name': 'Free'}, headers=users[1][1]).status_code == 403
    set_pro(users[0][0], active=False)
    assert c.post('/workspaces', json={'name': 'Expired Pro'}, headers=users[0][1]).status_code == 403


def test_role_spoofing_denied(scenario):
    c, users, _ = scenario
    data = invite(scenario, 'viewer').json()
    assert accept(scenario, data['token'], role='owner').status_code == 422
    assert accept(scenario, data['token'], user_id=users[2][0]).status_code == 422
    with Session(engine()) as db:
        assert db.get(WorkspaceInvite, UUID(data['id'])).status == 'active'
        assert db.scalar(select(Membership)) is None
    assert accept(scenario, data['token']).json()['role'] == 'viewer'


def test_expired_pro(scenario):
    c, users, w = scenario
    join(scenario)
    data = invite(scenario).json()
    set_pro(users[0][0], active=False)
    assert invite(scenario).status_code == 403
    assert accept(scenario, data['token'], actor=2).status_code == 403
    assert c.get(f'/workspaces/{w}', headers=users[1][1]).status_code == 200
    with Session(engine()) as db:
        assert db.get(WorkspaceInvite, UUID(data['id'])).status == 'active'
    assert c.delete(f'/workspaces/{w}/invites/{data["id"]}', headers=users[0][1]).status_code == 204
    assert c.delete(f'/workspaces/{w}/members/{users[1][0]}', headers=users[0][1]).status_code == 204


def test_concurrent_acceptance(scenario):
    c, _, w = scenario
    data = invite(scenario).json()
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda actor: accept(scenario, data['token'], actor), (1, 2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    with Session(engine()) as db:
        assert len(db.scalars(select(Membership).where(Membership.workspace_id == UUID(w))).all()) == 1
        assert db.get(WorkspaceInvite, UUID(data['id'])).status == 'used'


def test_authentication_and_outsider(scenario):
    c, users, w = scenario
    data = invite(scenario).json()
    assert c.post('/workspaces/invites/accept', json={'token': data['token']}).status_code == 401
    assert c.get(f'/workspaces/{w}', headers=users[2][1]).status_code == 404
    assert invite(scenario, actor=2).status_code == 404
    assert c.delete(f'/workspaces/{w}/invites/{data["id"]}', headers=users[2][1]).status_code == 404
    assert c.delete(f'/workspaces/{w}/members/{users[1][0]}', headers=users[2][1]).status_code == 404

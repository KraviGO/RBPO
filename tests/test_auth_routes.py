"""HTTP regression tests for the actual app factory and auth session mechanism."""
import secrets
from datetime import timedelta
from uuid import UUID

import pytest
from fastapi import Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import DB
from app.auth_guard import CurrentUserId
from app.db import engine, now
from app.models import Account, LoginSession
from test_auth import login, register


API_DOCS_ROUTES = {
    "/openapi.json": "application/json",
    "/docs": "text/html",
    "/redoc": "text/html",
    "/docs/oauth2-redirect": "text/html",
}


@pytest.mark.parametrize("path", API_DOCS_ROUTES)
def test_api_docs_require_session(client, path):
    for headers in ({}, {"Authorization": "Bearer " + secrets.token_urlsafe(32)}):
        response = client.get(path, headers=headers)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


def test_api_docs_available_with_valid_session(client):
    email = "schema@example.com"
    assert register(client, email=email).status_code == 201
    response = login(client, email=email)
    assert response.status_code == 200
    headers = {"Authorization": "Bearer " + response.json()["access_token"]}

    for path, content_type in API_DOCS_ROUTES.items():
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith(content_type)
        if path == "/openapi.json":
            paths = response.json()["paths"]
            assert "/auth/me" in paths
            assert API_DOCS_ROUTES.keys().isdisjoint(paths)


class ClientPayload(BaseModel):
    user_id: UUID


@pytest.fixture
def protected(client):
    app = client.app
    reached = []

    # These routes exist ONLY in the test app. No local/demo endpoints in product.
    @app.get('/__auth_test/plain')
    def plain():
        reached.append('plain')
        return {'ok': True}

    def next_check():
        reached.append('policy')
        raise HTTPException(403, 'Forbidden by next policy')

    @app.get('/__auth_test/policy', dependencies=[Depends(next_check)])
    def policy():
        raise AssertionError('Denied policy must not reach endpoint')

    def own_profile(db, actor_id):
        user = db.scalar(select(Account).where(Account.id == actor_id))
        return {'id': user.id, 'email': user.email}

    @app.get('/__auth_test/profile')
    def profile(db: DB, actor_id: CurrentUserId, user_id: UUID | None = None):
        # user_id is deliberately supplied by the test client, not used as actor.
        return own_profile(db, actor_id)

    @app.post('/__auth_test/profile')
    def profile_body(data: ClientPayload, db: DB, actor_id: CurrentUserId):
        return own_profile(db, actor_id)

    @app.get('/__auth_test/users/{user_id}')
    def profile_target(user_id: UUID, db: DB, actor_id: CurrentUserId):
        # Illustrative object authorization; not a replacement for task 3.11.
        if user_id != actor_id:
            raise HTTPException(404, 'Not found')
        return own_profile(db, actor_id)

    # A different method at a public path must still be protected.
    @app.put('/auth/register')
    def other_method():
        reached.append('other_method')
        return {'ok': True}

    # A public path prefix is not an exception.
    @app.get('/auth/login/private')
    def similar_path():
        reached.append('similar_path')
        return {'ok': True}

    return client, reached


def accounts(client):
    alice = register(client, email='alice@example.com')
    bob = register(client, email='bob@example.com')
    assert alice.status_code == bob.status_code == 201
    response = login(client, email='alice@example.com')
    assert response.status_code == 200
    headers = {'Authorization': 'Bearer ' + response.json()['access_token']}
    return alice.json(), bob.json(), headers


@pytest.mark.parametrize('method,path', [
    ('GET', '/__auth_test/plain'),
    ('GET', '/__auth_test/policy'),
    ('PUT', '/auth/register'),
    ('GET', '/auth/login/private'),
    ('GET', '/auth/me'),
])
def test_missing_authentication_is_denied(protected, method, path):
    client, reached = protected
    response = client.request(method, path)
    assert response.status_code == 401
    assert response.headers['www-authenticate'] == 'Bearer'
    assert reached == []


def test_valid_session_reaches_next_check(protected):
    client, reached = protected
    _, _, headers = accounts(client)
    assert client.get('/__auth_test/plain', headers=headers).status_code == 200
    response = client.get('/__auth_test/policy', headers=headers)
    assert response.status_code == 403
    assert response.json()['detail'] == 'Forbidden by next policy'
    assert reached == ['plain', 'policy']


def test_unknown_well_formed_token_is_denied(protected):
    client, reached = protected
    response = client.get('/__auth_test/plain', headers={
        'Authorization': 'Bearer ' + secrets.token_urlsafe(32),
    })
    assert response.status_code == 401
    assert reached == []


@pytest.mark.parametrize('location', ['query', 'body', 'path'])
def test_spoofed_user_id_does_not_disclose_other_account(protected, location):
    client, _ = protected
    alice, bob, headers = accounts(client)
    if location == 'query':
        response = client.get('/__auth_test/profile', params={'user_id': bob['id']}, headers=headers)
    elif location == 'body':
        response = client.post('/__auth_test/profile', json={'user_id': bob['id']}, headers=headers)
    else:
        response = client.get(f"/__auth_test/users/{bob['id']}", headers=headers)
        assert response.status_code == 404
        assert response.json() == {'detail': 'Not found'}
        assert client.get(f"/__auth_test/users/{alice['id']}", headers=headers).json() == alice
    if location != 'path':
        assert response.status_code == 200
        assert response.json() == alice
    assert bob['email'] not in response.text


def test_public_read_routes_and_method_boundary(client):
    # The real tariff/health handlers belong to M2/M3 and may not exist yet.
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.auth_guard import require_authentication

    app = FastAPI(dependencies=[Depends(require_authentication)])

    @app.get('/health')
    @app.get('/tariffs')
    @app.post('/tariffs')
    @app.post('/auth/{action}')
    def endpoint(action: str = ''):
        return {'ok': True}

    with TestClient(app) as c:
        assert c.get('/health').status_code == 200
        assert c.get('/tariffs').status_code == 200
        assert c.post('/tariffs').status_code == 401
        # A parameterized route matching the literal URL is not public.
        assert c.post('/auth/login').status_code == 401


def test_expired_session_is_denied_before_endpoint(protected):
    client, reached = protected
    _, _, headers = accounts(client)
    with Session(engine()) as db:
        db.scalar(select(LoginSession)).expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert client.get('/__auth_test/plain', headers=headers).status_code == 401
    assert reached == []

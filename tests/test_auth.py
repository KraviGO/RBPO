from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import token_digest
from app.auth import hasher
from app.db import engine, now
from app.models import Account, LoginSession


EMAIL = 'student@example.com'
PASSWORD = 'Synthetic-password-42'


def register(client, email=EMAIL, password=PASSWORD):
    return client.post('/auth/register', json={'email': email, 'password': password})


def login(client, email=EMAIL, password=PASSWORD):
    return client.post('/auth/login', json={'email': email, 'password': password})


def test_registration(client):
    r = register(client)
    assert r.status_code == 201
    assert set(r.json()) == {'id', 'email'}
    assert r.json()['email'] == EMAIL


def test_duplicate_email(client):
    assert register(client).status_code == 201
    assert register(client).status_code == 409
    assert register(client, EMAIL.upper()).status_code == 409
    with Session(engine()) as db:
        assert len(db.scalars(select(Account)).all()) == 1


def test_login_correct_password(client):
    user = register(client).json()
    r = login(client)
    assert r.status_code == 200
    assert r.headers['cache-control'] == 'no-store'
    token = r.json()['access_token']
    assert client.get('/auth/me', headers={'Authorization': f'Bearer {token}'}).json() == user
    with Session(engine()) as db:
        session = db.scalar(select(LoginSession))
        assert session.token_hash == token_digest(token) != token


def test_login_wrong_password(client):
    register(client)
    wrong = login(client, password='wrong-password')
    unknown = login(client, email='unknown@example.com')
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    with Session(engine()) as db:
        assert db.scalar(select(LoginSession)) is None


def test_password_storage(client, caplog):
    r = register(client)
    assert PASSWORD not in r.text
    with Session(engine()) as db:
        stored = db.scalar(select(Account)).password_hash
        assert stored != PASSWORD
        assert stored.startswith('$argon2id$')
        assert hasher.verify(stored, PASSWORD)
    assert PASSWORD not in caplog.text


def test_invalid_and_expired_token(client):
    register(client)
    token = login(client).json()['access_token']
    assert client.get('/auth/me').status_code == 401
    assert client.get('/auth/me', headers={'Authorization': 'Bearer invalid'}).status_code == 401
    with Session(engine()) as db:
        db.scalar(select(LoginSession)).expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert client.get('/auth/me', headers={'Authorization': f'Bearer {token}'}).status_code == 401


def test_validation_does_not_echo_password(client):
    password = 'short-secret'
    r = register(client, email='invalid', password=password)
    assert r.status_code == 422
    assert password not in r.text


def test_concurrent_duplicate_email(client):
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: register(client), range(2)))
    assert sorted(r.status_code for r in responses) == [201, 409]
    with Session(engine()) as db:
        assert len(db.scalars(select(Account)).all()) == 1


def test_equal_passwords_have_different_hashes(client):
    assert register(client).status_code == 201
    assert register(client, email='second@example.com').status_code == 201
    with Session(engine()) as db:
        hashes = db.scalars(select(Account.password_hash)).all()
        assert len(set(hashes)) == 2
        assert all(hasher.verify(h, PASSWORD) for h in hashes)


def test_client_cannot_assign_identity_or_role(client):
    response = client.post('/auth/register', json={
        'email': EMAIL, 'password': PASSWORD, 'id': 42, 'is_support': True,
    })
    assert response.status_code == 422
    with Session(engine()) as db:
        assert db.scalar(select(Account)) is None

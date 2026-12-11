import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from app.auth import hasher, digest
from app.auth_models import User, AuthSession
from app.db import Base
from app.main import create_app

EMAIL = 'student@example.com'
PASSWORD = 'Synthetic-password-42'


@pytest.fixture
def client(tmp_path):
    url = os.getenv('AUTH_TEST_DATABASE_URL')
    admin = None
    schema = None
    if url:
        # Only a dedicated test database; isolate each test in its own schema.
        admin = create_engine(url, hide_parameters=True)
        assert admin.dialect.name == 'postgresql'
        schema = 'auth_test_' + uuid.uuid4().hex
        with admin.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA {schema}'))
        engine = create_engine(url, connect_args={'options': f'-csearch_path={schema}'}, hide_parameters=True)
    else:
        url = f'sqlite:///{tmp_path / "auth.db"}'
        engine = create_engine(url, hide_parameters=True)
    try:
        Base.metadata.create_all(engine)
        app = create_app(url)
        unused_engine = app.state.session_factory.kw['bind']
        unused_engine.dispose()
        app.state.session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        with TestClient(app) as c:
            yield c
    finally:
        engine.dispose()
        if admin is not None:
            with admin.begin() as conn:
                conn.execute(text(f'DROP SCHEMA {schema} CASCADE'))
            admin.dispose()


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
    with client.app.state.session_factory() as db:
        assert len(db.scalars(select(User)).all()) == 1


def test_login_correct_password(client):
    user = register(client).json()
    r = login(client)
    assert r.status_code == 200
    assert r.headers['cache-control'] == 'no-store'
    token = r.json()['access_token']
    assert client.get('/auth/me', headers={'Authorization': f'Bearer {token}'}).json() == user
    with client.app.state.session_factory() as db:
        session = db.scalar(select(AuthSession))
        assert session.token_hash == digest(token) != token


def test_login_wrong_password(client):
    register(client)
    wrong = login(client, password='wrong-password')
    unknown = login(client, email='unknown@example.com')
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    with client.app.state.session_factory() as db:
        assert db.scalar(select(AuthSession)) is None


def test_password_storage(client, caplog):
    r = register(client)
    assert PASSWORD not in r.text
    with client.app.state.session_factory() as db:
        stored = db.scalar(select(User)).password_hash
        assert stored != PASSWORD
        assert stored.startswith('$argon2id$')
        assert hasher.verify(stored, PASSWORD)
    assert PASSWORD not in caplog.text


def test_invalid_and_expired_token(client):
    register(client)
    token = login(client).json()['access_token']
    assert client.get('/auth/me').status_code == 401
    assert client.get('/auth/me', headers={'Authorization': 'Bearer invalid'}).status_code == 401
    with client.app.state.session_factory() as db:
        db.scalar(select(AuthSession)).expires_at = int(time.time()) - 1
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
    with client.app.state.session_factory() as db:
        assert len(db.scalars(select(User)).all()) == 1


def test_equal_passwords_have_different_hashes(client):
    assert register(client).status_code == 201
    assert register(client, email='second@example.com').status_code == 201
    with client.app.state.session_factory() as db:
        hashes = db.scalars(select(User.password_hash)).all()
        assert len(set(hashes)) == 2
        assert all(hasher.verify(h, PASSWORD) for h in hashes)


def test_client_cannot_assign_identity_or_role(client):
    response = client.post('/auth/register', json={
        'email': EMAIL, 'password': PASSWORD, 'id': 42, 'is_support': True,
    })
    assert response.status_code == 422
    with client.app.state.session_factory() as db:
        assert db.scalar(select(User)) is None

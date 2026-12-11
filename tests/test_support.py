"""Integration tests on the M2 PostgreSQL fixture (tests/conftest.py)."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from secrets import token_urlsafe
from uuid import UUID

import pytest
from argon2 import PasswordHasher
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import token_digest
from app.db import engine, now
from app.config import settings
from app.storage import object_path
from app.models import Account, Job, LoginSession, TranscriptVersion, Upload, Workspace
from app.support_models import SupportAudit


@pytest.fixture
def scenario(client):
    password = 'Synthetic-support-password-42'
    token = token_urlsafe(32)
    with Session(engine()) as db, db.begin():
        staff = Account(email='support@example.test', is_support=True,
                        password_hash=PasswordHasher().hash(password))
        owner = Account(email='owner@example.test', is_support=False)
        db.add_all([staff, owner]); db.flush()
        workspace = Workspace(owner_id=owner.id, personal=True)
        db.add(workspace); db.flush()
        jobs = []
        for status, code in [('ready', None), ('error', 'worker_lost'), ('error', 'source_not_found')]:
            upload = Upload(workspace_id=workspace.id, media_type='audio', size_bytes=123, duration_seconds=42.0)
            db.add(upload); db.flush()
            source = object_path(settings().storage, upload.id)
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(b"PRIVATE_SOURCE")
            job = Job(upload_id=upload.id, status=status, error_code=code, created_at=now(), finished_at=now())
            db.add(job); db.flush(); jobs.append(job.id)
        db.add(TranscriptVersion(job_id=jobs[0], version=1, created_at=now(),
                                 segments=[{'start': 0, 'end': 1, 'text': 'PRIVATE_TRANSCRIPT'}]))
        db.add(LoginSession(account_id=owner.id, token_hash=token_digest(token), expires_at=now()+timedelta(hours=1)))
        staff_id, owner_id, workspace_id = staff.id, owner.id, workspace.id
    response = client.post('/support/login', json={'email':'support@example.test','password':password})
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    return client, {'Authorization':'Bearer '+response.json()['access_token']}, {'Authorization':'Bearer '+token}, staff_id, owner_id, workspace_id, jobs


def test_list_metadata_and_audit(scenario):
    c, staff, _, actor, owner, _, jobs = scenario
    response = c.get('/support/jobs', headers=staff)
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 3
    assert {r['id'] for r in rows} == {str(j) for j in jobs}
    for r in rows:
        assert set(r) == {'id','status','duration_seconds','error_code','owner_id'}
        assert r['owner_id'] == str(owner) and r['duration_seconds'] == 42
    assert {r['id']: (r['status'], r['error_code']) for r in rows} == {
        str(jobs[0]): ('ready', None), str(jobs[1]): ('error', 'worker_lost'),
        str(jobs[2]): ('error', 'source_not_found'),
    }
    assert 'PRIVATE_TRANSCRIPT' not in response.text
    assert 'PRIVATE_SOURCE' not in response.text
    with Session(engine()) as db:
        assert db.scalar(select(SupportAudit).where(SupportAudit.action=='list_jobs')).actor_id == actor


def test_ordinary_user_and_anonymous_denied(scenario):
    c, _, owner, *_ = scenario
    assert c.get('/support/jobs', headers=owner).status_code == 401
    assert c.get('/support/jobs').status_code == 401


def test_support_cannot_read_user_routes(scenario):
    c, staff, owner, _, _, _, jobs = scenario
    path = f'/transcripts/{jobs[0]}'
    assert c.get(path, headers=owner).json()['text'] == 'PRIVATE_TRANSCRIPT'
    for route in [path, path+'/versions', path+'/export/txt', f'/jobs/{jobs[0]}', '/workspaces/personal']:
        r = c.get(route, headers=staff)
        assert r.status_code == 401
        assert 'PRIVATE_TRANSCRIPT' not in r.text
    assert c.patch(path, headers=staff, json={'expected_version':1,'texts':['changed']}).status_code == 401


def test_support_api_has_no_source_balance_tariff_or_impersonation(scenario):
    c, staff, _, _, owner, _, jobs = scenario
    for method, path in [('GET',f'/support/jobs/{jobs[0]}/source'),('GET',f'/support/jobs/{jobs[0]}/transcript'),
                         ('PATCH',f'/support/accounts/{owner}/balance'),('PATCH',f'/support/accounts/{owner}/tariff'),
                         ('POST',f'/support/accounts/{owner}/impersonate')]:
        assert c.request(method,path,headers=staff).status_code in (404,405)
    # These are namespace checks, not tests of future M3 routes.


def test_retry_and_audit_atomic(scenario, monkeypatch):
    c, staff, _, actor, _, _, jobs = scenario
    calls=[]
    def reserve(db, job, upload, workspace):
        calls.append((job.id, workspace.owner_id)); return True
    monkeypatch.setattr(c.app.state,'reserve_retry_minutes',reserve,raising=False)
    path=f'/support/jobs/{jobs[1]}/retry'
    assert c.post(path,headers=staff).status_code == 202
    assert c.post(path,headers=staff).status_code == 409
    assert len(calls)==1
    with Session(engine()) as db:
        job=db.get(Job,jobs[1]); assert (job.status,job.error_code,job.finished_at,job.attempt_id,job.lease_until)==('queued',None,None,None,None)
        rows=db.scalars(select(SupportAudit).where(SupportAudit.action=='retry')).all()
        assert len(rows)==1 and rows[0].actor_id==actor and rows[0].job_id==jobs[1]


def test_retry_denied_without_reservation_or_wrong_failure(scenario, monkeypatch):
    c, staff, _, _, _, _, jobs=scenario
    path=f'/support/jobs/{jobs[1]}/retry'
    monkeypatch.delattr(c.app.state,'reserve_retry_minutes',raising=False)
    assert c.post(path,headers=staff).status_code==503
    monkeypatch.setattr(c.app.state,'reserve_retry_minutes',lambda *args:False,raising=False)
    assert c.post(path,headers=staff).status_code==409
    for job in (jobs[0],jobs[2]):
        assert c.post(f'/support/jobs/{job}/retry',headers=staff).status_code==409
    with Session(engine()) as db:
        assert db.get(Job,jobs[1]).status=='error'
        assert db.scalar(select(SupportAudit).where(SupportAudit.action=='retry')) is None


def test_retry_concurrent(scenario, monkeypatch):
    c, staff, _, _, _, _, jobs=scenario
    monkeypatch.setattr(c.app.state,'reserve_retry_minutes',lambda *args:True,raising=False)
    path=f'/support/jobs/{jobs[1]}/retry'
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:c.post(path,headers=staff).status_code,range(2)))
    assert sorted(results)==[202,409]
    with Session(engine()) as db:
        assert len(db.scalars(select(SupportAudit).where(SupportAudit.action=='retry')).all())==1


def test_login_cannot_impersonate_or_echo_password(scenario):
    c, *_=scenario
    for email in ('owner@example.test','unknown@example.test','support@example.test'):
        r=c.post('/support/login',json={'email':email,'password':'wrong-password'})
        assert r.status_code==401 and 'access_token' not in r.json()
    r=c.post('/support/login',json={'email':'support@example.test','password':'SECRET_MARKER','is_support':True})
    assert r.status_code==422 and 'SECRET_MARKER' not in r.text


def test_guard_denies_future_sensitive_routes(scenario):
    """Test-only routes demonstrate default deny, not future M3 implementation."""
    c, staff, owner, *_ = scenario
    reached = []
    balance_state = {'minutes': 30}

    @c.app.get('/__support_test/source')
    def source():
        reached.append('source')
        return {'content': 'PRIVATE_SOURCE'}

    @c.app.patch('/__support_test/balance')
    def balance():
        reached.append('balance')
        balance_state['minutes'] = 0
        return {'balance': balance_state['minutes']}

    @c.app.get('/support/jobs/private')
    def similar():
        reached.append('similar')
        return {'ok': True}

    for method, path in [('GET', '/__support_test/source'),
                         ('PATCH', '/__support_test/balance'),
                         ('GET', '/support/jobs/private')]:
        response = c.request(method, path, headers=staff)
        assert response.status_code == 401
        assert 'PRIVATE_SOURCE' not in response.text
    assert reached == []
    assert balance_state['minutes'] == 30
    assert c.get('/__support_test/source', headers=owner).status_code == 200
    assert c.patch('/__support_test/balance', headers=owner).status_code == 200
    assert reached == ['source', 'balance']


def test_audit_failure_rolls_back_retry(scenario, monkeypatch):
    from fastapi import HTTPException
    import app.support as support
    c, staff, _, _, _, _, jobs = scenario
    monkeypatch.setattr(c.app.state, 'reserve_retry_minutes', lambda *args: True, raising=False)
    def fail(*args):
        raise HTTPException(503, 'audit_unavailable')
    monkeypatch.setattr(support, 'audit', fail)
    assert c.post(f'/support/jobs/{jobs[1]}/retry', headers=staff).status_code == 503
    with Session(engine()) as db:
        assert db.get(Job, jobs[1]).status == 'error'
        assert db.scalar(select(SupportAudit).where(SupportAudit.action == 'retry')) is None


def test_revoked_support_role(scenario):
    c, staff, _, actor, *_ = scenario
    with Session(engine()) as db, db.begin():
        db.get(Account, actor).is_support = False
    assert c.get('/support/jobs', headers=staff).status_code == 403
    assert c.get('/auth/me', headers=staff).status_code == 401


def test_expired_support_session(scenario):
    c, staff, _, actor, *_ = scenario
    with Session(engine()) as db, db.begin():
        db.scalar(select(LoginSession).where(LoginSession.account_id == actor)).expires_at = now() - timedelta(seconds=1)
    assert c.get('/support/jobs', headers=staff).status_code == 401


def test_retry_requires_existing_source(scenario, monkeypatch):
    c, staff, _, _, _, _, jobs = scenario
    with Session(engine()) as db:
        upload_id = db.get(Job, jobs[1]).upload_id
    object_path(settings().storage, upload_id).unlink()
    def must_not_reserve(*args):
        pytest.fail('Missing source must be rejected before reserving minutes')
    monkeypatch.setattr(c.app.state, 'reserve_retry_minutes', must_not_reserve, raising=False)
    assert c.post(f'/support/jobs/{jobs[1]}/retry', headers=staff).status_code == 409
    with Session(engine()) as db:
        assert db.get(Job, jobs[1]).status == 'error'
        assert db.scalar(select(SupportAudit).where(SupportAudit.action == 'retry')) is None

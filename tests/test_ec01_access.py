"""EC-01: T-07 -> SR-06 (AC-06.1/2) -> D-01."""
from datetime import timedelta
from secrets import token_urlsafe
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import token_digest
from app.db import engine, now
from app.models import Account, Job, LoginSession, TranscriptVersion, Upload, Workspace


def test_ec01_foreign_transcript_isolation(client):
    # Synthetic ready jobs; no real media or credentials in the evidence.
    records = []
    with Session(engine()) as db, db.begin():
        for name in ('alice', 'bob'):
            account = Account(email=f'ec01-{name}@example.test')
            db.add(account)
            db.flush()
            token = token_urlsafe(32)
            db.add(LoginSession(account_id=account.id, token_hash=token_digest(token),
                                expires_at=now() + timedelta(hours=1)))
            space = Workspace(owner_id=account.id, personal=True)
            db.add(space)
            db.flush()
            upload = Upload(workspace_id=space.id, media_type='audio',
                            size_bytes=100, duration_seconds=1)
            db.add(upload)
            db.flush()
            job = Job(upload_id=upload.id, status='ready', created_at=now(), finished_at=now())
            db.add(job)
            db.flush()
            marker = f'EC01 synthetic {name} protected text'
            db.add(TranscriptVersion(job_id=job.id, version=1, created_at=now(),
                                     segments=[{'start': 0, 'end': 1, 'text': marker}]))
            records.append((account.id, space.id, job.id, marker,
                            {'Authorization': f'Bearer {token}'}))
    alice, bob = records
    own = client.get(f'/transcripts/{alice[2]}', headers=alice[4])
    foreign_owner = client.get(f'/transcripts/{bob[2]}', headers=bob[4])
    assert own.status_code == foreign_owner.status_code == 200
    assert own.json()['text'] == alice[3]
    assert foreign_owner.json()['text'] == bob[3]
    print(f'AC-06.1: own={own.status_code}; other owner={foreign_owner.status_code}; distinct text verified')

    url = f'/transcripts/{bob[2]}'
    missing = client.get(f'/transcripts/{uuid4()}', headers=alice[4])
    assert missing.status_code == 404
    for path in (url, url + '/versions', url + '/export/txt', f'/jobs/{bob[2]}'):
        denied = client.get(path, headers=alice[4])
        assert denied.status_code == 404
        assert denied.json() == missing.json() == {'detail': 'not_found'}
        assert bob[3] not in denied.text
        print(f'AC-06.2 / related: GET {path.replace(str(bob[2]), "<foreign-id>")} -> {denied.status_code}; no protected content')
    spoofed = client.get(url, headers=alice[4], params={'user_id': str(bob[0]), 'workspace_id': str(alice[1])})
    assert spoofed.status_code == 404 and spoofed.json() == missing.json()
    edit = client.patch(url, headers=alice[4], json={'expected_version': 1, 'texts': ['denied change']})
    assert edit.status_code == 404 and edit.json() == missing.json()
    assert bob[3] not in edit.text
    after = client.get(url, headers=bob[4])
    assert after.status_code == 200 and after.json() == foreign_owner.json()
    with Session(engine()) as db:
        versions = db.scalars(select(TranscriptVersion).where(TranscriptVersion.job_id == bob[2])).all()
        assert len(versions) == 1 and versions[0].version == 1
        assert versions[0].segments[0]['text'] == bob[3]
        assert db.get(Job, bob[2]).status == 'ready'
    print(f'ID spoof={spoofed.status_code}; foreign PATCH={edit.status_code}; owner read={after.status_code}; DB unchanged')

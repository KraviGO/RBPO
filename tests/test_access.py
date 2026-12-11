"""Matrix and object-scope tests using real sessions and persisted synthetic objects."""
import pytest
from fastapi import Request
from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.access import Action, Scope, authorize_object
from app.auth import DB
from app.auth_guard import CurrentUserId
from app.db import Base
from test_auth import client, register, login  # noqa: F401
from test_workspaces import scenario, join  # noqa: F401


class SyntheticObject(Base):
    __tablename__ = 'test_access_objects'
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int | None] = mapped_column(ForeignKey('workspaces.id'))
    personal_owner_id: Mapped[int | None] = mapped_column(ForeignKey('users.id'))
    content: Mapped[str] = mapped_column(String(100))


def load_scope(db, object_id):
    obj = db.get(SyntheticObject, object_id)
    return None if obj is None else Scope(obj.workspace_id, obj.personal_owner_id)


@pytest.fixture
def access_case(scenario):
    c, users, pro, w = scenario
    join(scenario, actor=1, role='editor')
    join(scenario, actor=2, role='viewer')
    r = register(c, email='outsider@example.com')
    assert r.status_code == 201
    token = login(c, email='outsider@example.com').json()['access_token']
    users.append((r.json()['id'], {'Authorization': 'Bearer ' + token}))
    # Free editor, Pro viewer; only the owner's tariff governs shared operations.
    pro.add(users[2][0])
    other = c.post('/workspaces', json={'name': 'Other'}, headers=users[2][1])
    assert other.status_code == 201
    with c.app.state.session_factory() as db:
        db.add_all([
            SyntheticObject(id=1, workspace_id=w, content='shared synthetic'),
            SyntheticObject(id=2, personal_owner_id=users[1][0], content='personal synthetic'),
            SyntheticObject(id=3, workspace_id=other.json()['id'], content='foreign synthetic'),
        ])
        db.commit()

    # Test-only route; real M2 handlers must call the same policy with fixed actions.
    @c.app.post('/__access_test/{object_id}/{action}')
    def probe(object_id: int, action: Action, request: Request, db: DB,
              actor_id: CurrentUserId, workspace_id: int | None = None,
              export_format: str = 'txt', user_id: int | None = None):
        grant = authorize_object(request, db, actor_id, object_id, action,
                                 load_scope=load_scope, claimed_workspace_id=workspace_id,
                                 export_format=export_format)
        obj = db.get(SyntheticObject, object_id)
        if action == Action.EDIT_TRANSCRIPT:
            obj.content = 'edited synthetic'
            db.commit()
        return {'role': grant.role, 'owner_id': grant.owner_id, 'content': obj.content}

    return c, users, pro, w


# Independent expected permissions; do not derive expected results from policy.
EXPECTED = {
    0: {'read_workspace', 'read_transcript', 'edit_transcript', 'upload_file',
        'export_transcript', 'read_source', 'read_versions', 'read_job', 'delete_source',
        'invite', 'revoke_invite', 'remove_member', 'change_role'},
    1: {'read_workspace', 'read_transcript', 'edit_transcript', 'upload_file',
        'export_transcript', 'read_versions', 'read_job'},
    2: {'read_workspace', 'read_transcript', 'export_transcript'},
    3: set(),
}


def call(case, actor, action, obj=1, **params):
    c, users, _, _ = case
    return c.post(f'/__access_test/{obj}/{action}', headers=users[actor][1], params=params)


@pytest.mark.parametrize('actor', [0, 1, 2, 3])
def test_role_matrix(access_case, actor):
    for action in Action:
        r = call(access_case, actor, action.value)
        expected = 200 if action.value in EXPECTED[actor] else (404 if actor == 3 else 403)
        assert r.status_code == expected, (actor, action, r.text)
        if expected != 200:
            assert 'content' not in r.json()
        else:
            assert r.json()['owner_id'] == access_case[1][0][0]


def test_free_personal_space(access_case):
    for action in ('read_transcript', 'edit_transcript', 'upload_file', 'export_transcript', 'delete_source', 'read_source'):
        assert call(access_case, 1, action, obj=2).status_code == 200
    for action in ('invite', 'remove_member', 'change_role'):
        assert call(access_case, 1, action, obj=2).status_code == 403
    assert call(access_case, 1, 'export_transcript', obj=2, export_format='srt').status_code == 403
    assert call(access_case, 2, 'read_transcript', obj=2).status_code == 404


def test_tariff_and_role_independent(access_case):
    assert call(access_case, 1, 'edit_transcript').status_code == 200
    assert call(access_case, 2, 'edit_transcript').status_code == 403
    assert call(access_case, 1, 'export_transcript', export_format='srt').status_code == 200
    assert call(access_case, 2, 'export_transcript', export_format='docx').status_code == 200


def test_expired_owner_pro(access_case):
    _, users, pro, _ = access_case
    pro.remove(users[0][0])
    for action in ('edit_transcript', 'upload_file'):
        assert call(access_case, 1, action).status_code == 403
        assert call(access_case, 0, action).status_code == 200
    for actor in (0, 1, 2):
        assert call(access_case, actor, 'read_transcript').status_code == 200
        assert call(access_case, actor, 'export_transcript').status_code == 200
        assert call(access_case, actor, 'export_transcript', export_format='docx').status_code == 403
    assert call(access_case, 0, 'invite').status_code == 403
    assert call(access_case, 0, 'remove_member').status_code == 200
    assert call(access_case, 0, 'revoke_invite').status_code == 200


def test_foreign_object_and_spoofing(access_case):
    c, users, _, w = access_case
    for obj in (3, 999):
        r = call(access_case, 1, 'read_transcript', obj=obj, workspace_id=w, user_id=users[2][0])
        assert r.status_code == 404 and r.json() == {'detail': 'Not found'}
    assert call(access_case, 1, 'read_transcript', obj=3).status_code == 404
    assert call(access_case, 1, 'read_transcript', obj=1, workspace_id=999).status_code == 404
    assert call(access_case, 2, 'edit_transcript', user_id=users[0][0]).status_code == 403
    with c.app.state.session_factory() as db:
        assert db.get(SyntheticObject, 1).content == 'shared synthetic'
        assert db.get(SyntheticObject, 3).content == 'foreign synthetic'


def test_removed_member_loses_object_access(access_case):
    c, users, _, w = access_case
    assert call(access_case, 1, 'read_transcript').status_code == 200
    assert c.delete(f'/workspaces/{w}/members/{users[1][0]}', headers=users[0][1]).status_code == 204
    assert call(access_case, 1, 'read_transcript').status_code == 404
    assert call(access_case, 1, 'edit_transcript').status_code == 404


def test_missing_provider_and_authentication(access_case):
    c, _, _, _ = access_case
    del c.app.state.has_active_pro
    assert call(access_case, 1, 'upload_file').status_code == 403
    assert call(access_case, 0, 'invite').status_code == 403
    assert call(access_case, 1, 'export_transcript', export_format='srt').status_code == 403
    assert call(access_case, 1, 'read_transcript').status_code == 200
    assert c.post('/__access_test/1/read_transcript').status_code == 401


def test_source_access_owner_only(access_case):
    _, users, pro, _ = access_case
    assert call(access_case, 0, 'read_source').status_code == 200
    for editor_pro in (False, True):
        if editor_pro:
            pro.add(users[1][0])
        r = call(access_case, 1, 'read_source')
        assert r.status_code == 403
        assert 'content' not in r.json()
    r = call(access_case, 2, 'read_source')
    assert r.status_code == 403
    assert 'content' not in r.json()
    assert call(access_case, 3, 'read_source').status_code == 404
    pro.discard(users[1][0])
    assert call(access_case, 1, 'read_source', obj=2).status_code == 200
    assert call(access_case, 2, 'read_source', obj=2).status_code == 404

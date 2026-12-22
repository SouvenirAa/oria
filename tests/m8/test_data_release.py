import json

import pytest

from scripts.m8.data_release import TABLES, backup_gate, inside, sha, staged, target_dsn
from scripts.m8 import data_release as release
from scripts.m8.data_vectors import point_hash


@pytest.mark.parametrize('key', ('../a', 'data/../../a', 'C:\\data\\a', '/etc/a', 'data/a:b'))
def test_package_paths_cannot_escape(tmp_path, key):
    with pytest.raises(ValueError):
        inside(tmp_path, key)


def test_relative_path_preserves_runtime_hierarchy(tmp_path):
    assert inside(tmp_path, 'data/media/example.png') == tmp_path / 'data/media/example.png'


@pytest.mark.parametrize('dsn', (
    'postgresql://oria:oria_dev@127.0.0.1:55433/oria',
    'postgresql://oria_integration:secret@127.0.0.1:5432/oria_integration',
    'postgresql://oria_integration:secret@remote:5432/oria_integration',
    'postgresql://oria_integration:secret@postgres/oria_integration?options=bad',
))
def test_import_rejects_source_and_arbitrary_targets(monkeypatch, dsn):
    monkeypatch.setenv('M8_TEST_DSN', dsn)
    with pytest.raises(ValueError):
        target_dsn('M8_TEST_DSN')


def test_explicit_integration_target(monkeypatch):
    dsn = 'postgresql+asyncpg://oria_integration:secret@postgres:5432/oria_integration'
    monkeypatch.setenv('M8_TEST_DSN', dsn)
    assert target_dsn('M8_TEST_DSN').startswith('postgresql://')


def test_export_allowlist_excludes_private_and_permission_state():
    assert not set(TABLES) & {'users', 'messages', 'conversations', 'runs', 'operations',
                             'model_invocations', 'model_cost_authorizations', 'skills',
                             'scheduler_pools', 'user_preferences', 'role_assignments'}
    assert len(TABLES) == len(set(TABLES))


def test_publications_are_staged_without_altering_source_record():
    source = {'state': 'active', 'id': 'id', 'activated_at': '2026-10-29T00:00:00Z'}
    result = staged(source, 'index_publications')
    assert result == dict(source, state='staging')
    assert source['state'] == 'active'


def test_vector_fingerprint_ignores_transport_fields_and_detects_payload_change():
    point = {'id': 'uuid', 'payload': {'publication_id': 'a'}, 'vector': [1.0, 0.1]}
    assert point_hash(point) == point_hash(dict(point, shard_key=None, order_value=None))
    other = json.loads(json.dumps(point)); other['payload']['publication_id'] = 'b'
    assert point_hash(point) != point_hash(other)


def test_backup_gate_requires_real_verified_dump(tmp_path):
    path = tmp_path / 'restore-verification.json'
    path.write_text(json.dumps({'database': 'oria_integration', 'verified': True}), 'utf-8')
    with pytest.raises(ValueError):
        backup_gate(path)
    dump = tmp_path / 'before-import.dump'; dump.write_bytes(b'frozen test dump')
    path.write_text(json.dumps({'database': 'oria_integration', 'verified': True, 'fingerprints_equal': True,
        'model_safety_equal': True, 'backup_sha256': sha(dump), 'backup_bytes': dump.stat().st_size}), 'utf-8')
    assert backup_gate(path)['verified'] is True
    dump.write_bytes(b'changed')
    with pytest.raises(ValueError):
        backup_gate(path)


@pytest.mark.parametrize('problem', (None,'mime_type','width','byte_size','file_bytes','other_source_id'))
def test_only_explicit_equal_content_asset_is_reused(tmp_path,monkeypatch,problem):
    path=tmp_path/'data/media/existing.jpg'; path.parent.mkdir(parents=True); path.write_bytes(b'approved fixture image')
    source={'id':release.MEDIA_CONTENT_ALIAS['source_asset_id'],'sha256':sha(path),
            'mime_type':'image/jpeg','width':733,'height':550,'byte_size':path.stat().st_size}
    target=source|{'id':release.MEDIA_CONTENT_ALIAS['existing_asset_id'],'file_key':'data/media/existing.jpg'}
    monkeypatch.setattr(release,'MEDIA_CONTENT_ALIAS',release.MEDIA_CONTENT_ALIAS|{'sha256':source['sha256']})
    if problem in ('mime_type','width','byte_size'):
        target[problem]='bad' if problem=='mime_type' else 0
    elif problem=='file_bytes': path.write_bytes(b'corrupted')
    elif problem=='other_source_id': source['id']='00000000-0000-0000-0000-000000000001'
    if problem is None:
        release.validate_media_alias(source,target,tmp_path)
    else:
        with pytest.raises(ValueError): release.validate_media_alias(source,target,tmp_path)

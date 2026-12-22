import gzip
import hashlib
import json
from unittest.mock import AsyncMock, Mock
from uuid import UUID
from zipfile import ZipFile

import pytest
from qdrant_client import QdrantClient, models

from scripts.dataset import restore


@pytest.fixture
def release(tmp_path):
    manifest = {'assets': [{'name': 'a.zip'}, {'name': 'b.zip'}], 'tables': [], 'vectors': []}
    files = {}

    def entry(key, records, **fields):
        data = gzip.compress(''.join(line + '\n' for line in records).encode())
        files[key] = data
        return dict(fields, path=key, count=len(records), bytes=len(data), sha256=hashlib.sha256(data).hexdigest())

    content = {name: [json.dumps({field: active})] for name, (field, active, _) in restore.POINTERS.items()}
    content['index_publications'] = []
    for i, (kind, name, table) in enumerate(zip(('product', 'knowledge'), restore.COLLECTIONS,
                                                 ('products', 'knowledge_chunks')), 1):
        content['index_publications'].append(json.dumps(dict(id=kind, index_kind=kind, state='active',
            scope='public', vector_collection=name, embedding_model='qwen3.7-text-embedding', embedding_dimension=1024)))
        ids = [str(UUID(int=n)) for n in range(i * 10, i * 10 + 2)]
        content[table] = ['{"id":"' + item + '","numeric":0.1234567890123456789}' for item in ids]
        payload = dict(publication_id=kind, scope='public', index_kind=kind)
        points = [json.dumps(dict(id=item, payload=payload, vector=[1.0] + [0.0] * 1023)) for item in ids]
        manifest['vectors'].append(entry(f'vectors/{name}.jsonl.gz', points, collection=name,
            expected_table=table, dimension=1024, distance='Cosine', payload_schema={}))
    for name in restore.TABLES:
        manifest['tables'].append(entry(f'tables/{name}.jsonl.gz', content.get(name, []), table=name))
    with ZipFile(tmp_path / 'a.zip', 'w') as archive:
        for key, data in files.items():
            archive.writestr(key, data)
    with ZipFile(tmp_path / 'b.zip', 'w') as archive:
        archive.writestr('artifacts/data/media/image.jpg', b'image')
        archive.writestr('artifacts/policies/test.json', b'{}\r\n')
    policy = tmp_path / 'runtime/policies/test.json'
    policy.parent.mkdir(parents=True)
    policy.write_bytes(b'{}\r\n')
    return manifest


def install(tmp_path, release):
    restore.unpack(tmp_path, release, tmp_path / 'work', tmp_path / 'runtime')


def test_multivolume_retry_requires_identical_files_and_read_only_policies(tmp_path, release):
    policy = tmp_path / 'runtime/policies/test.json'
    image = tmp_path / 'runtime/data/media/image.jpg'
    policy.unlink()
    with pytest.raises(ValueError, match='策略'):
        install(tmp_path, release)
    assert not policy.exists() and image.read_bytes() == b'image'
    policy.write_bytes(b'{}\n')
    with pytest.raises(ValueError, match='策略'):
        install(tmp_path, release)
    assert policy.read_bytes() == b'{}\n'
    policy.write_bytes(b'{}\r\n')
    install(tmp_path, release)
    image.write_bytes(b'other')
    with pytest.raises(ValueError, match='image.jpg'):
        install(tmp_path, release)
    assert image.read_bytes() == b'other'


@pytest.mark.parametrize('key', ['artifacts/data/../../outside', 'artifacts/data/C:/a',
    'artifacts/data/..\\escape', 'artifacts/app/main.py', 'tables/users.jsonl.gz', 'tables/products.jsonl.gz'])
def test_zip_rejects_traversal_unknown_and_repeated_members(tmp_path, release, key):
    with ZipFile(tmp_path / 'b.zip', 'a') as archive:
        archive.writestr(key, b'bad')
    with pytest.raises(ValueError):
        install(tmp_path, release)
    assert not (tmp_path / 'outside').exists()


def test_interrupted_copy_never_publishes_partial_data(tmp_path, release, monkeypatch):
    def fail(source, target, length):
        target.write(source.read(1))
        raise OSError('interrupted')

    with monkeypatch.context() as patch:
        patch.setattr(restore.shutil, 'copyfileobj', fail)
        with pytest.raises(OSError, match='interrupted'):
            install(tmp_path, release)
    assert not list((tmp_path / 'work/vectors').iterdir())
    install(tmp_path, release)


def test_missing_or_changed_inner_archive_is_rejected(tmp_path, release):
    release['assets'].pop(0)
    with pytest.raises(ValueError, match='缺少'):
        install(tmp_path, release)
    release['assets'].append({'name': 'a.zip'})
    release['tables'][0]['sha256'] = '0' * 64
    with pytest.raises(ValueError, match='校验失败'):
        install(tmp_path, release)


def connection(release, db='oria_full', occupied=False):
    counts = [entry['count'] for entry in release['tables']]
    probe = [False] * (len(counts) - 1) + [occupied]
    return Mock(is_in_transaction=Mock(return_value=True), execute=AsyncMock(),
                fetchval=AsyncMock(side_effect=[db, *probe, *counts]))


async def test_sql_allowlist_and_empty_database_are_checked_before_first_insert(tmp_path, release):
    for conn in (connection(release, db='oria'), connection(release, occupied=True)):
        with pytest.raises(ValueError):
            await restore.import_tables(conn, tmp_path, release)
        assert not any(call.args[0].startswith('INSERT') for call in conn.execute.await_args_list)
    conn = connection(release)
    release['tables'][0]['table'] = 'users'
    with pytest.raises(ValueError, match='允许范围'):
        await restore.import_tables(conn, tmp_path, release)
    conn.execute.assert_not_awaited()


async def test_sql_preserves_postgres_numbers_active_pointers_and_constraints(tmp_path, release):
    install(tmp_path, release)
    conn = connection(release)
    await restore.import_tables(conn, tmp_path / 'work', release)
    calls = [call.args for call in conn.execute.await_args_list]
    assert calls[1] == ('SET CONSTRAINTS ALL DEFERRED',)
    assert calls[-1] == ('SET CONSTRAINTS ALL IMMEDIATE',)
    assert any('0.1234567890123456789' in data for _, data in calls[2:-1])
    assert any('"state": "active"' in data for _, data in calls[2:-1])
    conn = connection(release)
    release['tables'][0]['count'] += 1
    with pytest.raises(ValueError, match='行数不符'):
        await restore.import_tables(conn, tmp_path / 'work', release)


@pytest.fixture
def vectors(tmp_path, release, monkeypatch):
    install(tmp_path, release)
    q = QdrantClient(':memory:')
    close = q.close
    monkeypatch.setattr(q, 'close', lambda: None)

    def client(**kwargs):
        assert kwargs['url'] == 'http://qdrant:6333' and kwargs['trust_env'] is False
        return q

    monkeypatch.setattr(restore, 'QdrantClient', client)
    yield q
    close()


def test_vectors_resume_and_activate_only_after_full_readback(tmp_path, release, vectors, monkeypatch):
    work = tmp_path / 'work'
    first, second = restore.COLLECTIONS
    upsert = vectors.upsert

    def interrupted(name, **kwargs):
        assert kwargs['update_mode'] == models.UpdateMode.INSERT_ONLY
        kwargs['points'] = kwargs['points'][:1]
        upsert(name, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(vectors, 'upsert', interrupted)
        with pytest.raises(ValueError, match='回读'):
            restore.import_vectors(work, release)
    assert vectors.count(first).count == 1 and not restore.live_aliases(vectors)
    spy = Mock(wraps=upsert)
    monkeypatch.setattr(vectors, 'upsert', spy)
    restore.import_vectors(work, release)
    assert [len(call.kwargs['points']) for call in spy.call_args_list] == [1, 2]
    assert restore.live_aliases(vectors) == {'oria_products_public': first, 'oria_knowledge_public': second}
    restore.import_vectors(work, release)
    assert spy.call_count == 2


def test_conflicting_second_collection_blocks_all_writes(tmp_path, release, vectors):
    first, second = restore.COLLECTIONS
    vectors.create_collection(second, vectors_config=models.VectorParams(size=1024, distance=models.Distance.COSINE))
    vectors.upsert(second, points=[models.PointStruct(id=str(UUID(int=20)), payload={'keep': True},
                                                      vector=[1.0] + [0.0] * 1023)])
    with pytest.raises(ValueError, match='冲突'):
        restore.import_vectors(tmp_path / 'work', release)
    assert not vectors.collection_exists(first) and not restore.live_aliases(vectors)
    assert vectors.scroll(second)[0][0].payload == {'keep': True}

"""Install a verified release into the isolated full-data environment."""
from contextlib import closing
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import shutil
import stat
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from qdrant_client import QdrantClient, models

from scripts.m8.data_activate import (
    ALIASES, config_rows, desired_aliases, live_aliases, selected_aliases, switch_aliases,
)
from scripts.m8.data_release import COLLECTIONS, POINTERS, TABLES, inside, rows, sha
from scripts.m8.data_vectors import existing_hashes, point_hash


def _entries(items, field, names, folder):
    if (tuple(item[field] for item in items) != names
            or any(item['path'] != f"{folder}/{item[field]}.jsonl.gz" for item in items)):
        raise ValueError(f'数据集 {folder} 清单与允许范围或依赖顺序不符')
    return {item[field]: item for item in items}


def _install(source, target, policy):
    if policy or target.exists():
        if not target.is_file() or sha(target) != hashlib.file_digest(source, 'sha256').hexdigest():
            raise ValueError(f'已有文件内容不同或策略文件缺失，已保留原状 {target}')
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    # Publish only a complete, CRC-checked file. A concurrent writer wins without being replaced.
    temporary = NamedTemporaryFile(dir=target.parent, delete=False)
    try:
        with temporary:
            shutil.copyfileobj(source, temporary, length=1024 * 1024)
        if os.name == 'nt':
            os.rename(temporary.name, target)  # Windows rename refuses an existing target.
        else:
            os.link(temporary.name, target)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def unpack(directory: Path, manifest: dict, work: Path, root: Path) -> None:
    """The caller verifies the ZIP hashes against the pinned manifest first."""
    tables = _entries(manifest['tables'], 'table', TABLES, 'tables')
    vectors = _entries(manifest['vectors'], 'collection', COLLECTIONS, 'vectors')
    required = {item['path']: item for item in (*tables.values(), *vectors.values())}
    seen = set()
    for asset in manifest['assets']:
        name = asset['name']
        if '/' in name or '\\' in name or not name.endswith('.zip'):
            raise ValueError(f'分卷文件名不合法 {name}')
        print(f'正在解包 {name}', flush=True)
        with ZipFile(inside(directory, name)) as archive:
            for info in archive.infolist():
                key = info.orig_filename
                if (key in seen or info.filename != key or stat.S_ISLNK(info.external_attr >> 16)
                        or '\\' in key or any(part in ('', '.', '..') for part in key.split('/'))):
                    raise ValueError(f'重复或不安全的分卷路径 {key}')
                seen.add(key)
                if key in required:
                    base, relative = work, key
                elif key.startswith(('artifacts/data/', 'artifacts/policies/')):
                    base, relative = root, key.removeprefix('artifacts/')
                else:
                    raise ValueError(f'分卷含未批准路径 {key}')
                target = inside(base, relative)
                if target != base.resolve() / relative:
                    raise ValueError(f'拒绝向符号链接写入 {key}')
                with archive.open(info) as source:
                    _install(source, target, relative.startswith('policies/'))
                if key in required:
                    item = required[key]
                    if info.file_size != item['bytes'] or sha(target) != item['sha256']:
                        raise ValueError(f'解包后文件校验失败 {key}')
    if missing := required.keys() - seen:
        raise ValueError(f'缺少分卷内容 {sorted(missing)}')


async def import_tables(conn, work: Path, manifest: dict) -> None:
    """The caller owns the transaction and writes the completion marker."""
    tables = _entries(manifest['tables'], 'table', TABLES, 'tables')
    if not conn.is_in_transaction() or await conn.fetchval('SELECT current_database()') != 'oria_full':
        raise ValueError('仅允许在 oria_full 的安装事务中导入')
    targets = ', '.join(f'public."{table}"' for table in TABLES)
    await conn.execute(f'LOCK TABLE {targets} IN SHARE ROW EXCLUSIVE MODE')
    for table in TABLES:
        if await conn.fetchval(f'SELECT EXISTS (SELECT 1 FROM public."{table}")'):
            raise ValueError(f'目标表已有数据，拒绝覆盖 {table}')
    config = config_rows(work, manifest)
    for table, (field, active, _) in POINTERS.items():
        if not config[table] or any(row[field] != active for row in config[table]):
            raise ValueError(f'数据集发布状态不正确 {table}')
    # Keep the original cyclic language-annotation constraints and all semantic triggers.
    await conn.execute('SET CONSTRAINTS ALL DEFERRED')
    for table, entry in tables.items():
        stream = rows(work, entry)
        query = (f'INSERT INTO public."{table}" SELECT * FROM '
                 f'jsonb_populate_recordset(NULL::public."{table}", $1::jsonb)')
        while batch := list(islice(stream, 1000)):
            # Pass PostgreSQL JSON numbers verbatim, without a Python float round trip.
            await conn.execute(query, '[' + ','.join(batch) + ']')
        if await conn.fetchval(f'SELECT count(*) FROM public."{table}"') != entry['count']:
            raise ValueError(f'导入后行数不符 {table}')
        if entry['count']:
            print(f"已导入 {table} 共 {entry['count']} 行", flush=True)
    await conn.execute('SET CONSTRAINTS ALL IMMEDIATE')


def _vector_hashes(work, entry, table, publication):
    expected = {}
    ids = {json.loads(raw)['id'] for raw in rows(work, table)}
    for raw in rows(work, entry):
        point = json.loads(raw)
        key, payload = point['id'], point['payload']
        if (key in expected or len(point['vector']) != 1024
                or payload['scope'] != 'public' or payload['publication_id'] != publication['id']
                or payload['index_kind'] != publication['index_kind']):
            raise ValueError(f'向量维度、标识或发布信息不符 {key}')
        expected[key] = point_hash(point)
    if expected.keys() != ids or len(ids) != entry['count'] or len(ids) != table['count']:
        raise ValueError(f"向量与源表标识不符 {entry['collection']}")
    return expected


def import_vectors(work: Path, manifest: dict) -> None:
    tables = _entries(manifest['tables'], 'table', TABLES, 'tables')
    vectors = _entries(manifest['vectors'], 'collection', COLLECTIONS, 'vectors')
    config = config_rows(work, manifest)
    desired = desired_aliases(config)
    if desired != dict(zip(ALIASES.values(), COLLECTIONS, strict=True)):
        raise ValueError('发布指针与预期向量集合不符')
    publications = {row['vector_collection']: row for row in config['index_publications']}
    with closing(QdrantClient(url='http://qdrant:6333', timeout=180,
                              trust_env=False, check_compatibility=False)) as q:
        aliases = live_aliases(q)
        existing = {item.name for item in q.get_collections().collections}
        if not aliases.items() <= desired.items() or not existing <= vectors.keys():
            raise ValueError('Qdrant 卷已有其他集合或别名，拒绝覆盖')

        # Check both target collections before modifying either one on a retry.
        pending = {}
        for name, table in zip(COLLECTIONS, ('products', 'knowledge_chunks'), strict=True):
            print(f'正在核对向量 {name}', flush=True)
            entry = vectors[name]
            if (entry['expected_table'] != table or entry['dimension'] != 1024
                    or entry['distance'] != 'Cosine' or publications[name]['state'] != 'active'):
                raise ValueError(f'向量空间不符 {name}')
            expected = _vector_hashes(work, entry, tables[table], publications[name])
            schema, found = {}, {}
            if name in existing:
                info = q.get_collection(name)
                params = info.config.params.vectors
                schema = {key: val.data_type.value for key, val in info.payload_schema.items()}
                if (not isinstance(params, models.VectorParams) or params.size != 1024
                        or params.distance != models.Distance.COSINE
                        or not schema.items() <= entry['payload_schema'].items()):
                    raise ValueError(f'已有向量集合配置不符 {name}')
                found = existing_hashes(q, name)
                if not found.items() <= expected.items():
                    raise ValueError(f'已有向量点存在冲突，拒绝覆盖 {name}')
            pending[name] = expected, found, schema

        for name, (expected, found, schema) in pending.items():
            entry = vectors[name]
            if name not in existing:
                q.create_collection(name, vectors_config=models.VectorParams(size=1024, distance=models.Distance.COSINE))
            for key, kind in entry['payload_schema'].items() - schema.items():
                q.create_payload_index(name, key, field_schema=models.PayloadSchemaType(kind), wait=True)
            if found != expected:
                points = (models.PointStruct(id=p['id'], vector=p['vector'], payload=p['payload'])
                          for p in map(json.loads, rows(work, entry)) if p['id'] not in found)
                while batch := list(islice(points, 128)):
                    q.upsert(name, points=batch, wait=True, update_mode=models.UpdateMode.INSERT_ONLY)
                if existing_hashes(q, name) != expected:
                    raise ValueError(f'向量、标识或载荷回读不符 {name}')
            print(f'已核验 {name} 共 {len(expected)} 个向量点', flush=True)
        switch_aliases(q, selected_aliases(aliases), desired)

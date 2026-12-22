"""Explicit public-data release from the stopped-development dataset into integration.

No .env loading, model clients, whole-database replacement, deletion, or activation.
Raw exports retain source IDs and exact PostgreSQL JSON numbers. Source connections
are read-only; the only supported write target is the isolated integration database.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
from urllib.parse import urlsplit
from uuid import UUID

import asyncpg
from qdrant_client import QdrantClient, models

ROOT = Path(__file__).resolve().parents[2] if __package__ else Path.cwd()
DEFAULT = ROOT / 'data/reports/m8-20261106/data-release'
SOURCE = 'postgresql://oria:oria_dev@127.0.0.1:55433/oria'
COLLECTIONS = ('oria_products_qwen37_1024_m4_20261101',
               'oria_knowledge_qwen37_1024_k6_20261029')
# Explicit public data only. Excludes private state, historical model billing,
# authorizations, operational queues, scheduler state and platform governance.
TABLES = (
    'manufacturers', 'source_imports', 'media_assets', 'benchmark_targets',
    'benchmark_suites', 'benchmark_metrics', 'benchmark_runs', 'benchmark_values',
    'benchmark_target_matches', 'benchmark_value_references', 'benchmark_selections',
    'products', 'product_identifiers', 'source_records', 'manufacturer_aliases',
    'cpu_specs', 'motherboard_specs', 'gpu_specs', 'ram_specs', 'storage_specs',
    'psu_specs', 'cooler_specs', 'case_specs', 'fan_specs', 'offers',
    'price_observations', 'product_reference_prices', 'product_price_estimates',
    'category_manufacturer_images', 'product_images', 'catalog_publications',
    'evidence_records', 'knowledge_documents', 'knowledge_chunks',
    'language_annotations', 'chunk_translations', 'product_aliases',
    'search_terminology', 'dictionary_releases', 'policy_versions',
    'index_publications', 'cpu_board_support', 'product_power_facts',
    'product_installation_facts', 'document_domain_scopes', 'chunk_domain_scopes',
)
CACHE_TABLES = ('query_translation_cache', 'rerank_result_cache')
POINTERS = {'index_publications': ('state', 'active', 'staging'),
            'catalog_publications': ('state', 'active', 'validated'),
            'policy_versions': ('state', 'active', 'validated'),
            'dictionary_releases': ('status', 'published', 'validated')}
# This single content collision was measured and explicitly approved by the
# root release review. It is an asset deduplication, never product-ID merging.
MEDIA_CONTENT_ALIAS = {
    'source_asset_id': '331416b6-3a87-53e6-bd0d-42a8dfcc0d0c',
    'existing_asset_id': 'e101845d-5cd2-5ac2-8cf0-2c97fc031f9c',
    'sha256': 'bd076c12ebac8d962c9157be539aa32355aea6ec62df90948f527e27b9743c79',
}
MEDIA_FOREIGN_KEYS = {'products': 'main_image_asset_id', 'product_images': 'asset_id'}


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', 'utf-8')


def inside(root, key):
    """Reject path traversal and Windows absolute paths even on Linux."""
    key = str(key).replace('\\', '/')
    if key.startswith('/') or ':' in key or '..' in key.split('/'):
        raise ValueError('Release paths must be relative and contained')
    path = (Path(root) / key).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError('Release path escapes package')
    return path


def rows(package, entry):
    path = inside(package, entry['path'])
    if sha(path) != entry['sha256']:
        raise ValueError('Release artifact SHA differs: ' + entry['path'])
    with gzip.open(path, 'rt', encoding='utf-8') as stream:
        for line in stream:
            if line.strip():
                yield line.strip()


def target_dsn(env_name):
    dsn = os.environ.get(env_name, '').replace('postgresql+asyncpg:', 'postgresql:')
    p = urlsplit(dsn)
    if (p.scheme not in ('postgres', 'postgresql') or p.path != '/oria_integration'
            or p.username != 'oria_integration' or p.hostname not in ('postgres', '127.0.0.1')
            or (p.hostname == '127.0.0.1' and p.port != 55435) or p.query or p.fragment):
        raise ValueError('Only explicit oria_integration target supported')
    return dsn


def staged(row, table):
    value = dict(row)
    if table in POINTERS:
        field, active, pending = POINTERS[table]
        if value[field] == active:
            value[field] = pending
    return value


def backup_gate(path):
    gate = json.loads(Path(path).read_text('utf-8'))
    dump = Path(path).parent / 'before-import.dump'
    if (gate.get('database') != 'oria_integration' or gate.get('verified') is not True
            or gate.get('fingerprints_equal') is not True or gate.get('model_safety_equal') is not True
            or not dump.is_file() or sha(dump) != gate.get('backup_sha256')
            or dump.stat().st_size != gate.get('backup_bytes')):
        raise ValueError('An actual restored and fingerprint-verified integration backup is required')
    return gate


async def private_fingerprints(c):
    result = {}
    for record in await c.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename"):
        table = record['tablename']
        if table in TABLES:
            continue
        safe = table.replace('"', '""')
        result[table] = dict(await c.fetchrow('''SELECT count(*) AS count, md5(COALESCE(
            string_agg(row_hash,'' ORDER BY row_hash),'')) AS md5 FROM
            (SELECT md5(to_jsonb(t)::text) AS row_hash FROM public."'''+safe+'" t) h'))
    return result


def validate_media_alias(source, target, runtime_root):
    if ({'source_asset_id':source['id'], 'existing_asset_id':target['id'], 'sha256':source['sha256']}
            != MEDIA_CONTENT_ALIAS):
        raise ValueError('An additional media-content ID collision requires review')
    if any(source[k] != target[k] for k in ('sha256','mime_type','width','height','byte_size')):
        raise ValueError('Same-SHA media metadata conflicts; preserve both records for review')
    if runtime_root is None:
        raise ValueError('Approved content alias requires the actual integration runtime files')
    path = inside(runtime_root, target['file_key'])
    if sha(path) != source['sha256'] or path.stat().st_size != source['byte_size']:
        raise ValueError('Existing content asset bytes differ from the source')


async def reconcile_media_stage(c, runtime_root):
    collisions = await c.fetch('''SELECT to_jsonb(r)::text AS source_row,to_jsonb(t)::text AS target_row
        FROM m8_stage r JOIN media_assets t ON t.sha256=r.sha256 WHERE t.id<>r.id''')
    result = []
    for item in collisions:
        source = json.loads(item['source_row']); target = json.loads(item['target_row'])
        validate_media_alias(source,target,runtime_root)
        await c.execute('DELETE FROM m8_stage WHERE id=$1', UUID(source['id']))
        await c.execute('INSERT INTO m8_stage SELECT * FROM media_assets WHERE id=$1', UUID(target['id']))
        result.append({'source_asset_id':source['id'],'existing_asset_id':target['id'],
                       'sha256':source['sha256'],'source_asset_record':source,'canonical_asset_record':target,
                       'reason':'explicitly_approved_equal_content_sha_mime_dimensions_and_bytes',
                       'existing_asset_unchanged':True})
    return result


def local_refs(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from local_refs(item)
    elif isinstance(value, list):
        for item in value:
            yield from local_refs(item)
    elif isinstance(value, str) and value.replace('\\', '/').startswith('data/'):
        # Locator suffixes refer to a region inside the same archived file.
        yield value.split('#')[0]


async def export(package):
    package = package.resolve()
    if (package / 'manifest.json').exists():
        raise ValueError('Sealed export already exists; do not overwrite it')
    started = time.perf_counter()
    manifest = {'format': 'oria-m8-public-release-v1', 'created_at': datetime.now(timezone.utc).isoformat(),
                'source': {'database': 'oria', 'read_only': True}, 'tables': [], 'offline_caches': [],
                'vectors': [], 'artifacts': [], 'artifact_missing': [], 'new_model_calls': 0,
                'activation_performed': False, 'private_data_exported': False}
    required = {}
    source_ids = {}
    c = await asyncpg.connect(SOURCE, timeout=8,
        server_settings={'default_transaction_read_only': 'on', 'application_name': 'm8-readonly-export'})
    try:
        if await c.fetchval('SELECT current_database()') != 'oria':
            raise ValueError('Wrong source database')
        async with c.transaction(readonly=True, isolation='repeatable_read'):
            manifest['source'].update(schema_revision=await c.fetchval('SELECT version_num FROM alembic_version'),
                database_bytes=await c.fetchval('SELECT pg_database_size(current_database())'),
                snapshot=await c.fetchval('SELECT txid_current_snapshot()::text'))
            for table in TABLES + CACHE_TABLES:
                cols = [dict(r) for r in await c.fetch('''SELECT column_name,udt_name FROM information_schema.columns
                    WHERE table_schema='public' AND table_name=$1 ORDER BY ordinal_position''', table)]
                pk = [r['column_name'] for r in await c.fetch('''SELECT k.column_name FROM information_schema.table_constraints t
                    JOIN information_schema.key_column_usage k USING(constraint_catalog,constraint_schema,constraint_name)
                    WHERE t.table_schema='public' AND t.table_name=$1 AND t.constraint_type='PRIMARY KEY'
                    ORDER BY k.ordinal_position''', table)]
                if not cols or not pk:
                    raise ValueError('Missing explicit public table or primary key: ' + table)
                key = ('offline-caches/' if table in CACHE_TABLES else 'tables/') + table + '.jsonl.gz'
                path = inside(package, key); path.parent.mkdir(parents=True, exist_ok=True)
                count = 0; ids = []
                with gzip.open(path, 'wt', encoding='utf-8', compresslevel=4, newline='\n') as stream:
                    query = 'SELECT to_jsonb(t)::text AS value FROM "' + table + '" t ORDER BY ' + ','.join('"'+p+'"' for p in pk)
                    async for record in c.cursor(query, prefetch=512):
                        text = record['value']; stream.write(text + '\n'); count += 1
                        row = json.loads(text)
                        if table in ('products', 'knowledge_chunks'):
                            ids.append(row['id'])
                        # Runtime file closure; provenance-only archives remain on source.
                        for field in ('file_key', 'content_ref', 'manifest_uri', 'validation_report_uri',
                                      'validation_report_ref', 'sparse_artifact_key', 'language_eval_report_ref'):
                            value = row.get(field)
                            if isinstance(value, str) and value.replace('\\', '/').startswith(('data/', 'policies/')):
                                required.setdefault(value, set()).add(table + '.' + field)
                        if table in ('evidence_records', 'knowledge_chunks'):
                            for value in local_refs({k: row.get(k) for k in ('locator', 'source_regions')}):
                                required.setdefault(value, set()).add(table + '.locator')
                entry = {'table': table, 'count': count, 'path': key, 'sha256': sha(path),
                         'bytes': path.stat().st_size, 'columns': cols, 'primary_key': pk}
                manifest['offline_caches' if table in CACHE_TABLES else 'tables'].append(entry)
                if ids: source_ids[table] = set(ids)
                print(json.dumps({'exported': table, 'rows': count, 'bytes': entry['bytes']}), flush=True)
            manifest['source']['reconciliation'] = {
                'missing_main_image': await c.fetchval('''SELECT count(*) FROM products p WHERE NOT EXISTS
                    (SELECT 1 FROM product_images i WHERE i.product_id=p.id AND i.role='main' AND i.asset_id=p.main_image_asset_id)'''),
                'cached_benchmark_mismatch': await c.fetchval('''SELECT count(*) FROM products p JOIN benchmark_values v
                    ON v.id=p.default_benchmark_value_id WHERE p.default_benchmark_score IS DISTINCT FROM v.value'''),
                'cached_reference_price_mismatch': await c.fetchval('''SELECT count(*) FROM products p WHERE p.default_price_kind='observed_reference'
                    AND NOT EXISTS(SELECT 1 FROM product_reference_prices r WHERE r.product_id=p.id AND r.reference_price_minor=p.default_price_minor)'''),
                'cached_estimate_price_mismatch': await c.fetchval('''SELECT count(*) FROM products p WHERE p.default_price_kind<>'observed_reference'
                    AND NOT EXISTS(SELECT 1 FROM product_price_estimates r WHERE r.product_id=p.id AND r.amount_minor=p.default_price_minor)'''),
                'experimental_v3_values': await c.fetchval("SELECT count(*) FROM benchmark_values WHERE estimator_version ILIKE '%v3%'")}
    finally:
        await c.close()
    q = QdrantClient(url='http://127.0.0.1:16333', timeout=90, trust_env=False, check_compatibility=False)
    try:
        manifest['source']['qdrant_aliases'] = [a.model_dump() for a in q.get_aliases().aliases]
        for collection, table in zip(COLLECTIONS, ('products', 'knowledge_chunks')):
            info = q.get_collection(collection)
            if info.config.params.vectors.size != 1024 or info.config.params.vectors.distance.value != 'Cosine':
                raise ValueError('Source vector identity differs')
            key = 'vectors/' + collection + '.jsonl.gz'; path = inside(package, key)
            path.parent.mkdir(parents=True, exist_ok=True); found = set(); offset = None
            with gzip.open(path, 'wt', encoding='utf-8', compresslevel=2) as stream:
                while True:
                    points, offset = q.scroll(collection, limit=256, offset=offset, with_payload=True, with_vectors=True)
                    for point in points:
                        found.add(str(point.id)); stream.write(json.dumps(point.model_dump(mode='json'), separators=(',', ':')) + '\n')
                    if offset is None: break
            if found != source_ids[table]:
                raise ValueError('Vector/source ID sets differ: ' + collection)
            entry = {'collection': collection, 'count': len(found), 'path': key, 'sha256': sha(path),
                     'bytes': path.stat().st_size, 'dimension': 1024, 'distance': 'Cosine',
                     'payload_schema': {k: v.data_type.value for k, v in info.payload_schema.items()},
                     'expected_table': table}
            manifest['vectors'].append(entry)
            print(json.dumps({'exported_vectors': collection, 'count': len(found), 'bytes': entry['bytes']}), flush=True)
    finally:
        q.close()
    # Preserve paths; copy only required runtime files. Never overwrite source.
    for key, uses in sorted(required.items()):
        source = inside(ROOT, key)
        if not source.is_file():
            manifest['artifact_missing'].append({'path': key, 'uses': sorted(uses)})
            continue
        dest = inside(package / 'artifacts', key); dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
        manifest['artifacts'].append({'path': key, 'sha256': sha(dest), 'bytes': dest.stat().st_size, 'uses': sorted(uses)})
    manifest['elapsed_seconds'] = round(time.perf_counter() - started, 3)
    manifest['sizes'] = {name: sum(x['bytes'] for x in manifest[name]) for name in ('tables', 'offline_caches', 'vectors', 'artifacts')}
    manifest['ready'] = not manifest['artifact_missing'] and not any(manifest['source']['reconciliation'].values())
    save(package / 'manifest.json', manifest)
    (package / 'manifest.sha256').write_text(sha(package / 'manifest.json') + '\n', 'ascii')
    print(json.dumps({k: manifest[k] for k in ('ready', 'elapsed_seconds', 'sizes', 'artifact_missing')}, ensure_ascii=False), flush=True)


def verify_package(package, runtime_artifact_root=None):
    manifest = json.loads((package / 'manifest.json').read_text('utf-8'))
    if ((package / 'manifest.sha256').read_text('ascii').strip() != sha(package / 'manifest.json')
            or manifest['format'] != 'oria-m8-public-release-v1'
            or {t['table'] for t in manifest['tables']} != set(TABLES)):
        raise ValueError('Release manifest identity/table scope differs')
    for entry in manifest['tables'] + manifest['offline_caches'] + manifest['vectors']:
        if sum(1 for _ in rows(package, entry)) != entry['count']:
            raise ValueError('Release count differs: ' + entry['path'])
    artifact_root = runtime_artifact_root or package / 'artifacts'
    for entry in manifest['artifacts']:
        if sha(inside(artifact_root, entry['path'])) != entry['sha256']:
            raise ValueError('Runtime artifact SHA differs: ' + entry['path'])
    archived = {x['path']: x for x in manifest['artifacts']}
    fields = {'media_assets': ('file_key', 'sha256'), 'evidence_records': ('content_ref', 'content_sha256'),
              'policy_versions': ('content_ref', 'content_sha256'),
              'dictionary_releases': ('manifest_uri', 'manifest_sha256')}
    for entry in manifest['tables']:
        if entry['table'] not in fields:
            continue
        key, digest = fields[entry['table']]
        for raw in rows(package, entry):
            row = json.loads(raw); saved = archived.get(row[key])
            if saved is None or saved['sha256'] != row[digest]:
                raise ValueError('Database/source file SHA differs: ' + row[key])
            if entry['table'] == 'media_assets' and row['byte_size'] != saved['bytes']:
                raise ValueError('Media byte size differs: ' + row[key])
    if not manifest['ready']:
        raise ValueError('Release preflight contains gaps')
    return manifest


def complete_artifact_closure(package):
    """Explicit pre-publication repair; retain the superseded seal for audit."""
    path = package / 'manifest.json'; manifest = json.loads(path.read_text('utf-8'))
    if (package / 'manifest.sha256').read_text('ascii').strip() != sha(path):
        raise ValueError('Cannot extend a modified manifest')
    existing = {x['path'] for x in manifest['artifacts']}; added = []
    for entry in manifest['tables']:
        if entry['table'] != 'policy_versions':
            continue
        for raw in rows(package, entry):
            row = json.loads(raw)
            if entry['table'] == 'policy_versions':
                key = row['content_ref']
                if key in existing:
                    continue
                if not key.startswith(('data/', 'policies/')):
                    raise ValueError('Unsupported public policy artifact root')
                source = inside(ROOT, key)
                if sha(source) != row['content_sha256']:
                    raise ValueError('Source policy file differs from approved record')
                dest = inside(package / 'artifacts', key); dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
                added.append({'path': key, 'sha256': sha(dest), 'bytes': dest.stat().st_size,
                              'uses': ['policy_versions.content_ref']})
                existing.add(key)
    if added:
        history = package / 'metadata'; history.mkdir(exist_ok=True)
        previous = history / ('manifest-' + sha(path) + '.json')
        shutil.copy2(path, previous)
        manifest['superseded_preflight_manifest_sha256'] = sha(previous)
        manifest['artifact_closure_revision'] = 2
        manifest['artifacts'].extend(added)
        manifest['sizes']['artifacts'] += sum(x['bytes'] for x in added)
        save(path, manifest)
        (package / 'manifest.sha256').write_text(sha(path) + '\n', 'ascii')
    return {'added': added, 'manifest_sha256': sha(path)}


async def import_tables(package, env_name, backup_manifest, report_dir, runtime_artifact_root=None,
                        repair_manifest=None, repair_sha256=None, timestamp_correction=None,
                        timestamp_correction_sha256=None):
    """Add exact public rows; stage pointers. Never silently overwrite target rows."""
    started = time.perf_counter(); manifest = verify_package(package, runtime_artifact_root)
    if __package__:
        from scripts.m8.data_performance_patch import load_patch, projected_count, projected_rows
    else:
        from data_performance_patch import load_patch, projected_count, projected_rows
    repair = load_patch(repair_manifest, repair_sha256, package, timestamp_correction,
                        timestamp_correction_sha256)
    backup_gate(backup_manifest)
    report_dir.mkdir(parents=True, exist_ok=True)
    probe = report_dir / '.m8-report-write-probe'
    probe.write_text('m8', 'ascii'); probe.unlink()
    c = await asyncpg.connect(target_dsn(env_name), timeout=8)
    report = {'package_sha256': sha(package / 'manifest.json'), 'tables': {}, 'activated': False,
              'media_asset_id_map': [], 'performance_repair_sha256': repair_sha256,
              'timestamp_correction_sha256': timestamp_correction_sha256}
    try:
        if await c.fetchval('SELECT current_database()') != 'oria_integration':
            raise ValueError('Target database mismatch')
        async with c.transaction():
            await c.execute('SELECT pg_advisory_xact_lock(88020261106)')
            await c.execute('SET CONSTRAINTS ALL DEFERRED')
            if await c.fetchval("SELECT count(*) FROM runs WHERE state IN ('queued','running')"):
                raise ValueError('Pause running integration tasks before public-data import')
            private_before = await private_fingerprints(c)
            # Semantic triggers need confirmed matches before estimate references;
            # immutable package order is an export detail, not import dependency order.
            entries = {entry['table']: entry for entry in manifest['tables']}
            for name in TABLES:
                entry = entries[name]
                table = entry['table']; cols = [x['column_name'] for x in entry['columns']]
                pk = entry['primary_key']; predicate = ' AND '.join('t."'+p+'"=r."'+p+'"' for p in pk)
                await c.execute('CREATE TEMP TABLE m8_stage (LIKE "'+table+'" INCLUDING DEFAULTS) ON COMMIT DROP')
                pending = []
                for raw in projected_rows(package, entry, repair):
                    pending.append(raw)
                    if len(pending) == 1000:
                        await c.execute('INSERT INTO m8_stage SELECT * FROM jsonb_populate_recordset(NULL::"'+table+'",$1::jsonb)', '['+','.join(pending)+']'); pending=[]
                if pending:
                    await c.execute('INSERT INTO m8_stage SELECT * FROM jsonb_populate_recordset(NULL::"'+table+'",$1::jsonb)', '['+','.join(pending)+']')
                if table == 'media_assets':
                    report['media_asset_id_map'] = await reconcile_media_stage(c, runtime_artifact_root)
                if table in MEDIA_FOREIGN_KEYS:
                    field = MEDIA_FOREIGN_KEYS[table]
                    for alias in report['media_asset_id_map']:
                        await c.execute('UPDATE m8_stage SET "'+field+'"=$2 WHERE "'+field+'"=$1',
                                        UUID(alias['source_asset_id']), UUID(alias['existing_asset_id']))
                if table in POINTERS:
                    field, active, staged_value = POINTERS[table]
                    await c.execute('UPDATE m8_stage SET "'+field+'"=$1 WHERE "'+field+'"=$2', staged_value, active)
                    unexpected = await c.fetchval('SELECT count(*) FROM "'+table+'" t JOIN m8_stage r ON '+predicate+
                        ' WHERE t."'+field+'"<>r."'+field+'" AND t."'+field+'"<>$1', active)
                    if unexpected:
                        raise ValueError('Existing release has an unexpected state: ' + table)
                # Both staged and already-activated exact source rows are idempotent.
                ignore = "-'"+POINTERS[table][0]+"'" if table in POINTERS else ''
                mismatch = await c.fetchval('SELECT count(*) FROM "'+table+'" t JOIN m8_stage r ON '+predicate+
                    ' WHERE (to_jsonb(t)'+ignore+') IS DISTINCT FROM (to_jsonb(r)'+ignore+')')
                if mismatch: raise ValueError('Existing source ID has different target data: ' + table)
                before = await c.fetchval('SELECT count(*) FROM "'+table+'" t JOIN m8_stage r ON '+predicate)
                field_list = ','.join('"'+x+'"' for x in cols)
                await c.execute('INSERT INTO "'+table+'" ('+field_list+') SELECT '+field_list+' FROM m8_stage r WHERE NOT EXISTS (SELECT 1 FROM "'+table+'" t WHERE '+predicate+')')
                after = await c.fetchval('SELECT count(*) FROM "'+table+'" t JOIN m8_stage r ON '+predicate)
                mismatch_after = await c.fetchval('SELECT count(*) FROM "'+table+'" t JOIN m8_stage r ON '+predicate+
                    ' WHERE (to_jsonb(t)'+ignore+') IS DISTINCT FROM (to_jsonb(r)'+ignore+')')
                expected_count = projected_count(entry, repair)
                if after != expected_count or mismatch_after:
                    raise ValueError('Full source ID/row readback differs: ' + table)
                edits = repair['tables'].get(table, {}) if repair else {}
                report['tables'][table] = {'source_input': entry['count'], 'input': expected_count,
                    'inserted': expected_count-before, 'existing': before,
                    'full_projected_ids_and_rows_verified': True,
                    'full_source_ids_and_rows_verified': not bool(edits),
                    'archived_source_ids': [x['id'] for x in edits.get('exclude', [])],
                    'replaced_source_ids': [x['before']['id'] for x in edits.get('replace', [])],
                    'appended_ids': [x['id'] for x in edits.get('append', [])]}
                await c.execute('DROP TABLE m8_stage')
            # The original language_annotation_id constraints are DEFERRABLE;
            # preserve the complete source row instead of updating old records.
            await c.execute('SET CONSTRAINTS ALL IMMEDIATE')
            private_after = await private_fingerprints(c)
            if private_after != private_before:
                raise ValueError('Existing non-public data changed during import; transaction rolled back')
            report.update(private_tables_unchanged=True, private_fingerprints_before=private_before,
                          private_fingerprints_after=private_after)
        report['elapsed_seconds'] = round(time.perf_counter() - started, 3)
        save(report_dir / 'import-report.json', report)
    finally:
        await c.close()
    return report


def copy_artifacts(package, target_root):
    manifest = verify_package(package); copied = existing = 0
    for item in manifest['artifacts']:
        target = inside(target_root, item['path'])
        if target.exists():
            if sha(target) != item['sha256']: raise ValueError('Existing runtime path differs: '+item['path'])
            existing += 1; continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(inside(package / 'artifacts', item['path']), target); copied += 1
    return {'copied': copied, 'existing': existing}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('export', 'verify', 'import', 'copy-artifacts', 'complete-closure'))
    parser.add_argument('--package', type=Path, default=DEFAULT)
    parser.add_argument('--target-dsn-env', default='ORIA_DATABASE_URL')
    parser.add_argument('--backup-manifest', type=Path)
    parser.add_argument('--report-dir', type=Path)
    parser.add_argument('--repair-manifest', type=Path)
    parser.add_argument('--repair-sha256', help='Explicitly reviewed seven-target repair SHA')
    parser.add_argument('--timestamp-correction', type=Path)
    parser.add_argument('--timestamp-correction-sha256')
    parser.add_argument('--runtime-artifact-root', type=Path,
        help='Verify the copied runtime files against the frozen manifest instead of rereading source copies')
    parser.add_argument('--target-root', type=Path)
    args = parser.parse_args()
    if args.action == 'export': asyncio.run(export(args.package))
    elif args.action == 'complete-closure': print(json.dumps(complete_artifact_closure(args.package)))
    elif args.action == 'verify':
        m=verify_package(args.package, args.runtime_artifact_root); print(json.dumps({'verified': True, 'sizes': m['sizes']}))
    elif args.action == 'copy-artifacts':
        if args.target_root is None: parser.error('--target-root required')
        print(json.dumps(copy_artifacts(args.package, args.target_root)))
    else:
        if args.backup_manifest is None or args.report_dir is None:
            parser.error('--backup-manifest and --report-dir required')
        result = asyncio.run(import_tables(args.package, args.target_dsn_env, args.backup_manifest,
            args.report_dir, args.runtime_artifact_root, args.repair_manifest, args.repair_sha256,
            args.timestamp_correction, args.timestamp_correction_sha256))
        print(json.dumps({'input_rows': sum(x['input'] for x in result['tables'].values()),
            'inserted': sum(x['inserted'] for x in result['tables'].values()),
            'existing': sum(x['existing'] for x in result['tables'].values()),
            'private_tables_unchanged': result['private_tables_unchanged'],
            'elapsed_seconds': result['elapsed_seconds'], 'activated': False}))


if __name__ == '__main__':
    main()

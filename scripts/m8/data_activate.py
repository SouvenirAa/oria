"""Two-phase integration-only public-data activation, invoked by the host gate.

prepare is read-only. commit requires a fresh nonce-bound worker-stop permit.
No models, queue replay, collection deletion, whole-database restore, or grants.
The receipt certifies this public release only, never all M8 acceptance gates.
"""
import argparse
import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import time
from uuid import NAMESPACE_URL, UUID, uuid5

import asyncpg
from qdrant_client import models

if __package__:
    from scripts.m8.data_release import (MEDIA_CONTENT_ALIAS, POINTERS, TABLES, backup_gate, inside,
        private_fingerprints, rows, save, sha, target_dsn, verify_package)
    from scripts.m8.data_vectors import target_client
    from scripts.m8.data_runtime_assets import verify as verify_runtime_supplement
    from scripts.m8.data_performance_patch import load_patch, projected_count, projected_rows, runtime_files as repair_runtime_files
    from scripts.m8.data_timestamp import runtime_files as timestamp_runtime_files
else:
    from data_release import (MEDIA_CONTENT_ALIAS, POINTERS, TABLES, backup_gate, inside,
        private_fingerprints, rows, save, sha, target_dsn, verify_package)
    from data_vectors import target_client
    from data_runtime_assets import verify as verify_runtime_supplement
    from data_performance_patch import load_patch, projected_count, projected_rows, runtime_files as repair_runtime_files
    from data_timestamp import runtime_files as timestamp_runtime_files

ALIASES = {'product': 'oria_products_public', 'knowledge': 'oria_knowledge_public'}
FIXTURE_IDS = tuple(str(uuid5(NAMESPACE_URL, 'oria:m7:integration-fixture-v1:product:' + key))
                    for key in ('CPU', 'GPU', 'Motherboard', 'RAM', 'Storage', 'PSU', 'PCCase', 'CPUCooler'))
LOCK = 88020261106
RECEIPT = 'data/releases/m8-20261106/activation.json'


def load(path):
    return json.loads(Path(path).read_text('utf-8'), parse_float=Decimal)


def valid_nonce(value):
    if not re.fullmatch('[a-f0-9]{32}', value):
        raise ValueError('Expected a per-operation 128-bit host nonce')
    return value


def permit_gate(permit, plan, plan_sha, now=None):
    now = now or datetime.now(timezone.utc)
    checked = datetime.fromisoformat(permit.get('checked_at', ''))
    age = (now - checked).total_seconds()
    if (permit.get('format') != 'oria-m8-worker-stop-permit-v1'
            or permit.get('nonce') != plan['nonce'] or permit.get('plan_sha256') != plan_sha
            or permit.get('project') != 'oria-integration'
            or permit.get('worker_name') != 'oria-integration-worker-1'
            or not re.fullmatch('[0-9a-f]{64}', permit.get('worker_id', ''))
            or permit.get('worker_status') not in ('exited', 'created')
            or permit.get('worker_running') is not False or not -5 <= age <= 30):
        raise ValueError('A fresh host-verified stopped-worker permit is required')


def checked_reports(package, manifest, reports_dir, repair=None, repair_sha256=None, timestamp_sha256=None):
    imported = load(reports_dir / 'import-report.json')
    vector = load(reports_dir / 'vector-restore-report.json')
    digest = sha(package / 'manifest.json')
    if (imported.get('package_sha256') != digest or imported.get('private_tables_unchanged') is not True
            or imported.get('performance_repair_sha256') != repair_sha256
            or imported.get('timestamp_correction_sha256') != timestamp_sha256
            or imported.get('activated') is not False or set(imported.get('tables', {})) != set(TABLES)):
        raise ValueError('Missing matching full public-table import verification')
    for entry in manifest['tables']:
        actual = imported['tables'][entry['table']]
        if (actual.get('input') != projected_count(entry, repair)
                or actual.get('source_input') != entry['count']
                or actual.get('full_projected_ids_and_rows_verified') is not True):
            raise ValueError('Public import projected ID/row verification is incomplete')
        edit = repair['tables'].get(entry['table'], {}) if repair else {}
        if (actual.get('archived_source_ids', []) != [x['id'] for x in edit.get('exclude', [])]
                or actual.get('replaced_source_ids', []) != [x['before']['id'] for x in edit.get('replace', [])]
                or actual.get('appended_ids', []) != [x['id'] for x in edit.get('append', [])]):
            raise ValueError('Public import correction scope differs from reviewed overlay')
    expected = {v['collection']: v['count'] for v in manifest['vectors']}
    observed = {v['collection']: v for v in vector.get('collections', [])}
    if (vector.get('package_sha256') != digest or set(observed) != set(expected)
            or vector.get('new_model_calls') != 0 or vector.get('alias_activated') is not False):
        raise ValueError('Missing matching frozen-vector verification')
    if any(observed[k].get('count') != count or observed[k].get('full_id_vector_payload_verified') is not True
           for k, count in expected.items()):
        raise ValueError('Frozen-vector full readback is incomplete')
    aliases = imported.get('media_asset_id_map', [])
    if len(aliases)>1 or any({k:x[k] for k in MEDIA_CONTENT_ALIAS}!=MEDIA_CONTENT_ALIAS
            or x.get('existing_asset_unchanged') is not True for x in aliases):
        raise ValueError('Unexpected media content identity remapping')
    result = {'import_report_sha256': sha(reports_dir / 'import-report.json'),
            'vector_report_sha256': sha(reports_dir / 'vector-restore-report.json'),
            'media_asset_id_map': aliases, 'performance_repair_sha256': repair_sha256}
    if timestamp_sha256:
        path=reports_dir/'timestamp-correction-report.json';correction=load(path)
        if (correction.get('timestamp_correction_sha256')!=timestamp_sha256
                or correction.get('private_tables_unchanged') is not True
                or correction.get('only_timestamp_fields_changed') is not True
                or correction.get('verified_rows')!=52 or correction.get('verified_fields')!=59):
            raise ValueError('Timestamp correction lacks exact successful CAS evidence')
        result['timestamp_correction_report_sha256']=sha(path)
    return result


def config_rows(package, manifest):
    return {e['table']: [json.loads(raw) for raw in rows(package, e)]
            for e in manifest['tables'] if e['table'] in POINTERS}


def desired_aliases(config):
    indexes = config['index_publications']
    if (len(indexes) != 2 or {x['index_kind'] for x in indexes} != set(ALIASES)
            or any(x['scope'] != 'public' or x['embedding_model'] != 'qwen3.7-text-embedding'
                   or x['embedding_dimension'] != 1024 for x in indexes)):
        raise ValueError('Exactly the approved product and knowledge vector spaces are required')
    return {ALIASES[x['index_kind']]: x['vector_collection'] for x in indexes}


def live_aliases(q):
    return {x.alias_name: x.collection_name for x in q.get_aliases().aliases}


def selected_aliases(aliases):
    return {k: aliases.get(k) for k in ALIASES.values()}


def switch_aliases(q, before, after):
    if selected_aliases(live_aliases(q)) != before:
        raise ValueError('Protected aliases changed after the verified snapshot')
    operations = []
    for alias in ALIASES.values():
        if before[alias] == after[alias]:
            continue
        if before[alias] is not None:
            operations.append(models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=alias)))
        if after[alias] is not None:
            operations.append(models.CreateAliasOperation(create_alias=models.CreateAlias(
                alias_name=alias, collection_name=after[alias])))
    if operations:
        q.update_collection_aliases(operations)
    if selected_aliases(live_aliases(q)) != after:
        raise ValueError('Alias readback differs')


def qdrant_backup_gate(path):
    gate = load(path)
    if (gate.get('format') != 'oria-m8-qdrant-logical-backup-v1' or gate.get('read_only') is not True
            or (path.parent / 'manifest.sha256').read_text('ascii').strip() != sha(path)):
        raise ValueError('Sealed Qdrant pre-import snapshot required')
    for entry in gate['collections']:
        if sha(inside(path.parent, entry['path'])) != entry['sha256']:
            raise ValueError('Qdrant backup file differs')
    return {x['alias_name']: x['collection_name'] for x in gate['aliases']}


async def capture_pointers(c, config):
    result = {}
    for table in POINTERS:
        ids = [UUID(x['id']) for x in config[table]]
        field = POINTERS[table][0]
        extra = ''
        args = [ids]
        if table in ('index_publications', 'catalog_publications'):
            extra = " OR (state='active' AND scope='public')" if table=='index_publications' else " OR state='active'"
        elif table == 'policy_versions':
            extra = " OR (state='active' AND policy_kind=ANY($2::text[]))"
            args.append([x['policy_kind'] for x in config[table]])
        columns = 'id::text,"'+field+'"'
        if table == 'dictionary_releases': columns += ',published_at::text'
        else: columns += ',activated_at::text'
        result[table] = [dict(r) for r in await c.fetch('SELECT '+columns+' FROM "'+table+
            '" WHERE id=ANY($1::uuid[])'+extra+' ORDER BY id', *args)]
    result['fixtures'] = [dict(r) for r in await c.fetch(
        'SELECT id::text,status FROM products WHERE id=ANY($1::uuid[]) ORDER BY id', [UUID(x) for x in FIXTURE_IDS])]
    return result


async def database_checks(c, package, manifest, config, media_aliases, repair=None):
    if await c.fetchval('SELECT current_database()') != 'oria_integration':
        raise ValueError('Wrong activation database')
    if await c.fetchval("SELECT count(*) FROM runs WHERE state IN ('queued','running')"):
        raise ValueError('Integration has queued or running executions')
    counts = {}; vector_ids = {}
    for entry in manifest['tables']:
        if len(entry['primary_key']) != 1:
            raise ValueError('Explicit single UUID source identity required')
        key = entry['primary_key'][0]
        expected = {json.loads(raw)[key] for raw in projected_rows(package, entry, repair)}
        if entry['table']=='media_assets':
            mapping = {x['source_asset_id']: x['existing_asset_id'] for x in media_aliases}
            expected = {mapping.get(x,x) for x in expected}
        actual = {r['value'] for r in await c.fetch('SELECT "'+key+'"::text AS value FROM "'+entry['table']+
            '" WHERE "'+key+'"=ANY($1::uuid[])', [UUID(x) for x in expected])}
        if len(expected) != projected_count(entry, repair) or actual != expected:
            raise ValueError('Imported source ID set differs: ' + entry['table'])
        counts[entry['table']] = len(actual)
        if entry['table'] in ('products','knowledge_chunks'):
            vector_ids[entry['table']] = expected
    for table, values in config.items():
        field, active, pending = POINTERS[table]
        for original in values:
            raw = await c.fetchval('SELECT to_jsonb(t)::text FROM "'+table+'" t WHERE id=$1', UUID(original['id']))
            actual = json.loads(raw) if raw else {}
            if actual.get(field) not in (active, pending) or {k:v for k,v in actual.items() if k!=field} != {
                    k:v for k,v in original.items() if k!=field}:
                raise ValueError('Public release metadata differs: ' + table)
    if repair:
        for table, edit in repair['tables'].items():
            for row in [x['after'] for x in edit.get('replace', [])] + edit.get('append', []):
                same = await c.fetchval('SELECT to_jsonb(t)=to_jsonb(jsonb_populate_record(NULL::"'+table+
                    '",$2::jsonb)) FROM "'+table+'" t WHERE id=$1', UUID(row['id']), json.dumps(row))
                if same is not True:
                    raise ValueError('Approved repair row drifted after import: '+table)
        if await c.fetchval('SELECT count(*) FROM benchmark_value_references WHERE id=ANY($1::uuid[])',
                [UUID(x['id']) for x in repair['tables']['benchmark_value_references']['exclude']]):
            raise ValueError('Invalid historical anchor was incorrectly published')
    product_ids = [UUID(x) for x in vector_ids['products']]
    mismatches = await c.fetchval('''SELECT count(*) FROM products p WHERE p.id=ANY($1::uuid[]) AND (
        NOT EXISTS(SELECT 1 FROM product_images i WHERE i.product_id=p.id AND i.role='main' AND i.asset_id=p.main_image_asset_id)
        OR (p.default_benchmark_value_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM benchmark_values v
            WHERE v.id=p.default_benchmark_value_id AND v.value=p.default_benchmark_score))
        OR (p.default_price_kind='observed_reference' AND NOT EXISTS(SELECT 1 FROM product_reference_prices r
            WHERE r.product_id=p.id AND r.reference_price_minor=p.default_price_minor))
        OR (p.default_price_kind<>'observed_reference' AND NOT EXISTS(SELECT 1 FROM product_price_estimates e
            WHERE e.product_id=p.id AND e.amount_minor=p.default_price_minor)))''', product_ids)
    if mismatches:
        raise ValueError('Live source-product price/image/benchmark caches differ from detail rows')
    fixtures = await c.fetch('SELECT id,name FROM products WHERE id=ANY($1::uuid[])', [UUID(x) for x in FIXTURE_IDS])
    if len(fixtures) != 8 or any(not r['name'].startswith('集成样本') for r in fixtures):
        raise ValueError('The exact eight M7 sample identities must be confirmed')
    return counts, vector_ids


async def prepare(args):
    valid_nonce(args.nonce); manifest = verify_package(args.package, args.runtime_root)
    repair = load_patch(args.repair_manifest, args.repair_sha256, args.package,
                        args.timestamp_correction,args.timestamp_correction_sha256)
    supplement = verify_runtime_supplement(args.runtime_supplement, sha(args.package/'manifest.json'), args.runtime_root)
    backup_gate(args.pg_backup); qbefore = qdrant_backup_gate(args.qdrant_backup)
    reports = checked_reports(args.package, manifest, args.reports_dir, repair, args.repair_sha256,
                               args.timestamp_correction_sha256)
    config = config_rows(args.package, manifest)
    desired = desired_aliases(config); q = target_client(args.qdrant_url_env)
    c = await asyncpg.connect(target_dsn(args.target_dsn_env), timeout=8,
        server_settings={'default_transaction_read_only': 'on'})
    try:
        async with c.transaction(readonly=True, isolation='repeatable_read'):
            counts, source_ids = await database_checks(c, args.package, manifest, config, reports['media_asset_id_map'], repair)
            pointers = await capture_pointers(c, config)
        before = selected_aliases(live_aliases(q))
        if before not in (selected_aliases(qbefore), desired):
            raise ValueError('Protected Qdrant aliases differ from pre-import backup')
        for entry in manifest['vectors']:
            info = q.get_collection(entry['collection'])
            if (info.config.params.vectors.size != 1024 or info.config.params.vectors.distance.value != 'Cosine'
                    or q.count(entry['collection'], exact=True).count != entry['count']):
                raise ValueError('Live vector generation is incomplete')
            publication = next(x for x in config['index_publications'] if x['vector_collection']==entry['collection'])
            found = set(); offset = None
            while True:
                points, offset = q.scroll(entry['collection'], limit=512, offset=offset,
                    with_payload=['publication_id','index_kind','scope'], with_vectors=False)
                for point in points:
                    if (point.payload.get('publication_id')!=publication['id'] or point.payload.get('scope')!='public'
                            or point.payload.get('index_kind')!=publication['index_kind']):
                        raise ValueError('Live vector publication payload differs')
                    found.add(str(point.id))
                if offset is None: break
            if found != source_ids[entry['expected_table']]:
                raise ValueError('Live vector/source ID set differs')
        for item in manifest['artifacts']:
            if sha(inside(args.runtime_root, item['path'])) != item['sha256']:
                raise ValueError('Runtime publication file differs: ' + item['path'])
        runtime_files = [{k:item[k] for k in ('path','sha256')} for item in supplement['files']]
        if repair:
            repair_files=repair_runtime_files(args.repair_manifest,args.repair_sha256,args.package,args.runtime_root)
            runtime_files += [{k:item[k] for k in ('path','sha256')} for item in repair_files['files']]
            if args.timestamp_correction is not None:
                runtime_files += [{k:item[k] for k in ('path','sha256')}
                    for item in timestamp_runtime_files(args.timestamp_correction,args.runtime_root)]
            runtime_files=list({x['path']:x for x in runtime_files}.values())
        for alias in reports['media_asset_id_map']:
            key=alias['canonical_asset_record']['file_key']
            if sha(inside(args.runtime_root,key)) != alias['sha256']:
                raise ValueError('Canonical existing media bytes changed after import')
            runtime_files.append({'path':key,'sha256':alias['sha256']})
        plan = {'format': 'oria-m8-activation-plan-v1', 'nonce': args.nonce,
                'database': 'oria_integration', 'package_sha256': sha(args.package/'manifest.json'),
                'prepared_at': datetime.now(timezone.utc).isoformat(), 'config': config,
                'source_ids_verified': counts, 'before_pointers': pointers,
                'before_aliases': before, 'desired_aliases': desired, 'reports': reports,
                'pg_backup_report_sha256': sha(args.pg_backup), 'qdrant_backup_manifest_sha256': sha(args.qdrant_backup),
                'runtime_files_verified': len(manifest['artifacts']), 'new_model_calls': 0,
                'runtime_supplement_manifest_sha256': sha(args.runtime_supplement/'manifest.json'),
                'performance_repair_sha256': args.repair_sha256,
                'timestamp_correction_sha256': args.timestamp_correction_sha256,
                'runtime_files': runtime_files,
                'mutations_performed': False, 'passed': True}
        save(args.state_dir/'activation-plan.json', plan)
        return {'prepared': True, 'nonce': args.nonce, 'plan_sha256': sha(args.state_dir/'activation-plan.json'),
                'changes': {'indexes': len(config['index_publications']), 'policies': len(config['policy_versions']),
                            'catalogs': len(config['catalog_publications']), 'dictionaries': len(config['dictionary_releases']),
                            'sample_products_to_inactivate': len(FIXTURE_IDS)}, 'activated': False}
    finally:
        await c.close(); q.close()


async def change_pointers(c, config):
    for table in ('index_publications', 'catalog_publications', 'policy_versions'):
        ids = [UUID(x['id']) for x in config[table]]
        if table == 'policy_versions':
            await c.execute("UPDATE policy_versions SET state='retired' WHERE state='active' AND policy_kind=ANY($1::text[]) AND NOT(id=ANY($2::uuid[]))",
                            [x['policy_kind'] for x in config[table]], ids)
        else:
            scope = " AND scope='public'" if table=='index_publications' else ''
            await c.execute('UPDATE "'+table+'" SET state=\'retired\' WHERE state=\'active\''+scope+' AND NOT(id=ANY($1::uuid[]))', ids)
        await c.execute('UPDATE "'+table+'" SET state=\'active\',activated_at=coalesce(activated_at,now()) WHERE id=ANY($1::uuid[])', ids)
    await c.execute("UPDATE dictionary_releases SET status='published',published_at=coalesce(published_at,now()) WHERE id=ANY($1::uuid[])",
                    [UUID(x['id']) for x in config['dictionary_releases']])
    await c.execute("UPDATE products SET status='inactive' WHERE id=ANY($1::uuid[])", [UUID(x) for x in FIXTURE_IDS])


async def restore_pointers(c, before):
    for table in POINTERS:
        entries = before[table]; field = POINTERS[table][0]
        if table != 'dictionary_releases':
            await c.execute('UPDATE "'+table+'" SET state=\'retired\' WHERE id=ANY($1::uuid[])', [UUID(x['id']) for x in entries])
        stamp = 'published_at' if table == 'dictionary_releases' else 'activated_at'
        for row in entries:
            value = datetime.fromisoformat(row[stamp]) if row[stamp] else None
            await c.execute('UPDATE "'+table+'" SET "'+field+'"=$2,"'+stamp+'"=$3 WHERE id=$1',
                            UUID(row['id']), row[field], value)
    for row in before['fixtures']:
        await c.execute('UPDATE products SET status=$2 WHERE id=$1', UUID(row['id']), row['status'])


async def commit(args):
    valid_nonce(args.nonce); plan_path = args.state_dir/'activation-plan.json'; plan = load(plan_path)
    permit = load(args.state_dir/'worker-stop-permit.json')
    permit_gate(permit, plan, sha(plan_path)); backup_gate(args.pg_backup); qdrant_backup_gate(args.qdrant_backup)
    if (plan.get('passed') is not True or plan.get('nonce') != args.nonce
            or plan['package_sha256'] != sha(args.package/'manifest.json')
            or plan['pg_backup_report_sha256'] != sha(args.pg_backup)
            or plan['qdrant_backup_manifest_sha256'] != sha(args.qdrant_backup)
            or plan['runtime_supplement_manifest_sha256'] != sha(args.runtime_supplement/'manifest.json')
            or plan.get('performance_repair_sha256') != getattr(args, 'repair_sha256', None)
            or plan.get('timestamp_correction_sha256') != getattr(args,'timestamp_correction_sha256',None)
            or (getattr(args, 'repair_manifest', None) is not None
                and sha(args.repair_manifest) != args.repair_sha256)
            or plan['reports']['import_report_sha256'] != sha(args.reports_dir/'import-report.json')
            or plan['reports']['vector_report_sha256'] != sha(args.reports_dir/'vector-restore-report.json')):
        raise ValueError('Activation input changed after the host preflight')
    if getattr(args,'timestamp_correction',None) is not None:
        if (sha(args.timestamp_correction)!=args.timestamp_correction_sha256
                or plan['reports']['timestamp_correction_report_sha256']!=sha(args.reports_dir/'timestamp-correction-report.json')):
            raise ValueError('Timestamp correction changed after preflight')
    for item in plan['runtime_files']:
        if sha(inside(args.runtime_root,item['path'])) != item['sha256']:
            raise ValueError('Critical runtime dependency changed after preflight')
    receipt_path = inside(args.runtime_root, RECEIPT)
    previous_receipt = receipt_path.read_bytes() if receipt_path.exists() else None
    if previous_receipt is not None and load(receipt_path).get('package_sha256') != plan['package_sha256']:
        raise ValueError('Preserve a different existing activation receipt')
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = receipt_path.with_name('.activation-'+args.nonce+'.tmp')
    receipt = {'format': 'oria-m8-activation-v1', 'database': 'oria_integration',
               'public_data_verified': True, 'package_sha256': plan['package_sha256'],
               'indexes': [{k:x[k] for k in ('id','index_kind','vector_collection')} for x in plan['config']['index_publications']],
               'activated_at': datetime.now(timezone.utc).isoformat(), 'activation_plan_sha256': sha(plan_path),
               'worker_permit_sha256': sha(args.state_dir/'worker-stop-permit.json'),
               'runtime_files': plan['runtime_files'],
               'performance_repair_sha256': plan.get('performance_repair_sha256'),
               'timestamp_correction_sha256': plan.get('timestamp_correction_sha256'),
               'm8_all_gates_passed': False, 'new_model_calls': 0}
    q = target_client(args.qdrant_url_env); c = await asyncpg.connect(target_dsn(args.target_dsn_env), timeout=8)
    tx = c.transaction(); await tx.start(); committed = False; after = None
    try:
        await c.execute('SELECT pg_advisory_xact_lock($1)', LOCK)
        if await c.fetchval("SELECT count(*) FROM runs WHERE state IN ('queued','running')"):
            raise ValueError('A new integration execution appeared after preflight')
        if await capture_pointers(c, plan['config']) != plan['before_pointers']:
            raise ValueError('Publication or exact sample state changed after preflight')
        private = await private_fingerprints(c)
        permit_gate(permit, plan, sha(plan_path))
        await change_pointers(c, plan['config']); after = await capture_pointers(c, plan['config'])
        switch_aliases(q, plan['before_aliases'], plan['desired_aliases'])
        if await private_fingerprints(c) != private:
            raise ValueError('Non-public integration state changed during activation')
        permit_gate(permit, plan, sha(plan_path))
        with temporary.open('w', encoding='utf-8') as stream:
            json.dump(receipt, stream, ensure_ascii=False, indent=2); stream.flush(); os.fsync(stream.fileno())
        await tx.commit(); committed = True
        os.replace(temporary, receipt_path)
        save(args.state_dir/'activation-result.json', receipt)
        return receipt
    except BaseException as error:
        if not committed:
            try: await tx.rollback()
            except Exception: pass
        compensation = {'aliases_restored': False, 'pg_restored': not committed}
        try:
            current = selected_aliases(live_aliases(q))
            if current == plan['desired_aliases']:
                switch_aliases(q, current, plan['before_aliases'])
            elif current != plan['before_aliases']:
                raise ValueError('Concurrent alias change requires manual review')
            compensation['aliases_restored'] = True
        except Exception as restore_error:
            compensation['alias_error'] = type(restore_error).__name__
        # Also handle ambiguous commit outcomes by observing the exact small
        # pointer/sample set; never roll back an entire database or user table.
        try:
            if c.is_closed():
                c = await asyncpg.connect(target_dsn(args.target_dsn_env), timeout=8)
            async with c.transaction():
                await c.execute('SELECT pg_advisory_xact_lock($1)', LOCK)
                current = await capture_pointers(c, plan['config'])
                if current == after:
                    await restore_pointers(c, plan['before_pointers'])
                elif current != plan['before_pointers']:
                    raise ValueError('Concurrent PG publication change requires manual review')
                compensation['pg_restored'] = True
        except Exception as restore_error:
            compensation['pg_restored'] = False; compensation['pg_error'] = type(restore_error).__name__
        if temporary.exists(): temporary.unlink()
        if receipt_path.exists() and load(receipt_path).get('activation_plan_sha256') == sha(plan_path):
            if previous_receipt is None:
                receipt_path.unlink()
            else:
                temporary.write_bytes(previous_receipt); os.replace(temporary, receipt_path)
        save(args.state_dir/'activation-failure.json', {'failed': True, 'error_type': type(error).__name__,
            'package_sha256': plan['package_sha256'], 'compensation': compensation, 'receipt_written': receipt_path.exists()})
        raise RuntimeError('Activation failed; inspect activation-failure.json and retained backups') from error
    finally:
        await c.close(); q.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=('prepare','commit'))
    p.add_argument('--package', type=Path, required=True)
    p.add_argument('--pg-backup', type=Path, required=True)
    p.add_argument('--qdrant-backup', type=Path, required=True)
    p.add_argument('--state-dir', type=Path, required=True)
    p.add_argument('--reports-dir', type=Path, required=True)
    p.add_argument('--runtime-supplement', type=Path, required=True)
    p.add_argument('--repair-manifest', type=Path)
    p.add_argument('--repair-sha256')
    p.add_argument('--timestamp-correction',type=Path)
    p.add_argument('--timestamp-correction-sha256')
    p.add_argument('--runtime-root', type=Path, default=Path('/srv/oria'))
    p.add_argument('--nonce', required=True)
    p.add_argument('--target-dsn-env', default='ORIA_DATABASE_URL')
    p.add_argument('--qdrant-url-env', default='ORIA_QDRANT_URL')
    args = p.parse_args()
    print(json.dumps(asyncio.run(prepare(args) if args.action=='prepare' else commit(args)), ensure_ascii=False))


if __name__ == '__main__':
    main()

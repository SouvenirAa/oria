"""Narrow seven-storage-target repair overlay; immutable source stays untouched.

This is not a general migration patch facility. The only exclusions are seven
already-rejected estimate anchors. Their complete original records stay in the
sealed package and overlay. New calculations append new identities.
"""
import json
from pathlib import Path
import shutil
import time

if __package__:
    from scripts.m8.data_release import inside, rows, save, sha
else:
    from data_release import inside, rows, save, sha


PRODUCT_IDS = {
    '012b9d9c-274d-5795-b171-0d1970bf5607', '261a5251-1416-5bfb-a8cc-2190a137aa0a',
    '305afe0c-eb2f-58b5-9da4-04995ebd699d', '72897b08-761b-5e96-a943-3e0b02e58d06',
    'bdd69f53-157d-5537-a2c6-b02caed462f7', 'fc5db1d0-4a63-587e-bdd5-39039b8c7f61',
    'fd7dcc3d-1db0-52a4-bfef-f9c4d8e4d179',
}
REFERENCE_IDS = {
    '56ce04c7-09a3-59db-88c7-de53951270c0', '709da27a-536c-5f50-a7a0-152edb91b8fd',
    '99b489b6-76d5-5a6f-9671-8c2557f788fe', 'c5978562-f670-558a-867b-578c8aad0302',
    'cf258f7d-acaa-5084-84f2-b92b0244830e', 'efdca345-0c31-5778-8ec0-55374e69d6c9',
    'f22d82e2-3009-5fb2-b871-d5580bb298e4',
}
SELECTION_IDS = {
    'cd1a7390-9551-5a08-9728-43ebc37ea624', 'cf6509a7-7b3c-5624-a60d-b304faf99438',
    'c07ac48a-5cc8-5ed4-8db3-3ce7af8e9f2d', 'f4f46ca9-4312-5b6c-85fe-e24fec81f9aa',
    'd6caa5b5-ded7-58f2-8f13-a593370a0eae', 'eda4003c-c48f-5d32-b4e6-208bdbf7ea9b',
    'ad92c585-c952-529e-951c-a6f0399a03a4',
}
TABLES = {'products', 'benchmark_runs', 'benchmark_values', 'benchmark_target_matches',
          'benchmark_selections', 'benchmark_value_references'}
PRODUCT_FIELDS = {'default_benchmark_value_id', 'default_benchmark_score',
                  'default_benchmark_kind', 'default_benchmark_confidence', 'default_benchmark_eligible'}
REPAIR_MANIFEST_SHA256 = 'b0fb3e45efcded9c933b54108e4f6d33d4ab3531ed02898a6c38dacd1f030139'
REPAIR_DIRECTORY = 'data/reports/m8-20261106/performance-donor-repair/'


def changed(before, after):
    return {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}


def load_patch(path, approved_sha256, package, timestamp_path=None, timestamp_sha256=None):
    if path is None:
        if approved_sha256 or timestamp_path is not None or timestamp_sha256:
            raise ValueError('Repair SHA requires an explicit overlay path')
        return None
    path = Path(path)
    if not approved_sha256 or sha(path) != approved_sha256:
        raise ValueError('Repair overlay must match the explicitly reviewed SHA')
    patch = json.loads(path.read_text('utf-8'))
    if (patch.get('format') != 'oria-m8-performance-repair-v1'
            or patch.get('package_sha256') != sha(package / 'manifest.json')
            or set(patch.get('tables', {})) != TABLES):
        raise ValueError('Repair is not the approved seven-target public-data overlay')
    tables = patch['tables']
    for name, edit in tables.items():
        if set(edit) - {'exclude', 'replace', 'append'}:
            raise ValueError('Unexpected repair operation')
        if name != 'benchmark_value_references' and edit.get('exclude'):
            raise ValueError('Only the seven invalid anchor records may be archived')
        if name not in ('products', 'benchmark_selections') and edit.get('replace'):
            raise ValueError('Historical measurements and calculations cannot be rewritten')
        if name == 'products' and edit.get('append'):
            raise ValueError('Repair cannot create or merge product identities')
    if {x['id'] for x in tables['benchmark_value_references'].get('exclude', [])} != REFERENCE_IDS:
        raise ValueError('Exact seven invalid source anchors must remain offline')
    product_edits = tables['products'].get('replace', [])
    if len(product_edits) != 7 or {x['before']['id'] for x in product_edits} != PRODUCT_IDS:
        raise ValueError('Unexpected product correction scope')
    target_ids = {x['before']['benchmark_target_id'] for x in product_edits}
    for edit in product_edits:
        before, after = edit['before'], edit['after']
        if (before.keys() != after.keys() or not changed(before, after) <= PRODUCT_FIELDS
                or before['id'] != after['id'] or after['default_benchmark_kind'] != 'estimated'):
            raise ValueError('Repair changes stable product identity or non-benchmark fields')
    selection_edits = tables['benchmark_selections'].get('replace', [])
    if len(selection_edits) != 7 or {x['before']['id'] for x in selection_edits} != SELECTION_IDS:
        raise ValueError('Unexpected historical selection correction scope')
    for edit in selection_edits:
        before, after = edit['before'], edit['after']
        if (before.keys() != after.keys() or before['id'] != after['id']
                or not changed(before, after) <= {'is_current', 'recommendation_enabled'}
                or after['is_current'] is not False or after['recommendation_enabled'] is not False):
            raise ValueError('Old seven scores must not remain current or recommendation-enabled')
    for name in ('benchmark_runs', 'benchmark_values', 'benchmark_target_matches', 'benchmark_selections'):
        records = tables[name].get('append', [])
        if len(records) != 7 or len({x['id'] for x in records}) != 7:
            raise ValueError('Repair appends exactly seven new calculation identities per table')
    values = {x['id']: x for x in tables['benchmark_values']['append']}
    if {x['local_target_id'] for x in values.values()} != target_ids:
        raise ValueError('New values must refer to the seven unchanged hardware targets')
    for edit in product_edits:
        after = edit['after']; value = values.get(after['default_benchmark_value_id'])
        if (value is None or value['local_target_id'] != after['benchmark_target_id']
                or value['value'] != after['default_benchmark_score']):
            raise ValueError('Repaired product cache and appended value disagree')
    references = tables['benchmark_value_references'].get('append', [])
    if (not 7 <= len(references) <= 35 or len({x['id'] for x in references}) != len(references)
            or {x['derived_value_id'] for x in references} != set(values)):
        raise ValueError('Each repaired value requires its explicit real-source anchor closure')
    if timestamp_path is not None:
        if __package__:
            from scripts.m8.data_timestamp import project
        else:
            from data_timestamp import project
        patch,_=project(patch,timestamp_path,timestamp_sha256)
    elif timestamp_sha256:
        raise ValueError('Timestamp correction SHA requires its explicit frozen artifact')
    return patch


def projected_rows(package, entry, patch):
    """CAS source records before replacing only the explicitly approved projection."""
    edit = patch['tables'].get(entry['table'], {}) if patch else {}
    excluded = {x['id']: x for x in edit.get('exclude', [])}
    replaced = {x['before']['id']: x for x in edit.get('replace', [])}
    appended = edit.get('append', []); source_ids = set(); found = set()
    if len(excluded) != len(edit.get('exclude', [])) or len(replaced) != len(edit.get('replace', [])):
        raise ValueError('Duplicate source correction identity')
    for raw in rows(package, entry):
        if not edit:
            yield raw
            continue
        source = json.loads(raw); key = source['id']; source_ids.add(key)
        if key in excluded:
            if source != excluded[key]: raise ValueError('Archived original row differs from sealed source')
            found.add(key); continue
        if key in replaced:
            change = replaced[key]
            if source != change['before']: raise ValueError('Repair compare-and-swap source row differs')
            found.add(key); yield json.dumps(change['after'], ensure_ascii=False)
        else:
            yield raw
    if found != excluded.keys() | replaced.keys():
        raise ValueError('Repair original identity not found in frozen source')
    for row in appended:
        if row['id'] in source_ids: raise ValueError('New calculation reuses a historical source identity')
        yield json.dumps(row, ensure_ascii=False)


def projected_count(entry, patch):
    edit = patch['tables'].get(entry['table'], {}) if patch else {}
    return entry['count'] - len(edit.get('exclude', [])) + len(edit.get('append', []))


def runtime_files(path, approved_sha256, package, runtime_root=None, source_root=None):
    """Verify/copy the four reviewed files and twelve declared original sources."""
    path=Path(path);load_patch(path,approved_sha256,package)
    manifest_path=path.parent/'manifest.json'
    if sha(manifest_path)!=REPAIR_MANIFEST_SHA256:
        raise ValueError('Repair evidence manifest differs from the exact root approval')
    manifest=json.loads(manifest_path.read_text('utf-8'))
    if manifest['package_sha256']!=sha(package/'manifest.json'):
        raise ValueError('Repair evidence belongs to another source package')
    for item in manifest['files']:
        if sha(inside(path.parent,item['path']))!=item['sha256']:
            raise ValueError('Reviewed repair artifact differs')
    audit=json.loads((path.parent/'repair-audit.json').read_text('utf-8'))
    required=list(audit['runtime_source_files'])
    if len(required)!=12 or len(manifest['files'])!=4:
        raise ValueError('Repair runtime evidence scope differs')
    required += [item|{'path':REPAIR_DIRECTORY+item['path']} for item in manifest['files']]
    required.append({'path':REPAIR_DIRECTORY+'manifest.json','sha256':REPAIR_MANIFEST_SHA256,
                     'bytes':manifest_path.stat().st_size})
    if len({x['path'] for x in required})!=len(required):
        raise ValueError('Repeated repair artifact identity')
    copied=existing=0
    for item in required:
        if source_root is not None:
            source=inside(source_root,item['path'])
            if sha(source)!=item['sha256'] or source.stat().st_size!=item['bytes']:
                raise ValueError('Original repair evidence file differs')
            if runtime_root is not None:
                target=inside(runtime_root,item['path'])
                if target.exists():
                    if sha(target)!=item['sha256']:
                        raise ValueError('Preserve differing existing repair runtime file')
                    existing+=1
                else:
                    target.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copy2(source,target);copied+=1
        if runtime_root is not None:
            actual=inside(runtime_root,item['path'])
            if sha(actual)!=item['sha256'] or actual.stat().st_size!=item['bytes']:
                raise ValueError('Copied repair evidence file differs')
    return {'files':required,'copied':copied,'existing':existing,
            'repair_manifest_sha256':REPAIR_MANIFEST_SHA256}


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repair-manifest',type=Path,required=True)
    p.add_argument('--repair-sha256',required=True)
    p.add_argument('--package',type=Path,required=True)
    p.add_argument('--source-root',type=Path)
    p.add_argument('--runtime-root',type=Path)
    p.add_argument('--report-dir',type=Path)
    args=p.parse_args()
    started=time.perf_counter()
    result=runtime_files(args.repair_manifest,args.repair_sha256,args.package,
                         args.runtime_root,args.source_root)
    result['elapsed_seconds']=round(time.perf_counter()-started,3)
    if args.report_dir:save(args.report_dir/'repair-runtime-copy.json',result)
    print(json.dumps({k:v for k,v in result.items() if k!='files'}|{'files':len(result['files'])}))

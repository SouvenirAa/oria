"""Exact, root-reviewed staging timestamp CAS; never changes benchmark scores."""
import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import time
from uuid import UUID

import asyncpg

if __package__:
    from scripts.m8.data_release import inside, private_fingerprints, save, sha, target_dsn
else:
    from data_release import inside, private_fingerprints, save, sha, target_dsn

MANIFEST_SHA256='43b1769aff8bd186f00667948bf051577d37110b302394be5518d6992a6b5430'
CORRECTION_SHA256='c1dc444ff3810d5aba1245a0588d417eace35b24597da0d7145d9cbd6a4d1b1e'
DIRECTORY='data/reports/m8-20261106/performance-timestamp-correction/'


def project(patch, path, reviewed_sha256):
    path=Path(path)
    if (reviewed_sha256!=CORRECTION_SHA256 or sha(path)!=reviewed_sha256
            or sha(path.parent/'manifest.json')!=MANIFEST_SHA256):
        raise ValueError('Timestamp correction differs from the exact root-reviewed pair')
    correction=json.loads(path.read_text('utf-8'))
    manifest=json.loads((path.parent/'manifest.json').read_text('utf-8'))
    if (correction['format']!='oria-m8-timestamp-correction-v1'
            or correction['original_overlay_sha256']!='3a88fd4679543aa5ab49c45642b0a33d8a19b6560e7d07ca1ae00c7312f242ba'
            or correction['original_manifest_sha256']!='b0fb3e45efcded9c933b54108e4f6d33d4ab3531ed02898a6c38dacd1f030139'
            or manifest['files']!=[{'path':path.name,'sha256':reviewed_sha256,'bytes':path.stat().st_size}]):
        raise ValueError('Timestamp correction is not bound to the original approved repair')
    expected_tables={'benchmark_runs':7,'benchmark_values':7,'benchmark_value_references':24,
                     'benchmark_target_matches':7,'benchmark_selections':7}
    if set(correction['tables'])!=set(expected_tables):
        raise ValueError('Timestamp correction table scope grew')
    effective=deepcopy(patch);operations=[]
    for table,count in expected_tables.items():
        records=correction['tables'][table]
        if set(records)!={'replace'} or len(records['replace'])!=count:
            raise ValueError('Unexpected timestamp correction operation')
        originals={r['id']:r for r in patch['tables'][table]['append']}
        if {r['before']['id'] for r in records['replace']}!=set(originals):
            raise ValueError('Timestamp correction cannot touch historical source or M7 identities')
        after_rows={}
        for edit in records['replace']:
            before,after=edit['before'],edit['after'];key=before['id']
            if before!=originals[key] or before.keys()!=after.keys():
                raise ValueError('Timestamp correction before-image differs')
            changed={k for k in before if before[k]!=after[k]}
            allowed={'created_at','selected_at'} if table=='benchmark_selections' else {'created_at'}
            if changed!=allowed:
                raise ValueError('Timestamp correction changes business data or an unexpected field')
            for column in changed:
                if (before[column]!='2026-11-06T23:30:00+00:00'
                        or after[column]!=correction['generated_at']
                        or datetime.fromisoformat(after[column])>datetime.now(timezone.utc)):
                    raise ValueError('Timestamp correction is not the approved real UTC value')
                operations.append({'table':table,'id':key,'column':column,'old':before[column],'new':after[column]})
            after_rows[key]=after
        effective['tables'][table]['append']=[after_rows[r['id']] for r in patch['tables'][table]['append']]
    canonical=lambda x:json.dumps(x,sort_keys=True,separators=(',',':'))
    if (len(operations)!=59 or correction['rows']!=52 or correction['fields']!=59
            or sorted(map(canonical,operations))!=sorted(map(canonical,correction['operations']))):
        raise ValueError('Timestamp correction field operations differ from the complete row projection')
    return effective,correction


def runtime_files(path, runtime_root, copy=False):
    path=Path(path);manifest_path=path.parent/'manifest.json'
    if sha(path)!=CORRECTION_SHA256 or sha(manifest_path)!=MANIFEST_SHA256:
        raise ValueError('Timestamp runtime artifact changed')
    entries=[{'path':DIRECTORY+item.name,'sha256':sha(item),'bytes':item.stat().st_size}
             for item in (manifest_path,path)]
    for source,entry in zip((manifest_path,path),entries):
        target=inside(runtime_root,entry['path'])
        if not target.exists() and copy:
            target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target)
        if sha(target)!=entry['sha256']:
            raise ValueError('Preserve differing timestamp runtime evidence')
    return entries


async def correct(args):
    if __package__:
        from scripts.m8.data_performance_patch import load_patch
    else:
        from data_performance_patch import load_patch
    started=time.perf_counter();base=load_patch(args.repair_manifest,args.repair_sha256,args.package)
    _,correction=project(base,args.timestamp_correction,args.timestamp_correction_sha256)
    args.report_dir.mkdir(parents=True,exist_ok=True)
    probe=args.report_dir/'.timestamp-report-probe';probe.write_text('m8','ascii');probe.unlink()
    files=runtime_files(args.timestamp_correction,args.runtime_root,copy=True)
    c=await asyncpg.connect(target_dsn(args.target_dsn_env),timeout=8)
    updated=already=0
    try:
        async with c.transaction():
            await c.execute('SELECT pg_advisory_xact_lock(88020261106)')
            if await c.fetchval("SELECT count(*) FROM runs WHERE state IN ('queued','running')"):
                raise ValueError('Integration executions must remain paused')
            private_before=await private_fingerprints(c)
            for table,edits in correction['tables'].items():
                for edit in edits['replace']:
                    before,after=edit['before'],edit['after'];key=UUID(before['id'])
                    same='SELECT to_jsonb(t)=to_jsonb(jsonb_populate_record(NULL::"'+table+'",$2::jsonb)) FROM "'+table+'" t WHERE id=$1 FOR UPDATE'
                    if await c.fetchval(same,key,json.dumps(after)) is True:
                        already+=1;continue
                    if await c.fetchval(same,key,json.dumps(before)) is not True:
                        raise ValueError('Timestamp CAS before-image no longer matches')
                    columns=[k for k in before if before[k]!=after[k]]
                    assignment=','.join('"'+column+'"=r."'+column+'"' for column in columns)
                    await c.execute('UPDATE "'+table+'" t SET '+assignment+
                        ' FROM jsonb_populate_record(NULL::"'+table+'",$2::jsonb) r WHERE t.id=$1',key,json.dumps(after))
                    if await c.fetchval(same,key,json.dumps(after)) is not True:
                        raise ValueError('Timestamp CAS after-image differs')
                    updated+=1
            private_after=await private_fingerprints(c)
            if private_after!=private_before:raise ValueError('Private integration state changed')
        result={'format':'oria-m8-timestamp-correction-report-v1','timestamp_correction_sha256':CORRECTION_SHA256,
            'original_overlay_sha256':args.repair_sha256,'updated_rows':updated,'already_correct_rows':already,
            'verified_rows':52,'verified_fields':59,'only_timestamp_fields_changed':True,
            'private_tables_unchanged':True,'private_fingerprints_before':private_before,
            'private_fingerprints_after':private_after,'runtime_files':files,'activated':False,
            'model_calls':0,'elapsed_seconds':round(time.perf_counter()-started,3)}
        save(args.report_dir/'timestamp-correction-report.json',result)
        return {k:v for k,v in result.items() if k not in ('private_fingerprints_before','private_fingerprints_after','runtime_files')}
    finally:await c.close()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--package',type=Path,required=True)
    p.add_argument('--repair-manifest',type=Path,required=True)
    p.add_argument('--repair-sha256',required=True)
    p.add_argument('--timestamp-correction',type=Path,required=True)
    p.add_argument('--timestamp-correction-sha256',required=True)
    p.add_argument('--runtime-root',type=Path,default=Path('/srv/oria'))
    p.add_argument('--report-dir',type=Path,required=True)
    p.add_argument('--target-dsn-env',default='ORIA_DATABASE_URL')
    print(json.dumps(asyncio.run(correct(p.parse_args()))))

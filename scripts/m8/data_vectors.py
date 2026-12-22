"""Logical Qdrant backup and frozen-vector restoration; never activates aliases.

The backup is an application-level JSONL snapshot with payloads and vectors, not a
Qdrant server .snapshot. It uses read operations only and is portable across data
volumes. Existing collections are never deleted or overwritten on mismatch.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

from qdrant_client import QdrantClient, models

if __package__:
    from scripts.m8.data_release import COLLECTIONS, inside, rows, save, sha, verify_package
else:
    from data_release import COLLECTIONS, inside, rows, save, sha, verify_package


def target_client(env_name):
    url = os.environ.get(env_name, '')
    p = urlsplit(url)
    # Integration service DNS or the explicit integration-only test endpoint.
    if p.scheme != 'http' or (p.hostname, p.port) not in (('qdrant', 6333), ('127.0.0.1', 16335)):
        raise ValueError('Explicit integration Qdrant URL required')
    return QdrantClient(url=url, timeout=180, trust_env=False, check_compatibility=False)


def point_hash(point):
    body = point.model_dump(mode='json') if hasattr(point, 'model_dump') else point
    # Scroll records and upsert points have different optional fields.
    data = {k: body.get(k) for k in ('id', 'payload', 'vector')}
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def existing_hashes(q, collection):
    found = {}; offset = None
    while True:
        points, offset = q.scroll(collection, limit=256, offset=offset, with_payload=True, with_vectors=True)
        for point in points:
            found[str(point.id)] = point_hash(point)
        if offset is None:
            return found


def backup(q, output):
    if (output / 'manifest.json').exists():
        raise ValueError('Do not overwrite a sealed integration logical backup')
    output.mkdir(parents=True, exist_ok=True)
    manifest = {'format': 'oria-m8-qdrant-logical-backup-v1', 'read_only': True, 'collections': [],
                'aliases': [a.model_dump() for a in q.get_aliases().aliases]}
    for item in q.get_collections().collections:
        info = q.get_collection(item.name)
        if not isinstance(info.config.params.vectors, models.VectorParams):
            raise ValueError('Named vector configurations need an explicit restore implementation')
        path = inside(output, item.name + '.jsonl.gz'); count = 0; offset = None
        with gzip.open(path, 'wt', encoding='utf-8') as stream:
            while True:
                points, offset = q.scroll(item.name, limit=256, offset=offset, with_payload=True, with_vectors=True)
                for point in points:
                    stream.write(json.dumps(point.model_dump(mode='json'), separators=(',', ':')) + '\n'); count += 1
                if offset is None: break
        manifest['collections'].append({'collection': item.name, 'path': path.name, 'count': count,
            'sha256': sha(path), 'bytes': path.stat().st_size,
            'vector_params': info.config.params.vectors.model_dump(mode='json'),
            'payload_schema': {k: v.data_type.value for k, v in info.payload_schema.items()}})
    save(output / 'manifest.json', manifest)
    (output / 'manifest.sha256').write_text(sha(output / 'manifest.json') + '\n', 'ascii')
    return manifest


def restore(q, package, backup_manifest, report_dir, runtime_artifact_root=None):
    started = time.perf_counter()
    manifest = verify_package(package, runtime_artifact_root)
    report_dir.mkdir(parents=True, exist_ok=True)
    probe = report_dir / '.m8-vector-report-write-probe'
    probe.write_text('m8', 'ascii'); probe.unlink()
    gate = json.loads(backup_manifest.read_text('utf-8'))
    if (gate.get('format') != 'oria-m8-qdrant-logical-backup-v1' or not gate.get('read_only')
            or (backup_manifest.parent / 'manifest.sha256').read_text('ascii').strip() != sha(backup_manifest)):
        raise ValueError('Sealed integration Qdrant backup is required before restoration')
    for entry in gate['collections']:
        if sha(inside(backup_manifest.parent, entry['path'])) != entry['sha256']:
            raise ValueError('Integration backup file changed')
    report = {'package_sha256': sha(package / 'manifest.json'),
              'alias_activated': False, 'new_model_calls': 0, 'collections': []}
    for entry in manifest['vectors']:
        name = entry['collection']
        if name not in COLLECTIONS:
            raise ValueError('Unexpected public source vector collection')
        expected = {}
        for raw in rows(package, entry):
            point = json.loads(raw)
            expected[str(point['id'])] = point_hash(point)
        if len(expected) != entry['count']:
            raise ValueError('Source vector IDs are duplicated')
        exists = q.collection_exists(name)
        found = existing_hashes(q, name) if exists else {}
        if any(key not in expected or value != expected[key] for key, value in found.items()):
            raise ValueError('Existing integration collection differs; preserve it: ' + name)
        if not exists:
            q.create_collection(name, vectors_config=models.VectorParams(size=entry['dimension'],
                distance=models.Distance(entry['distance'])))
        for key, typ in entry['payload_schema'].items():
            q.create_payload_index(name, key, field_schema=models.PayloadSchemaType(typ), wait=True)
        pending = []; inserted = 0
        for raw in rows(package, entry):
            point = json.loads(raw)
            if str(point['id']) in found:
                continue
            pending.append(models.PointStruct(id=point['id'], vector=point['vector'], payload=point['payload']))
            if len(pending) == 128:
                q.upsert(name, points=pending, wait=True); inserted += len(pending); pending = []
        if pending:
            q.upsert(name, points=pending, wait=True); inserted += len(pending)
        actual = existing_hashes(q, name)
        if actual != expected:
            raise ValueError('Full ID/vector/payload readback differs: ' + name)
        report['collections'].append({'collection': name, 'count': len(actual), 'inserted': inserted,
                                     'existing': len(found), 'full_id_vector_payload_verified': True})
    report['elapsed_seconds'] = round(time.perf_counter() - started, 3)
    save(report_dir / 'vector-restore-report.json', report)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=('backup', 'restore'))
    p.add_argument('--qdrant-url-env', default='ORIA_QDRANT_URL')
    p.add_argument('--output', type=Path)
    p.add_argument('--package', type=Path)
    p.add_argument('--backup-manifest', type=Path)
    p.add_argument('--report-dir', type=Path)
    p.add_argument('--runtime-artifact-root', type=Path)
    args = p.parse_args(); q = target_client(args.qdrant_url_env)
    try:
        if args.action == 'backup':
            if args.output is None: p.error('--output required')
            result = backup(q, args.output)
        else:
            if args.package is None or args.backup_manifest is None or args.report_dir is None:
                p.error('--package, --backup-manifest and --report-dir required')
            result = restore(q, args.package, args.backup_manifest, args.report_dir, args.runtime_artifact_root)
        print(json.dumps(result, ensure_ascii=False))
    finally:
        q.close()


if __name__ == '__main__':
    main()

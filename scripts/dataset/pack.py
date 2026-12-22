"""Build the public dataset-v1 ZIPs offline from the approved M8 snapshot."""
import argparse
import gzip
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from scripts.m8 import data_performance_patch as repair
from scripts.m8 import data_release as release
from scripts.m8 import data_runtime_assets, data_timestamp


TAG = 'dataset-v1'
MAX_BYTES = 1536 * 1024**2
PACKAGE_SHA = '8c9c3d31353c944458488b7f51e264e374a53ed0e35ff2fa5aaf5cfb608180fd'
SUPPLEMENT_SHA = '16c5a8b78d6b39632a3f6bbc46d9e908cdd7d29ca3d8f97dbe2510472d83ffd0'
OVERLAY_SHA = '3a88fd4679543aa5ab49c45642b0a33d8a19b6560e7d07ca1ae00c7312f242ba'
# Only the exported provenance strings change. Keep linked evidence byte-for-byte.
SOURCE_PATH = re.compile(r'D:\\\\code\\\\Projects\\\\oria\\\\(data\\\\[^"]+)')


def checked_bytes(root, entry):
    data = release.inside(root, entry['path']).read_bytes()
    if len(data) != entry['bytes'] or hashlib.sha256(data).hexdigest() != entry['sha256']:
        raise ValueError('Release file differs: ' + entry['path'])
    return data


def checked_jsonl(root, entry):
    data = checked_bytes(root, entry)
    with gzip.open(BytesIO(data)) as stream:
        if sum(1 for line in stream if line.strip()) != entry['count']:
            raise ValueError('Release count differs: ' + entry['path'])
    return data


def table_bytes(package, entry, patch):
    if entry['table'] not in patch['tables'] and entry['table'] not in (
            'source_imports', 'product_reference_prices'):
        return checked_jsonl(package, entry)
    # Project before removing local paths so the M8 before-image checks still run.
    # Match paths directly in JSON text to preserve exact PostgreSQL numbers.
    data = BytesIO()
    count = 0
    with gzip.GzipFile(fileobj=data, mode='wb', compresslevel=4, mtime=0) as stream:
        for row in repair.projected_rows(package, entry, patch):
            row = SOURCE_PATH.sub(lambda match: match[1].replace('\\\\', '/'), row)
            stream.write((row + '\n').encode('utf-8'))
            count += 1
    if count != repair.projected_count(entry, patch):
        raise ValueError('Projected count differs: ' + entry['path'])
    return data.getvalue()


def members(manifest):
    package = release.DEFAULT
    supplement = package.parent / 'runtime-supplement'
    overlay = release.ROOT / repair.REPAIR_DIRECTORY / 'overlay-proposal.json'
    correction = release.ROOT / data_timestamp.DIRECTORY / 'timestamp-correction.json'
    if (release.sha(package / 'manifest.json') != PACKAGE_SHA
            or release.sha(supplement / 'manifest.json') != SUPPLEMENT_SHA):
        raise ValueError('Unapproved M8 manifest')
    source = json.loads((package / 'manifest.json').read_bytes())
    tables = {entry['table']: entry for entry in source['tables']}
    if (not source['ready'] or source['private_data_exported']
            or len(tables) != len(source['tables']) or tables.keys() != set(release.TABLES)
            or tuple(v['collection'] for v in source['vectors']) != release.COLLECTIONS):
        raise ValueError('Unexpected public release scope')
    extra = data_runtime_assets.verify(supplement, PACKAGE_SHA)
    patch = repair.load_patch(overlay, OVERLAY_SHA, package, correction, data_timestamp.CORRECTION_SHA256)
    evidence = repair.runtime_files(overlay, OVERLAY_SHA, package, source_root=release.ROOT)['files']
    evidence += data_timestamp.runtime_files(correction, release.ROOT)

    # M8 imports benchmark_target_matches before benchmark_value_references.
    for table in release.TABLES:
        entry = tables[table]
        data = table_bytes(package, entry, patch)
        manifest['tables'].append({
            'table': entry['table'], 'count': repair.projected_count(entry, patch),
            'path': entry['path'], 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data),
        })
        yield entry['path'], data
    manifest['vectors'] = source['vectors']
    for entry in source['vectors']:
        yield entry['path'], checked_jsonl(package, entry)

    seen = {}
    for root, entries in ((package / 'artifacts', source['artifacts']),
                          (supplement / 'artifacts', extra['files']), (release.ROOT, evidence)):
        for entry in entries:
            key = entry['path']
            if not key.startswith(('data/', 'policies/')):
                raise ValueError('Invalid runtime asset: ' + key)
            if key.startswith('policies/') and release.sha(release.inside(release.ROOT, key)) != entry['sha256']:
                raise ValueError('Source policy differs: ' + key)
            if key in seen:
                if seen[key] != entry['sha256']:
                    raise ValueError('Conflicting runtime asset: ' + key)
                continue
            seen[key] = entry['sha256']
            yield 'artifacts/' + key, checked_bytes(root, entry)


def write_zips(output, files):
    iterator = iter(files)
    pending = next(iterator, None)
    assets = []
    while pending:
        path = output / f'oria-{TAG}-{len(assets) + 1:03}.zip'
        # Stored ZIP entries have 30-byte local and 46-byte central headers,
        # two copies of the filename, and one 22-byte end record per archive.
        size = 22
        with ZipFile(path, 'x', allowZip64=False) as archive:
            while pending:
                name, data = pending
                added = len(data) + 76 + 2 * len(name.encode('utf-8'))
                if size + added > MAX_BYTES:
                    if size == 22:
                        raise ValueError('Single file exceeds ZIP limit: ' + name)
                    break
                info = ZipInfo(name)  # fixed epoch, no host filesystem metadata
                info.create_system = 3
                archive.writestr(info, data)
                size += added
                pending = next(iterator, None)
        if path.stat().st_size != size:
            raise ValueError('Unexpected ZIP size: ' + path.name)
        assets.append({'name': path.name, 'bytes': size, 'sha256': release.sha(path)})
        print(path.name, size, flush=True)
    return assets


def pack(output):
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError('Use an empty output directory')
    manifest = {'format': 'oria-dataset-v1', 'tag': TAG, 'tables': []}
    with TemporaryDirectory(dir=output) as work:
        manifest['assets'] = write_zips(Path(work), members(manifest))
        for asset in manifest['assets']:
            (Path(work) / asset['name']).rename(output / asset['name'])
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', 'utf-8', newline='\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    pack(parser.parse_args().output)

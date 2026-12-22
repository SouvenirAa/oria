"""Pinned program-file dependencies that are not represented by PG path fields."""
import argparse
import json
from pathlib import Path
import shutil

if __package__:
    from scripts.m8.data_release import inside, save, sha
else:
    from data_release import inside, save, sha

ROOT = Path(__file__).resolve().parents[2] if __package__ else Path.cwd()
PINNED = {
    'data/reports/performance-identity-20261031/prepared/review-allowlist.json':
        'fd4a34914c65b436c4320af251b7416ccebc10c99d9e44ac039aba7cb8164667',
    'data/reports/nv7000-proxy-20261031/prepared/review-allowlist.json':
        '0475796f850e47c800f4ad356b33594603a9e4e96cc114bb5632c4c11137ee59',
}
QUERY = 'data/knowledge/batches/k5-retrieval-evaluation-20261028/'
QUERY_FILES = (QUERY+'indexes/qwen3.7-text-embedding--77dd389bfca3/query-identity.json',
               QUERY+'indexes/qwen3.7-text-embedding--77dd389bfca3/query-vectors.npy',
               QUERY+'evaluation/retrieval-results.jsonl.gz')


def export(output, base_package):
    if (output/'manifest.json').exists():
        raise ValueError('Do not overwrite a sealed runtime supplement')
    required = dict(PINNED); review_count = 0
    for key, digest in PINNED.items():
        path = inside(ROOT, key)
        if sha(path) != digest:
            raise ValueError('Pinned performance review manifest differs')
        data = json.loads(path.read_text('utf-8')); review_count += len(data['reviews'])
        for review in data['reviews'].values():
            for evidence in review['evidence_refs']:
                key = evidence['file']; digest = evidence['sha256']
                if key in required and required[key] != digest:
                    raise ValueError('Runtime evidence references disagree')
                required[key] = digest
    for key in QUERY_FILES:
        required[key] = sha(inside(ROOT, key))
    files = []
    for key, digest in sorted(required.items()):
        source = inside(ROOT, key)
        if sha(source) != digest:
            raise ValueError('Referenced runtime evidence file differs: ' + key)
        dest = inside(output/'artifacts', key); dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
        files.append({'path': key, 'sha256': digest, 'bytes': dest.stat().st_size})
    manifest = {'format': 'oria-m8-runtime-supplement-v1',
        'base_package_sha256': sha(base_package/'manifest.json'), 'files': files,
        'review_count': review_count, 'bytes': sum(x['bytes'] for x in files), 'new_model_calls': 0}
    save(output/'manifest.json', manifest)
    (output/'manifest.sha256').write_text(sha(output/'manifest.json')+'\n', 'ascii')
    return manifest


def verify(supplement, base_package_sha256, runtime_root=None):
    manifest = json.loads((supplement/'manifest.json').read_text('utf-8'))
    if (manifest.get('format') != 'oria-m8-runtime-supplement-v1'
            or manifest.get('base_package_sha256') != base_package_sha256
            or (supplement/'manifest.sha256').read_text('ascii').strip() != sha(supplement/'manifest.json')):
        raise ValueError('Runtime supplement is not bound to this frozen public package')
    entries = {x['path']: x for x in manifest['files']}
    if len(entries) != len(manifest['files']) or not set(PINNED).union(QUERY_FILES) <= set(entries):
        raise ValueError('Required pinned runtime dependencies are missing')
    for key, digest in PINNED.items():
        if entries[key]['sha256'] != digest:
            raise ValueError('Pinned review identity differs')
    root = runtime_root or supplement/'artifacts'
    for item in manifest['files']:
        if sha(inside(root, item['path'])) != item['sha256']:
            raise ValueError('Runtime dependency file SHA differs: ' + item['path'])
    for key in PINNED:
        data = json.loads(inside(root,key).read_text('utf-8'))
        for review in data['reviews'].values():
            for ref in review['evidence_refs']:
                if ref['file'] not in entries or entries[ref['file']]['sha256'] != ref['sha256']:
                    raise ValueError('Pinned review evidence closure is incomplete')
    return manifest


def copy(supplement, base_package_sha256, runtime_root):
    manifest = verify(supplement, base_package_sha256); copied = existing = 0
    for item in manifest['files']:
        target = inside(runtime_root, item['path'])
        if target.exists():
            if sha(target) != item['sha256']:
                raise ValueError('Existing runtime dependency differs; do not overwrite it')
            existing += 1; continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(inside(supplement/'artifacts', item['path']), target); copied += 1
    verify(supplement, base_package_sha256, runtime_root)
    return {'copied': copied, 'existing': existing, 'runtime_files_verified': len(manifest['files'])}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=('export','verify','copy'))
    p.add_argument('--supplement', type=Path, required=True)
    p.add_argument('--base-package', type=Path, required=True)
    p.add_argument('--runtime-root', type=Path)
    args = p.parse_args()
    if args.action=='export': result=export(args.supplement,args.base_package)
    elif args.action=='copy':
        if args.runtime_root is None: p.error('--runtime-root required')
        result=copy(args.supplement,sha(args.base_package/'manifest.json'),args.runtime_root)
    else: result=verify(args.supplement,sha(args.base_package/'manifest.json'),args.runtime_root)
    if 'files' in result:
        result={k:result[k] for k in ('format','base_package_sha256','review_count','bytes')}
        result['files']=len(json.loads((args.supplement/'manifest.json').read_text('utf-8'))['files'])
        result['manifest_sha256']=sha(args.supplement/'manifest.json')
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__': main()

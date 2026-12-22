"""Read-only startup gate for an already imported M8 public release.

This replaces fixture seeding, never imports data or grants model permission.
The activation receipt is written only after backup/import/reconciliation by the
M8 release procedure. PG publication identities and the original published-file
readiness checks are verified again on every start.
"""
import asyncio
import hashlib
import json
from pathlib import Path
import re

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import load_settings
from app.infrastructure.persistence.catalog_reads import PostgresCatalogReads
from app.infrastructure.persistence.solver_policy import load_solver_policy

ROOT = Path(__file__).resolve().parents[2]
RECEIPT = ROOT / 'data/releases/m8-20261106/activation.json'
QUERY_BATCH = 'data/knowledge/batches/k5-retrieval-evaluation-20261028/'
REQUIRED_RUNTIME = {
    'data/reports/performance-identity-20261031/prepared/review-allowlist.json',
    'data/reports/nv7000-proxy-20261031/prepared/review-allowlist.json',
    QUERY_BATCH + 'indexes/qwen3.7-text-embedding--77dd389bfca3/query-identity.json',
    QUERY_BATCH + 'indexes/qwen3.7-text-embedding--77dd389bfca3/query-vectors.npy',
    QUERY_BATCH + 'evaluation/retrieval-results.jsonl.gz',
}


def read_receipt(path=RECEIPT):
    data = json.loads(path.read_text('utf-8'))
    if (data.get('format') != 'oria-m8-activation-v1'
            or data.get('public_data_verified') is not True
            or data.get('database') != 'oria_integration'
            or not data.get('indexes') or not data.get('package_sha256')
            or not isinstance(data.get('runtime_files'), list)):
        raise ValueError('Missing verified M8 public-data activation receipt')
    for entry in data['indexes']:
        if set(entry) != {'id', 'index_kind', 'vector_collection'}:
            raise ValueError('Unexpected publication receipt fields')
    if not REQUIRED_RUNTIME <= {entry.get('path') for entry in data['runtime_files']}:
        raise ValueError('Missing runtime review evidence or reusable query-vector files')
    return data


def verify_runtime_files(receipt, root=ROOT):
    for entry in receipt['runtime_files']:
        path = entry.get('path', '')
        expected = entry.get('sha256', '')
        if (not isinstance(path, str) or '\\' in path or ':' in path
                or '..' in path.split('/') or path.startswith('/')
                or not re.fullmatch('[0-9a-f]{64}', expected)):
            raise ValueError('Invalid runtime dependency identity')
        resolved = (root / path).resolve()
        if not resolved.is_relative_to(root.resolve()) or not resolved.is_file():
            raise ValueError('Runtime dependency is missing or escapes the release')
        with resolved.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                raise ValueError('Runtime dependency SHA differs from the release')


async def verify():
    settings = load_settings()
    url = make_url(settings.database_url.get_secret_value())
    if (settings.runtime_environment != 'integration' or url.host != 'postgres'
            or url.database != 'oria_integration' or url.username != 'oria_integration'):
        raise ValueError('M8 startup gate requires the isolated integration database')
    receipt = read_receipt()
    verify_runtime_files(receipt)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            solver_policy = await load_solver_policy(connection)
            for expected in receipt['indexes']:
                actual = (await connection.execute(sa.text(
                    "SELECT id::text, vector_collection FROM index_publications "
                    "WHERE scope='public' AND state='active' AND index_kind=:kind"),
                    {'kind': expected['index_kind']})).mappings().all()
                if len(actual) != 1 or dict(actual[0]) != {
                        'id': expected['id'], 'vector_collection': expected['vector_collection']}:
                    raise ValueError('M8 active publication differs from the activation receipt')
        async with PostgresCatalogReads(engine).snapshot() as session:
            readiness = await session.readiness()
        return {'public_data_verified': True, 'database': url.database,
                'indexes': receipt['indexes'], 'readiness': readiness,
                'runtime_files_verified': len(receipt['runtime_files']),
                'solver_policy': solver_policy,
                'models_probed': False, 'model_cost_permission_granted': False,
                'm8_all_gates_passed': False}
    finally:
        await engine.dispose()


if __name__ == '__main__':
    print(json.dumps(asyncio.run(verify()), ensure_ascii=False))

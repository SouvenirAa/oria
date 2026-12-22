"""Only a published, hashed and code-compatible M5 policy can drive PG solving."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

import sqlalchemy as sa

from app.domain.optimizer_contracts import SolverPolicy
from app.domain.state_contracts import StateError
from app.infrastructure.db import schema as s

ROOT = Path(__file__).resolve().parents[3]


async def load_solver_policy(connection):
    t = s.knowledge_tables['policy_versions']
    rows = (await connection.execute(sa.select(t).where(t.c.policy_kind=='optimizer', t.c.state=='active'))).mappings().all()
    if len(rows) != 1:
        raise StateError('SOLVER_POLICY_UNAVAILABLE', '整机求解策略未发布', 503)
    row = rows[0]
    path = (ROOT / row['content_ref']).resolve()
    if not path.is_relative_to(ROOT):
        raise StateError('SOLVER_POLICY_UNAVAILABLE', '求解策略文件不可读', 503)
    # Runtime data is mounted over /data. An immutable policy shipped with the
    # image can supply this exact published artifact on a fresh runtime volume.
    # Never mask an existing corrupt file, or substitute a different reference.
    if not path.is_file() and row['content_ref']=='data/manifests/optimizer-policy-m5-v5.json':
        path=(ROOT/'policies/optimizer-policy-m5-v5.json').resolve()
    if not path.is_relative_to(ROOT) or not path.is_file():
        raise StateError('SOLVER_POLICY_UNAVAILABLE', '求解策略文件不可读', 503)
    encoded = path.read_bytes()
    try:
        value = json.loads(encoded)
        if hashlib.sha256(encoded).hexdigest()!=row['content_sha256'] or value['parameters']!=asdict(SolverPolicy()) or value['parameters']['version']!=row['version']:
            raise ValueError('Incompatible policy identity')
    except (ValueError, KeyError, TypeError):
        raise StateError('SOLVER_POLICY_UNAVAILABLE', '求解策略身份不一致', 503)
    return {'solver_policy': row['version'], 'solver_policy_sha256': row['content_sha256'],
            'solver_policy_publication_id': str(row['id'])}

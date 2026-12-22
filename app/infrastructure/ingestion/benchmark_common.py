"""Disk-backed, deterministic staging for the three benchmark providers."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from uuid import UUID, uuid5

NAMESPACE = UUID('dfd5a978-fdf6-4922-a814-2e46ab1c5f79')
TABLES = ('benchmark_targets', 'benchmark_suites', 'benchmark_metrics', 'benchmark_runs',
          'benchmark_values', 'benchmark_target_matches', 'benchmark_value_references',
          'benchmark_selections')


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def stable_id(kind, *parts):
    return str(uuid5(NAMESPACE, canonical([kind, *map(str, parts)])))


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def file_hash(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def records(path):
    with Path(path).open(encoding='utf-8-sig') as handle:
        for number, line in enumerate(handle, 1):
            if line.strip():
                yield number, json.loads(line)


def positive(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def merge_dict(old, new):
    result = dict(old)
    orders = {'match_status': ['unverified', 'confirmed', 'rejected'],
              'validity_status': ['unverified', 'valid', 'invalid'],
              'validation_status': ['pending', 'passed', 'quarantined'],
              'detail_state': ['not_fetched', 'partial', 'complete']}
    for key, value in new.items():
        before = result.get(key)
        if value is None and before is not None:
            continue
        if isinstance(before, dict) and isinstance(value, dict):
            result[key] = merge_dict(before, value)
        elif isinstance(before, list) and isinstance(value, list):
            seen = {canonical(v) for v in before}
            result[key] = before + [v for v in value if canonical(v) not in seen]
        elif key in orders and before in orders[key] and value in orders[key]:
            result[key] = max((before, value), key=orders[key].index)
        else:
            result[key] = value
    return result


class Stage:
    def __init__(self, root, path, *, batch_key='20261022-three-source-v1', initialize=True):
        self.root, self.path = Path(root).resolve(), Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.execute('PRAGMA journal_mode=WAL')
        self.connection.execute('PRAGMA synchronous=NORMAL')
        self.connection.execute('PRAGMA cache_size=-262144')
        self.connection.execute('CREATE TABLE IF NOT EXISTS rows (kind TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(kind,id)) WITHOUT ROWID')
        self.connection.execute('CREATE TABLE IF NOT EXISTS inputs (path TEXT PRIMARY KEY, sha TEXT NOT NULL, bytes INTEGER NOT NULL)')
        self.batch_key = batch_key
        self.batch_ids = {p: stable_id('batch', batch_key, p) for p in ('passmark', '3dmark', 'blender')}
        source = self.root / 'data/benchmarks/passmark/20261022-estimates/inputs/target-inputs.jsonl'
        self.targets_by_key = {r['target_id']: r for _, r in records(source)}
        self.register_input(source)
        if initialize:
            feature_path = self.root / 'data/benchmarks/passmark/20261022-estimates/records/model-features.jsonl'
            features = {r['target_id']: r for _, r in records(feature_path)}
            self.register_input(feature_path)
            for key, row in self.targets_by_key.items():
                self.put('benchmark_targets', {'id': self.target_id(key), 'target_key': key,
                         'category': row['category'] if row['category'] in ('CPU', 'GPU') else 'Storage',
                         'storage_type': row['category'] if row['category'] in ('SSD', 'HDD', 'SSHD') else None,
                         'name': row['name'], 'identity_scope': row['identity_scope'],
                         'spec_snapshot': {'features': features[key], 'identity_cautions': row['identity_cautions'],
                                           'product_ids': row['product_ids']}})

    def target_id(self, key):
        if key not in self.targets_by_key:
            raise ValueError('Unknown local target: ' + str(key))
        return stable_id('target', key)

    def register_input(self, path):
        path = Path(path).resolve()
        key = path.relative_to(self.root).as_posix() if path.is_relative_to(self.root) else str(path)
        if not self.connection.execute('SELECT 1 FROM inputs WHERE path=?', (key,)).fetchone():
            self.connection.execute('INSERT INTO inputs VALUES (?,?,?)', (key, file_hash(path), path.stat().st_size))
        return key

    def get(self, table, row_id):
        found = self.connection.execute('SELECT payload FROM rows WHERE kind=? AND id=?', (table, str(row_id))).fetchone()
        return json.loads(found[0]) if found else None

    def put(self, table, row, *, merge=False):
        if table not in (*TABLES, 'source_imports', 'product_benchmark_cache'):
            raise ValueError('Unexpected stage table: ' + table)
        row = dict(row)
        row['id'] = str(row['id'])
        old = self.get(table, row['id'])
        if old is not None:
            if old == row:
                return row['id']
            if not merge:
                raise ValueError(f'Conflicting duplicate {table}:{row["id"]}')
            row = merge_dict(old, row)
        self.connection.execute('INSERT INTO rows VALUES (?,?,?) ON CONFLICT(kind,id) DO UPDATE SET payload=excluded.payload',
                                (table, row['id'], canonical(row)))
        return row['id']

    def suite(self, provider, suite_code, variant, name, subject_scope, description=None):
        row_id = stable_id('suite', provider, suite_code, variant)
        return self.put('benchmark_suites', {'id': row_id, 'provider': provider, 'suite_code': suite_code,
                        'variant': variant, 'name': name, 'subject_scope': subject_scope,
                        'description': description}, merge=True)

    def metric(self, suite_id, metric_code, name, unit, direction, subject_category, metric_role):
        row_id = stable_id('metric', suite_id, metric_code)
        return self.put('benchmark_metrics', {'id': row_id, 'suite_id': suite_id, 'metric_code': metric_code,
                        'name': name, 'unit': unit, 'direction': direction,
                        'subject_category': subject_category, 'metric_role': metric_role}, merge=True)

    def run_id(self, provider, ingest_key):
        return stable_id('run', provider, ingest_key)

    def value_id(self, run_id, metric_id, subject_key):
        return stable_id('value', run_id, metric_id, subject_key)

    def run(self, provider, ingest_key, **fields):
        row_id = self.run_id(provider, ingest_key)
        row = {'id': row_id, 'import_id': self.batch_ids[provider], 'ingest_key': f'{provider}:{ingest_key}',
               'record_kind': 'user_run', 'result_namespace': provider, 'comparison_group': 'unknown',
               'validity_status': 'unverified', 'detail_state': 'not_fetched',
               'configuration': {}, 'evidence_refs': {}, 'source_metadata': {}, **fields}
        if isinstance(row['evidence_refs'], list):
            row['evidence_refs'] = {'records': row['evidence_refs']}
        return self.put('benchmark_runs', row, merge=True)

    def value(self, run_id, metric_id, subject_key, **fields):
        row_id = self.value_id(run_id, metric_id, subject_key)
        row = {'id': row_id, 'run_id': run_id, 'metric_id': metric_id, 'subject_key': subject_key,
               'value_kind': 'user_measured', 'value_status': 'valid', 'validation_status': 'passed',
               'calculation_metadata': {}, **fields}
        old = self.get('benchmark_values', row_id)
        if old and old.get('value_status') == 'conflict':
            row['value_status'], row['validation_status'] = 'conflict', 'quarantined'
        if old and old.get('value') is not None and row.get('value') is not None and old['value'] != row['value']:
            # A provider adapter can explicitly resolve documented rounding before
            # calling this helper; unexplained competing values are quarantined.
            row['calculation_metadata'] = merge_dict(old.get('calculation_metadata', {}), row['calculation_metadata'])
            row['calculation_metadata']['conflicting_observed_values'] = [old['value'], row['value']]
            row['value_status'], row['validation_status'] = 'conflict', 'quarantined'
        return self.put('benchmark_values', row, merge=True)

    def match(self, provider, target_key, value_id, metric_id, match_scope, match_status='confirmed',
              match_method='prepared_identity', match_evidence=None, rejection_reason=None, prepared_record_key=None):
        target_id = self.target_id(target_key)
        return self.put('benchmark_target_matches', {'id': stable_id('match', target_id, value_id),
                        'target_id': target_id, 'value_id': value_id, 'metric_id': metric_id,
                        'import_id': self.batch_ids[provider], 'match_scope': match_scope,
                        'match_status': match_status, 'match_method': match_method,
                        'match_evidence': match_evidence or {}, 'rejection_reason': rejection_reason,
                        'prepared_record_key': prepared_record_key}, merge=True)

    def iter_rows(self, table):
        for (payload,) in self.connection.execute('SELECT payload FROM rows WHERE kind=? ORDER BY id', (table,)):
            yield json.loads(payload)

    def counts(self):
        return dict(self.connection.execute('SELECT kind,count(*) FROM rows GROUP BY kind'))

    def commit(self):
        self.connection.commit()

    def close(self):
        self.connection.commit()
        checkpoint = self.connection.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
        self.connection.close()
        if checkpoint[0] != 0:
            raise RuntimeError('Cannot seal the stage while another reader prevents WAL checkpointing')

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from scripts.m8 import data_activate as a


NONCE = 'a' * 32
NOW = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)


def permit(**changes):
    value = {'format': 'oria-m8-worker-stop-permit-v1', 'nonce': NONCE,
             'plan_sha256': 'b' * 64, 'project': 'oria-integration',
             'worker_name': 'oria-integration-worker-1', 'worker_id': 'c' * 64,
             'worker_status': 'exited', 'worker_running': False, 'checked_at': NOW.isoformat()}
    return value | changes


def test_fresh_exact_worker_permit():
    a.permit_gate(permit(), {'nonce': NONCE}, 'b' * 64, NOW)


@pytest.mark.parametrize('changes', (
    {'nonce': 'd' * 32}, {'plan_sha256': 'd' * 64}, {'worker_running': True},
    {'project': 'oria'}, {'worker_name': 'oria-worker-1'}, {'worker_status': 'paused'},
    {'worker_id': 'bad'}, {'checked_at': (NOW-timedelta(seconds=31)).isoformat()},
    {'checked_at': (NOW+timedelta(seconds=6)).isoformat()},
))
def test_worker_permit_rejects_stale_or_wrong_authority(changes):
    with pytest.raises(ValueError):
        a.permit_gate(permit(**changes), {'nonce': NONCE}, 'b' * 64, NOW)


def indexes():
    return [{'id': kind+'-id', 'index_kind': kind, 'scope': 'public',
             'embedding_model': 'qwen3.7-text-embedding', 'embedding_dimension': 1024,
             'vector_collection': 'collection-'+kind} for kind in ('product','knowledge')]


def test_only_two_separate_approved_public_vector_spaces():
    expected = {'oria_products_public': 'collection-product', 'oria_knowledge_public': 'collection-knowledge'}
    assert a.desired_aliases({'index_publications': indexes()}) == expected
    wrong = indexes(); wrong[1]['embedding_dimension'] = 768
    with pytest.raises(ValueError): a.desired_aliases({'index_publications': wrong})
    wrong = indexes(); wrong[1]['scope'] = 'private'
    with pytest.raises(ValueError): a.desired_aliases({'index_publications': wrong})


class FakeQdrant:
    def __init__(self):
        self.aliases = {'unrelated': 'keep'}
        self.operations = []

    def get_aliases(self):
        return SimpleNamespace(aliases=[SimpleNamespace(alias_name=k, collection_name=v) for k,v in self.aliases.items()])

    def update_collection_aliases(self, operations):
        after = dict(self.aliases)
        for op in operations:
            raw = op.model_dump()
            if 'delete_alias' in raw:
                after.pop(raw['delete_alias']['alias_name'])
            else:
                value = raw['create_alias']; after[value['alias_name']] = value['collection_name']
        self.aliases = after; self.operations.extend(operations)

    def close(self): pass


def test_atomic_alias_switch_preserves_unrelated_and_compensates():
    q = FakeQdrant(); before = {k: None for k in a.ALIASES.values()}
    after = a.desired_aliases({'index_publications': indexes()})
    a.switch_aliases(q, before, after)
    assert q.aliases['unrelated'] == 'keep'
    a.switch_aliases(q, after, before)
    assert q.aliases == {'unrelated': 'keep'}


def test_alias_concurrency_is_never_overwritten():
    q = FakeQdrant(); q.aliases['oria_products_public'] = 'other-writer'
    with pytest.raises(ValueError):
        a.switch_aliases(q, {k: None for k in a.ALIASES.values()}, a.desired_aliases({'index_publications': indexes()}))
    assert q.operations == []


def test_fixture_id_list_is_exact_and_no_private_table_update():
    assert len(a.FIXTURE_IDS) == len(set(a.FIXTURE_IDS)) == 8
    executed = []
    class Connection:
        async def execute(self, sql, *args): executed.append((sql,args))
    config = {'index_publications': [{'id':'00000000-0000-0000-0000-000000000001'}],
              'catalog_publications': [{'id':'00000000-0000-0000-0000-000000000002'}],
              'policy_versions': [{'id':'00000000-0000-0000-0000-000000000003','policy_kind':'retrieval'}],
              'dictionary_releases': [{'id':'00000000-0000-0000-0000-000000000004'}]}
    asyncio.run(a.change_pointers(Connection(), config))
    fixture = [x for x in executed if x[0].startswith('UPDATE products')]
    assert len(fixture) == 1 and "status='inactive'" in fixture[0][0]
    assert {str(x) for x in fixture[0][1][0]} == set(a.FIXTURE_IDS)
    assert all('DELETE' not in sql and 'DROP' not in sql and 'users' not in sql for sql,_ in executed)
    assert any("scope='public'" in sql for sql,_ in executed if 'index_publications' in sql)


@pytest.mark.parametrize('failure', ('commit', 'receipt'))
def test_failure_compensates_aliases_and_precise_pg_state_without_receipt(tmp_path, monkeypatch, failure):
    package = tmp_path/'release'; package.mkdir()
    reports = tmp_path/'reports'; reports.mkdir()
    state = tmp_path/'handoff'; state.mkdir()
    runtime = tmp_path/'runtime'; runtime.mkdir()
    for path in (package/'manifest.json',reports/'import-report.json',reports/'vector-restore-report.json'):
        path.write_text('{}','utf-8')
    pg = tmp_path/'pg.json'; pg.write_text('{}','utf-8')
    qd = tmp_path/'qd.json'; qd.write_text('{}','utf-8')
    supplement = tmp_path/'supplement'; supplement.mkdir()
    (supplement/'manifest.json').write_text('{}','utf-8')
    before = {'phase': 'before'}; after = {'phase': 'after'}
    plan = {'passed':True,'nonce':NONCE,'package_sha256':a.sha(package/'manifest.json'),
            'pg_backup_report_sha256':a.sha(pg),'qdrant_backup_manifest_sha256':a.sha(qd),
            'runtime_supplement_manifest_sha256':a.sha(supplement/'manifest.json'), 'runtime_files':[],
            'reports':{'import_report_sha256':a.sha(reports/'import-report.json'),
                       'vector_report_sha256':a.sha(reports/'vector-restore-report.json')},
            'config':{'index_publications':indexes()}, 'before_pointers':before,
            'before_aliases':{k:None for k in a.ALIASES.values()},
            'desired_aliases':a.desired_aliases({'index_publications':indexes()})}
    a.save(state/'activation-plan.json',plan)
    a.save(state/'worker-stop-permit.json',permit(plan_sha256=a.sha(state/'activation-plan.json'),
        checked_at=datetime.now(timezone.utc).isoformat()))
    class Transaction:
        def __init__(self,c): self.c=c; self.previous=deepcopy(c.state)
        async def start(self): pass
        async def commit(self):
            if failure=='commit': raise RuntimeError('injected transaction failure')
        async def rollback(self): self.c.state=deepcopy(self.previous)
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
    class Connection:
        state=deepcopy(before)
        def transaction(self): return Transaction(self)
        async def execute(self,*args): pass
        async def fetchval(self,*args): return 0
        def is_closed(self): return False
        async def close(self): pass
    c=Connection();q=FakeQdrant()
    async def connect(*args,**kwargs): return c
    async def capture(c,config): return deepcopy(c.state)
    async def change(c,config): c.state=deepcopy(after)
    async def restore(c,config): c.state=deepcopy(before)
    async def private(c): return {'users':{'count':2,'md5':'same'}}
    monkeypatch.setattr(a.asyncpg,'connect',connect)
    monkeypatch.setattr(a,'target_dsn',lambda _: 'integration-only')
    monkeypatch.setattr(a,'target_client',lambda _:q)
    monkeypatch.setattr(a,'backup_gate',lambda _:None)
    monkeypatch.setattr(a,'qdrant_backup_gate',lambda _:None)
    monkeypatch.setattr(a,'capture_pointers',capture)
    monkeypatch.setattr(a,'change_pointers',change)
    monkeypatch.setattr(a,'restore_pointers',restore)
    monkeypatch.setattr(a,'private_fingerprints',private)
    if failure=='receipt':
        def failed_replace(*args): raise OSError('injected receipt failure')
        monkeypatch.setattr(a.os,'replace',failed_replace)
    args=SimpleNamespace(nonce=NONCE,state_dir=state,package=package,reports_dir=reports,
        pg_backup=pg,qdrant_backup=qd,runtime_root=runtime,target_dsn_env='unused',qdrant_url_env='unused')
    args.runtime_supplement=supplement
    with pytest.raises(RuntimeError): asyncio.run(a.commit(args))
    assert c.state==before and q.aliases=={'unrelated':'keep'}
    assert not (runtime/a.RECEIPT).exists()
    result=json.loads((state/'activation-failure.json').read_text('utf-8'))
    assert result['compensation']=={'aliases_restored':True,'pg_restored':True}

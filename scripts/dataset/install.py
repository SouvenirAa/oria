"""Provision the isolated oria-full Compose project. No source DB or API key needed."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import asyncpg
from qdrant_client import QdrantClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import load_settings
from app.infrastructure.persistence.catalog_reads import PostgresCatalogReads
from app.infrastructure.persistence.fair_scheduler import SchedulerRuntime
from app.infrastructure.persistence.solver_policy import load_solver_policy
from scripts.dataset.assets import MANIFEST, ensure_assets, read_manifest
from scripts.dataset.restore import import_tables, import_vectors, unpack
from scripts.m8.data_activate import desired_aliases, live_aliases
from scripts.m8.release_guard import REQUIRED_RUNTIME

ROOT = Path(__file__).resolve().parents[2]
VECTOR_URL = 'http://qdrant:6333'


def full_url(settings):
    url = make_url(settings.database_url.get_secret_value())
    if (settings.runtime_environment != 'integration' or settings.deployment_id != 'oria-full'
            or (url.host, url.database, url.username) != ('postgres', 'oria_full', 'oria_full')
            or settings.agent_allow_model_calls or settings.routing_allow_model_calls
            or settings.worker_model_calls_enabled or settings.retrieval_allow_model_calls):
        raise RuntimeError('Full setup requires the offline oria-full init service')
    return url


async def local_account(conn, digest):
    # The 2026-11-06 snapshot predates the current solver. Retain its retired policy.
    ref = 'policies/optimizer-policy-m5-v5.json'
    raw = (ROOT / ref).read_bytes()
    await conn.execute("UPDATE policy_versions SET state='retired' WHERE policy_kind='optimizer' AND state='active'")
    await conn.execute("""
        INSERT INTO policy_versions (policy_kind,version,content_ref,content_sha256,state,
                                     activated_at,approved_by,validation_report_ref)
        VALUES ('optimizer',$1,$2,$3,'active',now(),'local-full','scripts/dataset/manifest.json')
    """, json.loads(raw)['parameters']['version'], ref, hashlib.sha256(raw).hexdigest())
    user = await conn.fetchval("INSERT INTO users (display_name,status) VALUES ('本地用户','active') RETURNING id")
    await conn.execute("""
        INSERT INTO auth_identities (user_id,issuer,subject) VALUES ($1,'urn:oria:integration','full-user')
    """, user)
    # Keep the install receipt in the same transaction as the imported tables.
    await conn.execute('CREATE TABLE oria_local_dataset (sha256 text PRIMARY KEY)')
    await conn.execute('INSERT INTO oria_local_dataset VALUES ($1)', digest)


async def provision(conn, manifest):
    digest = hashlib.sha256(MANIFEST.read_bytes()).hexdigest()
    if await conn.fetchval("SELECT current_database()") != 'oria_full':
        raise RuntimeError('Unexpected database')
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('oria-full',0))")
    if await conn.fetchval("SELECT to_regclass('public.oria_local_dataset') IS NOT NULL"):
        if await conn.fetchval('SELECT sha256 FROM oria_local_dataset') != digest:
            raise RuntimeError('已有数据集与代码版本不同，已保留原数据。请使用对应版本启动。')
        print('本机已安装同一版本，跳过下载和写入。')
        return
    if await conn.fetchval('SELECT EXISTS(SELECT 1 FROM users) OR EXISTS(SELECT 1 FROM products)'):
        raise RuntimeError('仅允许首次安装到空库，保留已有数据。')
    local = os.getenv('ORIA_DATASET_LOCAL') == '1'
    cache = ROOT / 'data' / '.release-cache' / manifest['tag']
    if not local:
        cache.mkdir(parents=True, exist_ok=True)
    directory = Path('/dataset') if local else cache
    await asyncio.to_thread(ensure_assets, directory, manifest, None if local else os.getenv('ORIA_DATASET_REPO', ''))
    with TemporaryDirectory(prefix='oria-') as temp:
        work = Path(temp)
        await asyncio.to_thread(unpack, directory, manifest, work, ROOT)
        await import_tables(conn, work, manifest)
        await local_account(conn, digest)
        await asyncio.to_thread(import_vectors, work, manifest)


async def check_and_start(url, manifest):
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            await load_solver_policy(c)
            governance = (await c.exec_driver_sql(
                "SELECT id FROM policy_versions WHERE policy_kind='runtime_governance' AND state='active'"
            )).scalar_one()
            rows = (await c.exec_driver_sql(
                "SELECT * FROM index_publications WHERE scope='public' AND state='active'"
            )).mappings().all()
            expected = desired_aliases({'index_publications': rows})
        if any(not (ROOT / path).is_file() for path in REQUIRED_RUNTIME):
            raise RuntimeError('完整数据卷缺少运行文件，请核对数据卷。')
        async with PostgresCatalogReads(engine).snapshot() as session:
            await session.readiness()
        q = QdrantClient(url=VECTOR_URL, timeout=30, check_compatibility=False, trust_env=False)
        try:
            aliases = live_aliases(q)
            if any(aliases.get(k) != v for k, v in expected.items()):
                raise RuntimeError('Qdrant alias mismatch')
            for item in manifest['vectors']:
                if q.count(item['collection'], exact=True).count != item['count']:
                    raise RuntimeError('Qdrant point count mismatch')
        finally:
            q.close()
        scheduler = SchedulerRuntime(engine, environment='integration')
        for pool in ('chat_interactive', 'background', 'data'):
            await scheduler.configure_pool(pool, governance)
    finally:
        await engine.dispose()


async def main():
    url = full_url(load_settings(env_file=None))
    manifest = read_manifest()
    conn = await asyncpg.connect(url.set(drivername='postgresql').render_as_string(hide_password=False))
    try:
        async with conn.transaction():
            await provision(conn, manifest)
    finally:
        await conn.close()
    await check_and_start(url, manifest)
    cache = ROOT / 'data' / '.release-cache' / manifest['tag']
    for asset in manifest['assets']:
        (cache / asset['name']).unlink(missing_ok=True)
    print(f"{manifest['tag']} 完整版就绪，已核验数据库、策略、检索文件与向量集合。")


if __name__ == '__main__':
    asyncio.run(main())

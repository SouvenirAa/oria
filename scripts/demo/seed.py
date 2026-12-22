"""Provision only the isolated local demo. No external model or imported user data."""
import asyncio
import hashlib
import json
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.application.services.build_optimizer import BuildOptimizerService
from app.config import load_settings
from app.domain.state_contracts import RequirementDraft, canonical_hash
from app.infrastructure.db.schema import metadata
from app.infrastructure.persistence.build_candidates import PostgresBuildCandidates
from app.infrastructure.persistence.build_optimizer import PostgresOptimizerWrites
from app.infrastructure.persistence.fair_scheduler import SchedulerRuntime
from app.infrastructure.persistence.solver_policy import load_solver_policy
from scripts.demo.catalog import load_catalog
from scripts.m7.seed import add, ident

ROOT = Path(__file__).resolve().parents[2]
USER, CHAT, TASK, REQ, REV, BUILD, MESSAGE = [
    ident('demo:' + key) for key in ('user', 'chat', 'task', 'req', 'rev', 'build', 'message')
]
TITLE = '体验示例 · 8000 元游戏主机'


def demo_url(settings):
    url = make_url(settings.database_url.get_secret_value())
    if (settings.runtime_environment != 'integration' or settings.deployment_id != 'oria-demo'
            or (url.host, url.database, url.username) != ('postgres', 'oria_demo', 'oria_demo')
            or settings.agent_allow_model_calls or settings.routing_allow_model_calls
            or settings.worker_model_calls_enabled or settings.retrieval_allow_model_calls):
        raise RuntimeError('Demo setup requires the isolated, offline oria-demo init service')
    return url


async def install(c):
    await add(c, 'users', id=USER, display_name='本地体验用户', status='active')
    await add(c, 'auth_identities', id=ident('demo:identity'), user_id=USER,
              issuer='urn:oria:integration', subject='demo-user')
    for kind, name in [('runtime_governance', 'runtime-governance-v1'), ('optimizer', 'optimizer-policy-m5-v5')]:
        path = ROOT / 'policies' / (name + '.json')
        data = path.read_bytes()
        version = json.loads(data)['parameters']['version'] if kind == 'optimizer' else name
        ref = path.relative_to(ROOT).as_posix()
        await add(c, 'policy_versions', id=ident('demo:' + kind), policy_kind=kind, version=version,
                  content_ref=ref, content_sha256=hashlib.sha256(data).hexdigest(), state='active',
                  activated_at=sa.func.now(), approved_by='local-demo', validation_report_ref=ref)
    capabilities = {'pc_tower': 'pc_diy', 'headphones': 'single_device', 'speakers': 'single_device',
                    'monitor': 'single_device', 'keyboard_custom': 'keyboard_custom'}
    manifest = ROOT / 'data/demo/capabilities.json'
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(capabilities, sort_keys=True), encoding='utf-8')
    await add(c, 'capability_publications', id=ident('demo:capabilities'), release_key='demo-v1',
              schema_version='capability-registry-v1', manifest_uri=manifest.relative_to(ROOT).as_posix(),
              sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(), state='active')
    for domain, cap in capabilities.items():
        await add(c, 'capability_entries', id=ident('demo:cap:' + domain), publication_id=ident('demo:capabilities'),
                  capability=cap, domain_key=domain, status='recommendation_enabled' if domain == 'pc_tower' else 'planned',
                  requirement_schema_ref='requirement-v1', result_schema_ref='build-result-v1', tool_policy_ref='demo-v1')
    raw = (ROOT / 'scripts/m7/assets/sample.png').read_bytes()
    image = ROOT / 'data/media/demo/sample.png'
    image.parent.mkdir(parents=True, exist_ok=True)
    image.write_bytes(raw)
    await add(c, 'media_assets', id=ident('media'), file_key=image.relative_to(ROOT).as_posix(),
              sha256=hashlib.sha256(raw).hexdigest(), mime_type='image/png', width=320, height=240, byte_size=len(raw))
    await load_catalog(c)

    draft = RequirementDraft(budget_minor=800000, usage_weights={'gaming': 1},
        minimum_capacities={'RAM': 32, 'Storage': 1024, 'GPU': 12}).model_dump(mode='json')
    await add(c, 'conversations', id=CHAT, user_id=USER, title=TITLE, focused_task_id=TASK,
              first_message_id=MESSAGE, first_client_message_id='demo-first', title_source_message_id=MESSAGE)
    await add(c, 'messages', id=MESSAGE, user_id=USER, conversation_id=CHAT, sequence=1, role='user',
              body={'text': '预算 8000 元，配一台游戏主机，至少 32GB 内存、1TB 固态和 12GB 显存。'},
              body_schema_version='message-v1', client_message_id='demo-first')
    await add(c, 'requirements', id=REQ, user_id=USER, conversation_id=CHAT, task_id=TASK, current_revision_id=REV)
    await add(c, 'requirement_revisions', id=REV, user_id=USER, requirement_id=REQ, task_id=TASK,
              revision_number=1, source_message_id=MESSAGE, capability='pc_diy', pricing_mode='reference',
              budget_minor=draft['budget_minor'], payload=draft, payload_schema_version='requirement-v1',
              input_hash=canonical_hash(draft))
    await add(c, 'conversation_tasks', id=TASK, user_id=USER, conversation_id=CHAT, task_key='demo-pc',
              title=TITLE, domain_key='pc_tower', capability='pc_diy', task_kind='new_build',
              requirement_id=REQ, source_message_id=MESSAGE, state='ready')
    await add(c, 'builds', id=BUILD, user_id=USER, conversation_id=CHAT, requirement_id=REQ, task_id=TASK, title=TITLE)


async def seed():
    engine = create_async_engine(demo_url(load_settings(env_file=None)))
    tables = metadata.tables
    try:
        async with engine.begin() as c:
            await c.execute(sa.text("SELECT pg_advisory_xact_lock(hashtextextended('oria-demo-v1',0))"))
            if not await c.scalar(sa.select(tables['users'].c.id).where(tables['users'].c.id == USER)):
                if await c.scalar(sa.select(tables['users'].c.id).limit(1)):
                    raise RuntimeError('Refusing to seed an unrelated database')
                await install(c)
            await load_solver_policy(c)
            # A deleted or edited example belongs to the user. Never recreate it on restart.
            b = tables['builds']
            pending = await c.scalar(sa.select(b.c.id).where(b.c.id == BUILD, b.c.current_version_id.is_(None)))
        scheduler = SchedulerRuntime(engine, environment='integration')
        for pool in ('chat_interactive', 'background', 'data'):
            await scheduler.configure_pool(pool, ident('demo:runtime_governance'))
        if pending:
            writes = PostgresOptimizerWrites(engine)
            writes.runs.scheduler = scheduler
            optimizer = BuildOptimizerService(PostgresBuildCandidates(engine), writes)
            result = await optimizer.execute(USER, BUILD, {'expected_requirement_revision_id': REV}, 'demo-first-build')
            if not result.get('version_id'):
                raise RuntimeError('Could not generate the local example configuration')
            async with engine.begin() as c:
                await add(c, 'messages', id=ident('demo:answer'), user_id=USER, conversation_id=CHAT,
                          sequence=2, role='assistant', body_schema_version='message-v1',
                          body={'text': '这是安装时由本地求解器生成的示例。配件和价格均为模拟数据。'
                                '打开配置可查看配件和兼容性说明。想开始自己的对话，请在模型管理中添加模型。'})
        print('Local demo ready. No model calls were made by setup.')
    finally:
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(seed())

"""Idempotent fixtures for the *isolated* M7 deployment; never import real users.

Fixtures are named integration samples. Prices, parts and reference text are not
vendor observations, approved compatibility facts, benchmark results or model output.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import shutil
from uuid import NAMESPACE_URL, uuid5

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import load_settings
from app.domain.state_contracts import RequirementDraft, canonical_hash
from app.infrastructure.db.schema import metadata
from app.infrastructure.persistence.fair_scheduler import SchedulerRuntime
from app.application.agents.expert_runtime import publish_builtin_profiles

ROOT = Path(__file__).resolve().parents[2]
PREFIX = 'oria:m7:integration-fixture-v1:'
NOW = datetime(2026, 11, 5, 0, 0, tzinfo=timezone.utc)


def ident(key):
    return uuid5(NAMESPACE_URL, PREFIX + key)


def guard(settings):
    url = make_url(settings.database_url.get_secret_value())
    if settings.runtime_environment != 'integration' or url.database != 'oria_integration' or url.host != 'postgres':
        raise RuntimeError('Fixtures require isolated integration environment and service-DNS database')
    if settings.worker_model_calls_enabled or settings.agent_allow_model_calls or settings.routing_allow_model_calls or settings.retrieval_allow_model_calls:
        raise RuntimeError('Fixture initialization refuses model-enabled deployment')
    return url


async def add(c, table_name, **values):
    await c.execute(insert(metadata.tables[table_name]).values(**values).on_conflict_do_nothing())


PARTS = [
    ('CPU', 'cpu_specs', '集成样本 AM5 六核处理器', 129900, {'socket': 'AM5', 'cores': 6, 'threads': 12, 'memory_types': ['DDR5'], 'has_igpu': True, 'tdp_w': 65}),
    ('GPU', 'gpu_specs', '集成样本 独立显卡 12GB', 269900, {'chipset': 'Integration GPU', 'vram_gb': 12, 'length_mm': 240, 'tdp_w': 160}),
    ('Motherboard', 'motherboard_specs', '集成样本 AM5 DDR5 主板', 89900, {'socket': 'AM5', 'ram_type': 'DDR5', 'ram_slots': 4, 'form_factor': 'mATX', 'max_memory_gb': 128}),
    ('RAM', 'ram_specs', '集成样本 DDR5 32GB 套装', 54900, {'ram_type': 'DDR5', 'total_capacity_gb': 32, 'module_count': 2, 'module_capacity_gb': 16, 'form_factor': 'DIMM'}),
    ('Storage', 'storage_specs', '集成样本 NVMe SSD 1TB', 49900, {'capacity_gb': 1024, 'storage_type': 'SSD', 'form_factor': 'M.2', 'interface': 'PCIe', 'nvme': True}),
    ('PSU', 'psu_specs', '集成样本 ATX 650W 电源', 39900, {'wattage_w': 650, 'form_factor': 'ATX', 'length_mm': 150}),
    ('PCCase', 'case_specs', '集成样本 紧凑机箱', 29900, {'supported_board_forms': ['ATX', 'mATX'], 'supported_psu_forms': ['ATX'], 'max_gpu_length_mm': 330, 'max_cooler_height_mm': 165}),
    ('CPUCooler', 'cooler_specs', '集成样本 AM5 风冷散热器', 14900, {'sockets': ['AM5'], 'height_mm': 150}),
]


async def seed():
    settings = load_settings(env_file=None)
    url = guard(settings)
    engine = create_async_engine(url)
    t = metadata.tables
    uid, cid, mid, qid, rid, tid, bid = [ident(k) for k in ['user', 'conversation', 'message', 'requirement', 'revision', 'task', 'build']]
    policy_id = ident('policy')
    folder = ROOT / 'data/integration/m7'
    folder.mkdir(parents=True, exist_ok=True)
    body = '# M7 集成验收样本\n\n本文件不是厂商资料，不得用于实际购买。\n\n## 安装检查\n请核对主板 BIOS 版本及机箱内显卡安装空间。样本只验证文字、表格及原文定位链路。\n\n|项目|样本值|单位|\n|---|---:|---|\n|机箱显卡限长|330|mm|\n|样本显卡长度|240|mm|\n'
    (folder / 'reference.md').write_text(body, 'utf-8')
    sha = hashlib.sha256(body.encode()).hexdigest()
    media = ROOT / 'data/media/integration'
    media.mkdir(parents=True, exist_ok=True)
    assets = Path(__file__).parent / 'assets'
    media_rows = []
    for key, filename, mime, width, height in (
        ('media', 'sample.png', 'image/png', 320, 240),
        ('media:detail', 'sample-detail.png', 'image/png', 320, 240),
        ('media:archive', 'archived-product-example.jpg', 'image/jpeg', 733, 550),
    ):
        raw = (assets / filename).read_bytes()
        shutil.copyfile(assets / filename, media / filename)
        media_rows.append(dict(id=ident(key), file_key='data/media/integration/' + filename,
            sha256=hashlib.sha256(raw).hexdigest(), mime_type=mime,
            width=width, height=height, byte_size=len(raw)))
    archive = json.loads((assets / 'archived-product-example.json').read_text('utf-8'))
    if media_rows[2]['sha256'] != archive['sha256']:
        raise RuntimeError('Archived integration media differs from its frozen provenance')
    capability = {'pc_tower': 'pc_diy', 'headphones': 'single_device', 'speakers': 'single_device', 'monitor': 'single_device', 'keyboard_custom': 'keyboard_custom'}
    manifest = {'fixture': 'm7-integration-v1', 'model_requests': 0, 'catalog_is_fixture': True, 'evidence_is_vendor_document': False}
    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2)
    (folder / 'manifest.json').write_text(manifest_text, 'utf-8')
    manifest_sha = hashlib.sha256(manifest_text.encode()).hexdigest()
    try:
        async with engine.begin() as c:
            await c.execute(sa.text("SELECT pg_advisory_xact_lock(hashtextextended('oria-m7-integration-seed',0))"))
            grants = (await c.execute(sa.select(sa.func.count()).select_from(t['model_cost_authorizations']))).scalar_one()
            calls = (await c.execute(sa.select(sa.func.count()).select_from(t['model_invocations']))).scalar_one()
            if grants or calls:
                raise RuntimeError('Fixture seed refuses a database with model grants or invocation history')
            await add(c, 'users', id=uid, display_name='Oria 集成测试用户', status='active')
            await add(c, 'users', id=ident('other-user'), display_name='集成隔离对照用户', status='active')
            await add(c, 'auth_identities', id=ident('identity'), user_id=uid, issuer='urn:oria:integration', subject='integration-user')
            await add(c, 'auth_identities', id=ident('other-identity'), user_id=ident('other-user'), issuer='urn:oria:integration', subject='integration-other')
            await add(c, 'conversations', id=ident('other-conversation'), user_id=ident('other-user'), title='另一用户的隔离会话')
            await add(c, 'policy_versions', id=policy_id, policy_kind='runtime_governance', version='m7-integration-v1', content_ref='data/integration/m7/manifest.json', content_sha256=manifest_sha, state='active', activated_at=NOW, approved_by='integration-fixture', validation_report_ref='data/integration/m7/manifest.json')
            await add(c, 'capability_publications', id=ident('capability'), release_key='m7-integration-v1', schema_version='capability-registry-v1', manifest_uri='data/integration/m7/manifest.json', sha256=manifest_sha, state='active')
            for domain, cap in capability.items():
                await add(c, 'capability_entries', id=ident('capability:' + domain), publication_id=ident('capability'), capability=cap, domain_key=domain, status='recommendation_enabled' if domain == 'pc_tower' else 'planned', requirement_schema_ref='requirement-v1', result_schema_ref='build-result-v1', tool_policy_ref='integration-no-models')
            await publish_builtin_profiles(c, metadata, model_profile_ref='integration-no-models', model_profile_sha256=canonical_hash({'model_calls': False}))
            # Upgrade only this seed's old SVG; retain its stable reference and
            # every existing conversation/version. Active SVG is never enabled.
            await c.execute(t['media_assets'].update().where(
                t['media_assets'].c.id == ident('media'),
                t['media_assets'].c.file_key == 'data/media/integration/sample.svg',
                t['media_assets'].c.mime_type == 'image/svg+xml',
            ).values(**{k: v for k, v in media_rows[0].items() if k != 'id'}))
            for media_row in media_rows:
                await add(c, 'media_assets', **media_row)
            for category, spec, title, price, specs in PARTS:
                pid, priceid = ident('product:' + category), ident('price:' + category)
                await add(c, 'products', id=pid, category=category, name=title, model='M7-' + category, default_price_minor=price, default_price_kind='observed_reference', main_image_asset_id=ident('media'))
                await add(c, spec, product_id=pid, **specs)
                await add(c, 'product_reference_prices', id=priceid, product_id=pid, reference_price_minor=price, source='integration_fixture', source_url='integration://m7/fixture', source_name='集成测试参考价（非真实报价）', captured_at=NOW, match_kind='integration_fixture', evidence={'fixture': True})
                if category == 'GPU':
                    await add(c, 'product_reference_prices', id=ident('price:GPU:v2'), product_id=pid, reference_price_minor=price - 10000, source='integration_fixture', source_url='integration://m7/fixture/v2', source_name='集成测试参考价第二快照（非真实报价）', captured_at=NOW + timedelta(minutes=1), match_kind='integration_fixture', evidence={'fixture': True, 'snapshot': 2})
                await add(c, 'product_images', id=ident('image:' + category), product_id=pid, asset_id=ident('media'), role='main', sort_order=1, image_layer='category_generic', source_metadata={'fixture': True, 'description': '集成样本示意图'})
                await add(c, 'product_images', id=ident('detail:' + category), product_id=pid,
                    asset_id=ident('media:detail'), role='detail', sort_order=2,
                    image_layer='category_generic', source_metadata={'fixture': True,
                        'description': '集成验收详情示意图，非型号或购买证据'})
                if category == 'CPU':
                    await add(c, 'product_images', id=ident('archive:' + category), product_id=pid,
                        asset_id=ident('media:archive'), role='detail', sort_order=3,
                        image_layer='category_generic', source_metadata={'fixture': True,
                            'description': '已有本地图片只读副本，仅验收展示，不代表样本型号',
                            'archive_provenance': archive})
            existing = (await c.execute(sa.select(t['conversations'].c.id).where(t['conversations'].c.id == cid))).scalar_one_or_none()
            if existing is None:
                await add(c, 'conversations', id=cid, user_id=uid, title='集成验收主机配置', focused_task_id=tid, first_message_id=mid, first_client_message_id='m7-seed-first', title_source_message_id=mid)
                await add(c, 'messages', id=mid, user_id=uid, conversation_id=cid, sequence=1, role='user', body={'text': '集成验收样本：8000元游戏主机，检查配置、版本、引用和保存功能。'}, body_schema_version='message-v1', client_message_id='m7-seed-first')
                await add(c, 'requirements', id=qid, user_id=uid, conversation_id=cid, task_id=tid, current_revision_id=rid)
                draft = RequirementDraft(budget_minor=800000, usage_weights={'gaming': 1}).model_dump(mode='json')
                await add(c, 'requirement_revisions', id=rid, user_id=uid, requirement_id=qid, task_id=tid, revision_number=1, source_message_id=mid, capability='pc_diy', pricing_mode='reference', budget_minor=800000, payload=draft, payload_schema_version='requirement-v1', input_hash=canonical_hash(draft))
                await add(c, 'conversation_tasks', id=tid, user_id=uid, conversation_id=cid, task_key='m7-seed-pc', title='集成样本主机', domain_key='pc_tower', capability='pc_diy', task_kind='new_build', requirement_id=qid, source_message_id=mid, state='completed')
                await add(c, 'builds', id=bid, user_id=uid, conversation_id=cid, requirement_id=qid, task_id=tid, title='集成样本主机')
                total = sum(row[3] for row in PARTS)
                for version in (1, 2):
                    opid, runid, vid, resultid = [ident(f'{name}:{version}') for name in ['operation', 'run', 'build-version', 'result']]
                    amount = total if version == 1 else total - 10000
                    await add(c, 'operations', id=opid, user_id=uid, operation_type='integration.fixture', input_hash=canonical_hash([version]), input_payload={'fixture': True}, scope_kind='task', conversation_id=cid, task_id=tid, requirement_revision_id=rid)
                    await add(c, 'runs', id=runid, user_id=uid, conversation_id=cid, requirement_revision_id=rid, task_id=tid, operation_id=opid, deadline_at=NOW + timedelta(days=1), phase='completed')
                    summary = {'fixture': True, 'description': '集成验收样本，非模型生成，不用于购买', 'confirmation_items': ['购买前确认主板 BIOS 版本', '购买前核对机箱安装空间']}
                    await add(c, 'build_versions', id=vid, user_id=uid, build_id=bid, version_number=version, parent_build_version_id=ident('build-version:1') if version == 2 else None, requirement_revision_id=rid, operation_id=opid, run_id=runid, result_kind='needs_verification', pricing_mode='reference', new_purchase_total_minor=amount, reference_total_minor=amount, result_summary=summary, result_schema_version='build-result-v1', input_hash=canonical_hash(summary | {'version': version}), data_versions={'fixture': 'm7-integration-v1'})
                    for position, (cat, spec, name, price, specs) in enumerate(PARTS, 1):
                        itemprice = price - 10000 if version == 2 and cat == 'GPU' else price
                        await add(c, 'build_items', id=ident(f'item:{version}:{cat}'), build_version_id=vid, position=position, slot_key=cat, category=cat, product_id=ident('product:' + cat), purchase_quantity=1, purchase_unit='kit' if cat == 'RAM' else 'piece', installed_quantity=2 if cat == 'RAM' else 1, installed_unit='module' if cat == 'RAM' else 'piece', units_per_sales_unit=2 if cat == 'RAM' else 1, acquisition='new', unit_price_minor=itemprice, purchase_cost_minor=itemprice, price_kind='observed_reference', reference_price_id=ident('price:GPU:v2' if version == 2 and cat == 'GPU' else 'price:' + cat), spec_revision=1, fact_snapshot={'product_id': str(ident('product:' + cat)), 'product_name': name, 'specs': specs, 'fixture': True}, snapshot_schema_version='build-item-v1')
                    await add(c, 'build_evaluations', id=ident(f'evaluation:{version}'), build_version_id=vid, evaluation_kind='compatibility', rule_id='integration-installation-reference', rule_version='fixture-v1', status='needs_verification', severity='verification', result={'message': '购买前核对 BIOS 与机箱安装空间；此处为集成原文回查样本'}, schema_version='build-evaluation-v1')
                    await add(c, 'evaluation_evidence', id=ident(f'evaluation-evidence:{version}'), evaluation_id=ident(f'evaluation:{version}'), evidence_id=ident('evidence'))
                    await add(c, 'recommendation_results', id=resultid, user_id=uid, conversation_id=cid, task_id=tid, requirement_revision_id=rid, operation_id=opid, run_id=runid, result_key=f'fixture-v{version}', result_type='pc_build', build_version_id=vid, title='集成样本主机', purchase_total_minor=amount, pricing_mode='reference', completeness='complete', presentation_schema_version='recommendation-presentation-v1')
                    await c.execute(t['runs'].update().where(t['runs'].c.id == runid).values(state='succeeded', finished_at=NOW, result_ref=vid, result_payload={'fixture': True, 'version_id': str(vid)}, next_sequence=3))
                    for seq, kind, payload in [(1, 'run.accepted', {'fixture': True}), (2, 'run.succeeded', {'version_id': str(vid)})]:
                        await add(c, 'run_events', id=ident(f'event:{version}:{seq}'), run_id=runid, sequence=seq, kind=kind, payload_schema_version='run-event-v1', requirement_revision_id=rid, build_version_id=vid if seq == 2 else None, payload=payload)
                await c.execute(t['builds'].update().where(t['builds'].c.id == bid).values(current_version_id=ident('build-version:2')))
                await c.execute(t['conversation_tasks'].update().where(t['conversation_tasks'].c.id == tid).values(current_result_id=ident('result:2')))
                await add(c, 'messages', id=ident('assistant-message'), user_id=uid, conversation_id=cid, sequence=2, role='assistant', body={'text': '已载入两份集成验收配置样本，可检查版本比较、收藏和引用回查。样本价格和原文不作为真实购买依据。'}, body_schema_version='message-v1')
            await add(c, 'evidence_records', id=ident('evidence'), source_kind='integration_fixture', source_url='integration://m7/reference', content_ref='data/integration/m7/reference.md', content_sha256=sha, source_title='M7 集成验收原文样本（非厂商资料）', source_version='fixture-v1', captured_at=NOW, status='verified', schema_version='evidence-v1', locator={'section': '安装检查', 'table_rows': [1, 2]})
            await add(c, 'knowledge_documents', id=ident('document'), document_key='m7-integration-reference', version='fixture-v1', title='M7 集成原文样本（非厂商资料）', evidence_id=ident('evidence'), content_sha256=sha, document_kind='text', status='published', primary_language='zh-Hans', languages_present=['zh-Hans'], language_method='fixture', language_review_status='reviewed', body_status='body_present')
            # Upgrade only this unchanged sample's former body-status spelling.
            await c.execute(t['knowledge_documents'].update().where(
                t['knowledge_documents'].c.id == ident('document'),
                t['knowledge_documents'].c.document_key == 'm7-integration-reference',
                t['knowledge_documents'].c.content_sha256 == sha,
                t['knowledge_documents'].c.body_status == 'valid',
            ).values(body_status='body_present'))
            await add(c, 'knowledge_chunks', id=ident('chunk'), document_id=ident('document'), chunk_key='m7-installation-reference', chunk_index=0, section_path='安装检查', content=body, content_sha256=sha, locator={'section': '安装检查', 'table_rows': [1, 2]}, chunker_version='fixture-v1', language_tag='zh-Hans', languages_present=['zh-Hans'], language_method='fixture', language_review_status='reviewed', embedding_text=body, embedding_text_sha256=sha, representation_kind='table_with_context', dedup_evidence_id='m7-integration-reference', eligible_for_online=True)
        scheduler = SchedulerRuntime(engine, environment='integration')
        for pool in ('chat_interactive', 'background', 'data'):
            await scheduler.configure_pool(pool, policy_id)
        print(json.dumps({'seed': 'm7-integration-v1', 'conversation_id': str(cid), 'user_id': str(uid), 'result_id': str(ident('result:2')), 'evidence_id': str(ident('evidence')), 'model_calls': 0}, ensure_ascii=False))
    finally:
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(seed())

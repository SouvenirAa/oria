"""Read one authenticated requirement and catalog/fact snapshot; never write facts."""
from contextlib import asynccontextmanager
from collections import Counter
from uuid import UUID
import sqlalchemy as sa

from app.domain.hardware_checks import InstalledPart, CheckContext
from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.db import schema as s
from app.infrastructure.persistence.user_state import owned


class PostgresHardwareReads:
    def __init__(self, engine): self.engine = engine

    @asynccontextmanager
    async def context(self, uid, requirement_id, request):
        async with self.engine.connect() as raw:
            c = await raw.execution_options(isolation_level='REPEATABLE READ')
            async with c.begin():
                await c.execute(sa.text('SET TRANSACTION READ ONLY'))
                await c.execute(sa.text("SET LOCAL statement_timeout='15000ms'"))
                req = await owned(c, 'requirements', uid, requirement_id)
                if req['current_revision_id'] != request.expected_requirement_revision_id:
                    raise StateError('VERSION_CONFLICT', '需求已经更新，请使用当前版本', 409)
                rev = await owned(c, 'requirement_revisions', uid, req['current_revision_id'])
                payload = rev['payload']
                ids = {i.product_id for i in request.items}
                products = {r['id']: dict(r) for r in (await c.execute(sa.select(s.products).where(s.products.c.id.in_(ids)))).mappings()}
                if set(products) != ids or any(p['status'] != 'catalogued' for p in products.values()):
                    raise StateError('PRODUCT_NOT_FOUND', '装配中存在不可用商品', 404)
                single = {'CPU', 'Motherboard', 'GPU', 'PSU', 'PCCase', 'CPUCooler'}
                counts = Counter()
                for item in request.items: counts[products[item.product_id]['category']] += item.installed_quantity
                if any(counts[k] > 1 for k in single):
                    raise StateError('INVALID_ASSEMBLY', '首版单机装配的核心角色不能重复安装', 422)
                specs = {}
                for category in {p['category'] for p in products.values()}:
                    table = s.SPEC_TABLES[category]
                    specs.update({r['product_id']: dict(r) for r in (await c.execute(sa.select(table).where(table.c.product_id.in_(ids)))).mappings()})
                required_locks = {UUID(x) for x in payload.get('locked_items', [])}
                required_locks |= {UUID(x['product_id']) for x in payload.get('owned_items', []) if x.get('locked')}
                if not required_locks <= ids:
                    raise StateError('LOCKED_ITEM_MISSING', '装配不能遗漏锁定配件', 422)
                owned_quantities = Counter()
                for item in request.items:
                    if item.acquisition == 'owned': owned_quantities[item.product_id] += item.installed_quantity
                available = {UUID(x['product_id']): x for x in payload.get('owned_items', []) if x.get('acquisition', 'owned') == 'owned'}
                for pid, count in owned_quantities.items():
                    factor = (specs.get(pid, {}).get('module_count') if products[pid]['category'] == 'RAM' else
                              specs.get(pid, {}).get('pack_count') if products[pid]['category'] == 'CaseFan' else 1)
                    if pid not in available or factor is None or count > available[pid]['quantity'] * factor:
                        raise StateError('OWNED_QUANTITY_INVALID', '已有件身份或装配数量不符合当前需求', 422)
                manufacturers = {r['id']:r['name'] for r in (await c.execute(sa.select(s.manufacturers))).mappings()}
                parts = tuple(InstalledPart(i.instance_id, i.product_id, products[i.product_id]['category'],
                    products[i.product_id]['name'], specs.get(i.product_id, {}), i.installed_quantity,
                    i.acquisition, i.product_id in required_locks or i.locked, i.slot_key,
                    manufacturer_name=manufacturers.get(products[i.product_id]['manufacturer_id'])) for i in request.items)
                from app.infrastructure.persistence.hardware_facts import load_facts
                facts = await load_facts(c, list(ids))
                versions = {'schema_revision': (await c.execute(sa.text('SELECT version_num FROM alembic_version'))).scalar_one(),
                            'transaction_snapshot': (await c.execute(sa.text('SELECT txid_current_snapshot()::text'))).scalar_one()}
                options=request.options.model_dump()
                options['available_psu_ratings'] = list((await c.execute(sa.select(s.psu_specs.c.wattage_w).where(s.psu_specs.c.wattage_w>0).distinct())).scalars())
                fact_generation = canonical_hash(sorted((str(f.id), f.fact_version, f.evidence.get('content_sha256')) for f in facts))
                yield CheckContext(parts, payload, tuple(facts), fact_generation=fact_generation, options=options,
                    requirement_revision_id=rev['id'], data_versions=versions)

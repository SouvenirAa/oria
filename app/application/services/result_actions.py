"""Direct, owned result mutations with M5's independent finalization.

Manual selection has no model dependency and does not fabricate a user message.
The operation ledger records the actual button input separately from provenance.
"""
from dataclasses import replace
from math import ceil
from uuid import UUID, uuid4
import sqlalchemy as sa
from fastapi.encoders import jsonable_encoder

from app.domain.result_actions import ResultAction, ReplacementCandidates, ReplacementPreview, ReplacementApply
from app.domain.turn_routing import TaskAgentInput, ResultCommandInput
from app.domain.state_contracts import StateError, RequirementDraft, FieldProvenance, BuildDraft, canonical_hash
from app.domain.optimizer_contracts import CandidateSnapshot, Selection
from app.domain.build_finalization import finalize_build
from app.infrastructure.db import schema as s
from app.infrastructure.persistence.user_state import owned, tables, version_read, append_revision_locked, save_build_version
from app.infrastructure.persistence.multitask import _idem, _owned as task_owned, validate_task_budget_on, publish_pc_result_on
from app.infrastructure.persistence.catalog_reads import CatalogReadSession, product_statement
from app.infrastructure.persistence.build_candidates import make_candidate, included_candidates, filter_product, baseline_projection
from app.infrastructure.persistence.hardware_facts import load_facts
from app.infrastructure.persistence.solver_policy import load_solver_policy
from app.application.services.read_projections import project_price


def replacement_selection(candidate, old, installed_quantity=None):
    """Preserve installed resource count unless the user explicitly changes it."""
    n = old['installed_quantity'] if installed_quantity is None else installed_quantity
    factor = candidate.units_per_package
    if type(factor) is not int or factor < 1:
        raise StateError('QUANTITY_UNAVAILABLE', '无法确认销售包数量，请选择规格明确的商品', 422)
    return Selection(candidate.key, ceil(n / factor), n)


def replacement_status(checked, budget):
    total = checked['total_minor']
    excess = max(0, total-budget) if budget is not None else 0
    return ('blocked' if not checked['valid'] else 'over_budget' if excess else 'ready'), excess


class ResultActionsService:
    def __init__(self, turns, optimizer):
        self.turns, self.optimizer = turns, optimizer
        self.engine = turns.engine
        self.catalog = optimizer.writes.catalog

    async def context(self, c, uid, tid, data, *, lock=False, replay=False):
        task = await task_owned(c, 'conversation_tasks', uid, tid)
        if task['state'] == 'archived' or task['domain_key'] != 'pc_tower':
            raise StateError('CAPABILITY_UNAVAILABLE', '该任务不能修改主机配置', 422)
        result = await task_owned(c, 'recommendation_results', uid, data.result_id)
        req = await owned(c, 'requirements', uid, task['requirement_id'], lock=lock)
        version = await version_read(c, uid, data.expected_build_version_id)
        build = await owned(c, 'builds', uid, version['build_id'], lock=lock)
        if result['task_id'] != tid or result['build_version_id'] != version['id'] or build['requirement_id'] != req['id']:
            raise StateError('INVALID_ARGUMENT', '配置不属于当前任务', 422)
        if not replay and (req['state'] != 'active' or build['state'] != 'active' or
                req['current_revision_id'] != data.expected_requirement_revision_id or
                build['current_version_id'] != version['id']):
            raise StateError('VERSION_CONFLICT', '需求或配置已更新，请刷新后重试')
        revision = await owned(c, 'requirement_revisions', uid, data.expected_requirement_revision_id)
        if revision['requirement_id'] != req['id']:
            raise StateError('INVALID_ARGUMENT', '需求修订不属于当前任务', 422)
        item = next((i for i in version['items'] if i['slot_key'] == data.slot_key), None)
        if item is None: raise StateError('INVALID_ARGUMENT', '配件不属于当前配置', 422)
        return task, req, revision, version, item

    async def action(self, uid, tid, data, key):
        data = ResultAction.model_validate(data)
        if data.operation == 'replace_assistant':
            command = ResultCommandInput(client_message_id=key, operation='replace', **data.model_dump(exclude={'operation'}))
            receipt = None
            try:
                async with self.engine.connect() as c:
                    _, _, rev, version, item = await self.context(c, uid, tid, data)
            except StateError as error:
                if error.code != 'VERSION_CONFLICT':
                    raise
                # The accepted run may already have advanced the current version.
                receipt = await self.turns.execute_result_command(uid, tid, command, key, replay_only=True)
                if receipt is None:
                    raise
                async with self.engine.connect() as c:
                    _, _, rev, version, item = await self.context(c, uid, tid, data, replay=True)
            if item['product_id'] in {UUID(v) for v in rev['payload'].get('locked_items', [])}:
                raise StateError('LOCKED_ITEM_CONFLICT', '请先解锁这件配件再更换', 422)
            if receipt is None:
                receipt = await self.turns.execute_result_command(uid, tid, command, key)
            source = UUID(receipt['source_message_id'])
            result = await self.turns.execute_task(uid, tid, TaskAgentInput(source_message_id=source,
                expected_requirement_revision_id=rev['id'], mode='replace', build_id=version['build_id'],
                    expected_build_version_id=version['id'], replace_slot_keys=[data.slot_key]), key, enqueue=True)
            return jsonable_encoder({'operation':data.operation, 'execution':result})
        async with self.engine.begin() as c:
            task_root = await task_owned(c, 'conversation_tasks', uid, tid)
            async def execute(op):
                task, req, rev, version, item = await self.context(c, uid, tid, data)
                await validate_task_budget_on(c, uid, rev['id'])
                # Group locks precede demand locks, just as in the coordinator.
                task, req, rev, version, item = await self.context(c, uid, tid, data, lock=True)
                draft = RequirementDraft.model_validate(rev['payload'])
                locks = list(draft.locked_items)
                if data.operation == 'lock' and item['product_id'] not in locks: locks.append(item['product_id'])
                if data.operation == 'unlock': locks = [p for p in locks if p != item['product_id']]
                inventory = [v.model_copy(update={'locked':False}) if data.operation == 'unlock' and v.product_id == item['product_id'] else v for v in draft.owned_items]
                provenance = dict(draft.field_provenance)
                for path in ['/locked_items'] + (['/owned_items'] if inventory != draft.owned_items else []):
                    provenance[path] = FieldProvenance(source_kind='explicit_user',
                        reason='authenticated_result_operation:'+str(op))
                updated = draft.model_copy(update={'locked_items':locks, 'owned_items':inventory, 'field_provenance':provenance})
                new = await append_revision_locked(c, uid, req['id'], rev['id'], updated, rev.get('source_message_id'))
                await c.execute(tables()['operations'].update().where(tables()['operations'].c.id == op).values(
                    requirement_revision_id=new['id'], result_ref=new['id']))
                return {'operation':data.operation, 'task_id':tid, 'revision':new,
                    'locked':data.operation == 'lock', 'product_id':item['product_id'], 'new_model_calls':0}
            return await _idem(c, uid, 'result.action', key, {'task_id':str(tid), **data.model_dump(mode='json')}, execute,
                operation_context={'conversation_id':task_root['conversation_id'], 'task_id':tid,
                    'base_build_version_id':data.expected_build_version_id})

    async def candidates(self, uid, tid, data):
        data = ReplacementCandidates.model_validate(data)
        async with self.catalog.snapshot() as session:
            c = session.connection
            task, req, rev, version, old = await self.context(c, uid, tid, data)
            query = product_statement().where(s.products.c.status == 'catalogued', s.products.c.category == old['category'], s.products.c.id != old['product_id'])
            if data.query.strip():
                query = query.where(s.products.c.name.ilike('%'+data.query.strip().replace('%', '\\%').replace('_', '\\_')+'%', escape='\\'))
            count = await c.scalar(sa.select(sa.func.count()).select_from(query.subquery()))
            rows = await session._rows(query.order_by(s.products.c.name, s.products.c.id).offset((data.page-1)*data.page_size).limit(data.page_size))
            bundles = await session.read_products([r['id'] for r in rows])
            products = []
            for b in bundles:
                price = project_price(b, pricing_mode=rev['pricing_mode']).model_dump(mode='json')
                products.append({'id':b.product['id'], 'name':b.product['name'], 'category':b.product['category'],
                    'unit_price_minor':price.get('amount_minor'), 'currency':price.get('currency'), 'price':price,
                    'specs':b.specs, 'image':b.images[0] if b.images else None})
            return jsonable_encoder({'items':products, 'total':count, 'page':data.page, 'page_size':data.page_size})

    async def _preview_on(self, c, uid, tid, data):
        task, req, rev, version, old = await self.context(c, uid, tid, data)
        demand = RequirementDraft.model_validate(rev['payload'])
        if old['product_id'] in set(demand.locked_items) or any(o.product_id == old['product_id'] and o.locked for o in demand.owned_items):
            raise StateError('LOCKED_ITEM_CONFLICT', '请先解锁这件配件再更换', 422)
        if demand.allowed_change_categories and old['category'] not in demand.allowed_change_categories:
            raise StateError('REPLACEMENT_NOT_AUTHORIZED', '本次需求未允许更换这一类配件', 422)
        budget = data.budget_minor if data.budget_minor is not None else demand.budget_minor
        if req.get('budget_group_revision_id') and budget != demand.budget_minor:
            raise StateError('BUDGET_SCOPE_AMBIGUOUS', '该任务属于共同预算，请先调整共同预算分配', 422)
        # A preview reports budget excess instead of discarding the exact choice.
        evaluated_demand = demand.model_copy(update={'budget_minor':None})
        identity_service = self.optimizer.candidates.identity_service
        preferences = (await identity_service.snapshot_preferences(uid, domain_key=task['domain_key'],
            recipient=demand.recipient, exceptions=demand.preference_exceptions,
            usage=[k for k,v in demand.usage_weights.items() if v] or None)) if identity_service is not None else {}
        session = CatalogReadSession(c, self.catalog.dictionary, {}, self.catalog.performance_reviews)
        ids = {i['product_id'] for i in version['items']} | {data.product_id}
        bundles = {b.product['id']:b for b in await session.read_products(list(ids))}
        chosen = bundles.get(data.product_id)
        if chosen is None or chosen.product['category'] != old['category'] or chosen.product.get('status') != 'catalogued':
            raise StateError('INVALID_ARGUMENT', '请选择数据库中同类别的有效配件', 422)
        if data.product_id == old['product_id']:
            raise StateError('INVALID_ARGUMENT', '请选择不同的替代配件', 422)
        reason, missing = filter_product(chosen.product, chosen.specs or {}, demand)
        if reason: raise StateError('HARD_CONSTRAINT_CONFLICT', '该配件不符合本次需求的明确限制', 422, reason=reason)
        candidates, selections = [], []
        for item in version['items']:
            replacing = item['slot_key'] == data.slot_key
            pid = data.product_id if replacing else item['product_id']
            b = bundles.get(pid)
            if b is None: raise StateError('CATALOG_CHANGED', '原配置商品已不可用，请重新生成配置')
            inventory = None if replacing else next((o for o in demand.owned_items if o.product_id == pid and item['acquisition'] == 'owned'), None)
            candidate, error = make_candidate(b, evaluated_demand, owned_item=inventory, missing=missing if replacing else ())
            if candidate is None: raise StateError('PRODUCT_UNAVAILABLE', '商品价格或销售数量不明确，请选择其他商品', 422, reason=error)
            if replacing:
                selection = replacement_selection(candidate, item, data.installed_quantity)
                candidate = replace(candidate, source={**candidate.source, 'slot_key':item['slot_key']})
            else:
                if candidate.spec_revision != item['spec_revision'] or candidate.unit_price_minor != item['unit_price_minor']:
                    raise StateError('CATALOG_CHANGED', '保留配件的规格或价格已变化，请刷新配置后重试')
                selection = Selection(candidate.key, item['purchase_quantity'], item['installed_quantity'])
                candidate = replace(candidate, locked_quantity=item['installed_quantity'],
                    source={**candidate.source, 'baseline_item':baseline_projection(item), 'baseline_slot_key':item['slot_key']})
            candidates.append(candidate); selections.append(selection)
            # Included resources remain source-backed components of their parent.
            for child in included_candidates(candidate):
                prior = next((v for v in item['components'] if v['resource_key'] == child.resource_key), None)
                if prior and prior['installed_quantity']:
                    candidates.append(child); selections.append(Selection(child.key, 0, prior['installed_quantity']))
        if len({v.key for v in candidates}) != len(candidates):
            raise StateError('CAPABILITY_UNAVAILABLE', '该配置同商品跨槽位，暂不支持直接换件', 422)
        facts = tuple(await load_facts(c, list({v.product_id for v in candidates})))
        versions = await load_solver_policy(c)
        versions.update(manual_replacement_policy='result-actions-v1', base_build_version_id=str(version['id']),
            candidate_snapshot_sha256=canonical_hash([(v.key,v.spec_revision,v.specs,v.price,v.source) for v in candidates]),
            rule_fact_generation=canonical_hash(sorted((str(f.id),f.fact_version,f.evidence.get('content_sha256')) for f in facts)))
        snapshot = CandidateSnapshot(evaluated_demand, tuple(candidates), facts, {}, versions, {}, rev['id'], preferences)
        checked = finalize_build(snapshot, tuple(selections))
        status, excess = replacement_status(checked, budget)
        selected = next(v for v in candidates if v.product_id == data.product_id)
        selected_q = next(v for v in selections if v.key == selected.key)
        public = {'status':status, 'total_minor':checked['total_minor'], 'budget_minor':budget, 'over_budget_minor':excess,
            'blocked_message':'所选配件与现有配置或明确需求存在冲突，请选择其他配件。' if status == 'blocked' else None,
            'confirmations':checked['public_presentation']['confirmation_section']['items'],
            'violations':checked['violations'], 'checks':checked['checks'],
            'candidate':{'id':selected.product_id, 'name':selected.name, 'category':selected.category,
                'unit_price_minor':selected.unit_price_minor, 'currency':demand.currency,
                'purchase_quantity':selected_q.purchase_quantity, 'installed_quantity':selected_q.installed_quantity,
                'units_per_sales_unit':selected.units_per_package, 'purchase_cost_minor':selected.unit_price_minor*selected_q.purchase_quantity,
                'price':selected.price}, 'previous_total_minor':version['new_purchase_total_minor'], 'new_model_calls':0}
        public['preview_sha256'] = canonical_hash({'request':data.model_dump(mode='json', exclude={'expected_preview_sha256'}),
            'revision_id':str(rev['id']), 'base_version':str(version['id']), 'items':checked['items'],
            'evaluations':checked['evaluations'], 'versions':versions, 'budget':budget, 'preferences':preferences,
            'sources':[(v.key,v.spec_revision,v.specs,v.price,
                v.performance|{'metrics':sorted(v.performance.get('metrics',[]),key=canonical_hash)},v.source)
                for v in candidates],
            'facts':sorted([(str(f.id),f.fact_version,f.value,f.scope,f.evidence) for f in facts],key=lambda f:f[0])})
        return jsonable_encoder(public), (task, req, rev, version, snapshot, tuple(selections), checked)

    async def preview(self, uid, tid, data):
        data = ReplacementPreview.model_validate(data)
        async with self.catalog.snapshot() as session:
            public, _ = await self._preview_on(session.connection, uid, tid, data)
            return public

    async def apply(self, uid, tid, data, key):
        data = ReplacementApply.model_validate(data)
        async with self.engine.begin() as c:
            task_root = await task_owned(c, 'conversation_tasks', uid, tid)
            async def execute(op):
                await validate_task_budget_on(c, uid, data.expected_requirement_revision_id)
                await self.context(c, uid, tid, data, lock=True)
                public, ctx = await self._preview_on(c, uid, tid, data)
                task, req, rev, version, snapshot, selections, checked = ctx
                if public['preview_sha256'] != data.expected_preview_sha256:
                    raise StateError('PREVIEW_CHANGED', '配件或价格已变化，请重新查看预览')
                if public['status'] != 'ready':
                    raise StateError('BUDGET_EXCEEDED' if public['status'] == 'over_budget' else 'HARD_CONSTRAINT_CONFLICT',
                        '所选配件超出预算，请明确调整预算后重试' if public['status'] == 'over_budget' else '该替换存在明确冲突，不能采用', 422)
                if data.budget_minor is not None and data.budget_minor != rev['budget_minor']:
                    demand = RequirementDraft.model_validate(rev['payload'])
                    provenance = dict(demand.field_provenance)
                    provenance['/budget_minor'] = FieldProvenance(source_kind='explicit_user',
                        reason='authenticated_result_operation:'+str(op))
                    demand = demand.model_copy(update={'budget_minor':data.budget_minor, 'field_provenance':provenance})
                    rev = await append_revision_locked(c, uid, req['id'], rev['id'], demand, rev.get('source_message_id'))
                # Re-read selected source identities and independent checks while
                # the demand/build locks are held; old preview is never trusted.
                await self.optimizer.writes._revalidate(c, snapshot, selections)
                if snapshot.preference_snapshot:
                    await self.optimizer.writes.identity_repository.assert_profile_version(uid,
                        snapshot.preference_snapshot['profile_revision'], connection=c)
                await validate_task_budget_on(c, uid, rev['id'], checked['total_minor'])
                run_id = uuid4()
                await c.execute(tables()['operations'].update().where(tables()['operations'].c.id == op).values(
                    requirement_revision_id=rev['id']))
                await c.execute(tables()['runs'].insert().values(**{'id':run_id, 'user_id':uid, 'conversation_id':task['conversation_id'],
                    'requirement_revision_id':rev['id'], 'operation_id':op, 'task_id':tid, 'state':'queued',
                    'phase':'finalizing', 'checkpoint':{'kind':'manual_replacement'},
                    'deadline_at':sa.func.clock_timestamp()+sa.text("interval '1 minute'")}))
                draft = BuildDraft(result_kind=checked['result_kind'], pricing_mode=snapshot.requirement.pricing_mode,
                    currency=snapshot.requirement.currency, new_purchase_total_minor=checked['total_minor'],
                    reference_total_minor=checked['total_minor'] if snapshot.requirement.pricing_mode == 'reference' else None,
                    current_purchase_total_minor=checked['total_minor'] if snapshot.requirement.pricing_mode == 'current_purchase' else None,
                    data_versions=checked['data_versions'], items=checked['items'], evaluations=checked['evaluations'],
                    result_summary=jsonable_encoder({'manual_replacement':data.model_dump(mode='json'),
                        'public_presentation':checked['public_presentation'], 'metrics':checked['metrics'], 'new_model_calls':0}))
                new = await save_build_version(c, uid, version['build_id'], rev['id'], op, run_id, version['id'], draft)
                result = await publish_pc_result_on(c, uid, new)
                await c.execute(tables()['runs'].update().where(tables()['runs'].c.id == run_id).values(state='succeeded',
                    phase='completed', finished_at=sa.func.clock_timestamp(), result_ref=new['id'],
                    result_payload={'action_kind':'manual_replacement','new_model_calls':0}))
                await c.execute(tables()['operations'].update().where(tables()['operations'].c.id == op).values(result_ref=new['id']))
                return {'task_id':tid, 'version_id':new['id'], 'result_id':result['id'], 'revision':rev, 'new_model_calls':0}
            return await _idem(c, uid, 'result.replace.apply', key, {'task_id':str(tid), **data.model_dump(mode='json')}, execute,
                operation_context={'conversation_id':task_root['conversation_id'], 'task_id':tid,
                    'base_build_version_id':data.expected_build_version_id})

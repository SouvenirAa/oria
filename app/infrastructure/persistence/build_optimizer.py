"""M5 fenced atomic version commit, reusing M2 tables and immutable history."""
from uuid import UUID

import sqlalchemy as sa
from fastapi.encoders import jsonable_encoder

from app.application.services.read_projections import project_performance, project_price
from app.domain.optimizer_contracts import Selection
from app.domain.state_contracts import BuildDraft, StateError, canonical_hash
from app.infrastructure.db import schema as s
from app.infrastructure.persistence.catalog_reads import CatalogReadSession, PostgresCatalogReads
from app.infrastructure.persistence.hardware_facts import load_facts
from app.infrastructure.persistence.run_state import RunStateStore, append_event, fenced, safe_payload
from app.infrastructure.persistence.user_state import owned, save_build_version


def _fact_identity(facts):
    return canonical_hash(sorted(((str(f.id), f.fact_version, f.value, f.scope,
        f.evidence.get('content_sha256')) for f in facts), key=lambda x:x[0]))


def _performance_identity(value):
    # A SQL join may return tied auxiliary metrics in a different order. Their
    # identities/content matter; their incidental physical row order does not.
    return canonical_hash(value | {'metrics': sorted(value.get('metrics', []), key=canonical_hash)})


class PostgresOptimizerWrites:
    def __init__(self, engine, identity_repository=None):
        self.engine = engine
        self.runs = RunStateStore(engine)
        self.catalog = PostgresCatalogReads(engine)
        self.identity_repository = identity_repository

    async def accept(self, uid, build_id, request, key):
        async with self.engine.connect() as c:
            build = await owned(c, 'builds', uid, build_id)
            if build['state'] != 'active':
                raise StateError('STATE_CONFLICT', '方案不可修改')
        accepted = await self.runs.accept(uid, build['conversation_id'],
            request.expected_requirement_revision_id,
            'replace' if request.replace_slot_keys else 'generate', key,
            {'m5_request': request.model_dump(mode='json')},
            base_build_version_id=request.expected_build_version_id)
        return accepted, build['requirement_id']

    async def result(self, uid, run_id):
        run = await self.runs.get_run(uid, UUID(str(run_id)))
        return {'run_id': str(run['id']), 'run_state': run['state'],
                'version_id': str(run['result_ref']) if run['result_ref'] else None,
                'result': run['result_payload'], 'error': run['error']}

    async def _revalidate(self, c, snapshot, selections):
        from app.infrastructure.persistence.solver_policy import load_solver_policy
        identity = await load_solver_policy(c)
        if any(snapshot.data_versions.get(k) != v for k, v in identity.items()):
            raise StateError('SOLVER_POLICY_CHANGED', '求解策略已变化，请重新求解')
        chosen = {x.key for x in selections if x.installed_quantity or x.purchase_quantity}
        selected = [x for x in snapshot.candidates if x.key in chosen]
        ids = {x.product_id for x in selected}
        await c.execute(sa.select(s.products.c.id).where(s.products.c.id.in_(ids)).with_for_update(read=True))
        session = CatalogReadSession(c, self.catalog.dictionary, {}, self.catalog.performance_reviews)
        bundles = {b.product['id']: b for b in await session.read_products(list(ids))}
        for candidate in selected:
            b = bundles.get(candidate.product_id)
            if b is None or b.product['spec_revision'] != candidate.spec_revision:
                raise StateError('CATALOG_CHANGED', '所选商品已变化，请重新求解')
            if candidate.acquisition == 'included':
                source = candidate.source
                records = {str(r['id']): r for r in b.sources}
                record = records.get(str(source.get('source_record_id')))
                if not record or record['record_sha256'] != source.get('record_sha256'):
                    raise StateError('CATALOG_CHANGED', '附带部件来源已变化，请重新求解')
                continue
            if canonical_hash(b.specs or {}) != canonical_hash(candidate.specs):
                raise StateError('CATALOG_CHANGED', '规格已变化，请重新求解')
            price = project_price(b, pricing_mode=snapshot.requirement.pricing_mode).model_dump(mode='json')
            if candidate.acquisition == 'new' and canonical_hash(price) != canonical_hash(candidate.price):
                raise StateError('PRICE_CHANGED', '采用价格或采购资格已变化，请重新求解')
            performance = project_performance(b).model_dump(mode='json')
            if _performance_identity(performance) != _performance_identity(candidate.performance):
                fields = [key for key in performance if key != 'metrics' and canonical_hash(performance[key]) != canonical_hash(candidate.performance.get(key))]
                raise StateError('PERFORMANCE_CHANGED', '性能采用记录已变化，请重新求解', product_id=str(candidate.product_id), fields=fields)
        facts = tuple(await load_facts(c, list(ids)))
        before = tuple(f for f in snapshot.facts if f.product_id in ids)
        if _fact_identity(facts) != _fact_identity(before):
            raise StateError('RULE_FACTS_CHANGED', '兼容或功耗证据已变化，请重新求解')
        # Recompute every amount/quantity/condition with the independent path.
        from app.domain.build_finalization import finalize_build
        checked = finalize_build(snapshot, selections)
        if not checked['valid']:
            raise StateError('FINALIZATION_FAILED', '保存前终检未通过')
        return checked

    async def commit(self, uid, run_id, worker, fence, build_id, request, snapshot, result, *, finish_run=True):
        run_id = UUID(str(run_id))
        proposals = result.get('solutions', []) + result.get('conditional_candidates', [])
        async with self.engine.begin() as c:
            run, now = await fenced(c, run_id, worker, fence, uid)
            operation = await owned(c,'operations',uid,run['operation_id'])
            if operation.get('effect_policy','apply_current') not in {'apply_current','save_only'}:
                raise StateError('FORBIDDEN','只读研究不能保存候选配置',403)
            from app.infrastructure.persistence.automation_context import validate_save_only_context_on
            historical = await validate_save_only_context_on(c,uid,run,operation,
                expected_requirement_revision_id=request.expected_requirement_revision_id,
                expected_build_version_id=request.expected_build_version_id)
            from app.infrastructure.persistence.multitask import validate_task_budget_on, publish_pc_result_on
            # Shared-budget coordinator locks group before demand roots. Keep
            # that order here as well, then perform the existing version CAS.
            if historical is None:
                await validate_task_budget_on(c,uid,request.expected_requirement_revision_id)
            # Lock and recheck even a no-candidate result, so stale requirements
            # do not get recorded as the current user's authoritative outcome.
            build = await owned(c, 'builds', uid, build_id)
            req = await owned(c, 'requirements', uid, build['requirement_id'], lock=True)
            build = await owned(c, 'builds', uid, build_id, lock=True)
            if (run['requirement_revision_id'] != request.expected_requirement_revision_id
                    or snapshot.requirement_revision_id != request.expected_requirement_revision_id
                    or historical is None and (req['current_revision_id'] != request.expected_requirement_revision_id
                    or build['current_version_id'] != request.expected_build_version_id)):
                raise StateError('VERSION_CONFLICT', '需求或方案版本已变化')
            if req['state'] != 'active' or build['state'] != 'active':
                raise StateError('STATE_CONFLICT', '需求或方案已停用')
            if getattr(snapshot,'preference_snapshot',None):
                if self.identity_repository is None:
                    raise StateError('DEPENDENCY_UNAVAILABLE','偏好版本校验暂不可用',503)
                await self.identity_repository.assert_profile_version(uid,
                    snapshot.preference_snapshot['profile_revision'],connection=c)
            summary = {'status': result['status'], 'delivery_kind': result['delivery_kind'],
                'has_candidate': result['has_candidate'], 'policy_version': result['policy_version'],
                'scope': result['scope'], 'candidate_count': len(proposals),
                'timing_seconds': result.get('timing_seconds'), 'new_model_calls': 0}
            version_id = None
            if request.expected_solution_sha256 is not None and not proposals and result['status'] != 'failed':
                raise StateError('PREVIEW_CHANGED', '已选配置不再可用，请刷新预览后重新选择')
            if result['status'] == 'failed':
                if not finish_run:
                    raise StateError('SOLVER_FAILED', '求解未完成，请保留当前方案')
                await self.runs._finish(c, run, 'failed', now, payload=safe_payload(summary),
                    error={'code': 'SOLVER_FAILED', 'solver_error': result.get('error_code', 'UNKNOWN')})
                # The failed run is returned after its transaction commits.
                proposals = []
            elif proposals:
                if request.selected_result_index >= len(proposals):
                    raise StateError('RESULT_INDEX_UNAVAILABLE', '本次结果不足以选择指定方案', 422)
                proposal = proposals[request.selected_result_index]
                if request.expected_solution_sha256 is not None and proposal.get('solution_sha256') != request.expected_solution_sha256:
                    raise StateError('PREVIEW_CHANGED', '候选配置已变化，请刷新预览后重新选择')
                summary['solution_sha256'] = proposal.get('solution_sha256')
                selections = tuple(Selection(**v) for v in proposal['selections'])
                checked = await self._revalidate(c, snapshot, selections)
                if checked['total_minor'] != proposal['total_minor'] or checked['result_kind'] != proposal['result_kind']:
                    raise StateError('FINALIZATION_FAILED', '求解结果与终检不一致')
                total = checked['total_minor']
                if historical is None:
                    await validate_task_budget_on(c,uid,request.expected_requirement_revision_id,total=total)
                draft = BuildDraft(result_kind=checked['result_kind'], pricing_mode=snapshot.requirement.pricing_mode,
                    new_purchase_total_minor=total,
                    reference_total_minor=total if snapshot.requirement.pricing_mode == 'reference' else None,
                    current_purchase_total_minor=total if snapshot.requirement.pricing_mode == 'current_purchase' else None,
                    data_versions=checked['data_versions'],
                    result_summary=jsonable_encoder({'optimizer': summary, 'solver_status_metadata': proposal['solver_status_metadata'],
                        'candidate_diagnostics': snapshot.diagnostics, 'power': checked['power'],
                        'metrics': checked['metrics'], 'public_presentation': checked['public_presentation'],
                        'unresolved_constraint_ids': checked['unresolved_constraint_ids']}),
                    items=checked['items'], evaluations=checked['evaluations'])
                version = await save_build_version(c, uid, build_id, request.expected_requirement_revision_id,
                    run['operation_id'], run_id, request.expected_build_version_id, draft)
                version_id = version['id']
                await publish_pc_result_on(c,uid,version)
                await append_event(c, run, 'build.version_committed', {'build_version_id': str(version_id)}, version_id=version_id)
            elif result['status'] != 'failed':
                summary['missing'] = result.get('missing', [])[:40]
                summary['solver_status_metadata'] = result.get('solver_status_metadata', [])[-6:]
            if result['status'] != 'failed' and finish_run:
                await self.runs._finish(c, run, 'succeeded', now, payload=safe_payload(summary), result_ref=version_id)
            if not finish_run:
                # M6 owns this same fenced run. Saving a version does not start
                # an independent solver operation or complete its parent loop.
                return {'run_id': str(run_id), 'run_state': 'running',
                    'version_id': str(version_id) if version_id else None, 'result': summary}
        return await self.result(uid, run_id)

"""M5 deterministic orchestration, without a model or an automatic worker."""
import asyncio
from dataclasses import replace
from time import perf_counter
from uuid import UUID, uuid4

from app.domain.optimizer_contracts import OptimizeRequest, SolverPolicy
from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.retrieval.observability import tracer


class BuildOptimizerService:
    def __init__(self, candidates, writes=None, policy=None):
        self.candidates = candidates
        self.writes = writes
        self.policy = policy or SolverPolicy()

    async def preview(self, uid, requirement_id, request,*,trusted_run_id=None,progress=None):
        request = OptimizeRequest.model_validate(request)
        if request.replace_slot_keys and request.build_id is None:
            raise StateError('INVALID_ARGUMENT', '换件预览需要指定方案ID', 422)
        from app.domain.build_optimizer import BuildOptimizer
        from app.domain.build_finalization import finalize_build
        with tracer().start_as_current_span('oria.optimizer'):
            started = perf_counter()
            extra={'trusted_run_id':trusted_run_id} if trusted_run_id is not None else {}
            if progress is not None:extra['progress']=progress
            async with self.candidates.snapshot(uid, requirement_id, request,**extra) as snapshot:
                # Finish the read transaction before CPU work. The frozen value
                # is checked again against PG in the eventual commit transaction.
                frozen = snapshot
            candidate_seconds = perf_counter() - started
            if frozen.requirement.budget_scope != 'tower':
                raise StateError('BUDGET_SCOPE_UNSUPPORTED', '请先单独明确主机本体预算；外围设备费用尚未纳入当前整机求解', 422)
            policy = replace(self.policy, max_results=request.max_results)
            if progress is not None:await progress('solve','running')
            result = await asyncio.to_thread(BuildOptimizer(policy).solve, frozen,
                verified_only=request.verified_only, finalize=finalize_build)
            if progress is not None:
                await progress('solve','succeeded',counts={'configurations':len(result.get('solutions',[]))
                    +len(result.get('conditional_candidates',[]))})
            for proposal in result.get('solutions', []) + result.get('conditional_candidates', []):
                proposal['solution_sha256'] = canonical_hash({
                    'requirement_revision_id': str(frozen.requirement_revision_id),
                    'candidate_snapshot': frozen.data_versions.get('candidate_snapshot_sha256'),
                    'fact_generation': frozen.data_versions.get('rule_fact_generation'),
                    'policy': frozen.data_versions.get('solver_policy_sha256'),
                    'installation_options': frozen.options,
                    'result_kind': proposal.get('result_kind'),
                    'unresolved_constraints': proposal.get('unresolved_constraint_ids', []),
                    'selections': sorted(proposal['selections'], key=lambda v:v['key'])})
            result['timing_breakdown'] = {'candidate_snapshot_seconds': candidate_seconds,
                'optimizer_seconds': perf_counter()-started-candidate_seconds}
            return result, frozen

    async def execute(self, uid, build_id, request, key):
        if self.writes is None:
            raise StateError('CAPABILITY_UNAVAILABLE', '方案保存服务不可用', 503)
        request = OptimizeRequest.model_validate(request)
        if request.build_id is not None and request.build_id != build_id:
            raise StateError('INVALID_ARGUMENT', '方案ID与请求不一致', 422)
        request = request.model_copy(update={'build_id': build_id})
        accepted, requirement_id = await self.writes.accept(uid, build_id, request, key)
        run_id = UUID(str(accepted['run_id']))
        worker = 'm5-direct-' + str(uuid4())
        claimed = await self.writes.runs.claim(run_id, worker, lease_seconds=60)
        if claimed is None:
            return await self.writes.result(uid, run_id)
        fence = claimed['fencing_token']
        try:
            result, snapshot = await self.preview(uid, requirement_id, request)
            return await self.writes.commit(uid, run_id, worker, fence, build_id, request, snapshot, result)
        except asyncio.CancelledError:
            await asyncio.shield(self.writes.runs.cancel(uid, run_id))
            raise
        except Exception:
            try:
                await self.writes.runs.fail(uid, run_id, worker, fence, 'CONTRACT_REJECTED')
            except StateError:
                pass  # Cancellation/lost fencing already removes commit eligibility.
            raise

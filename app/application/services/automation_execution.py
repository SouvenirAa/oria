"""Transaction-only automation run admission and terminal report callback.

This module never starts a worker, creates a human message, or calls a model.
"""
from uuid import UUID,uuid4
import sqlalchemy as sa

from app.domain.agent_contracts import AutomationAgentRequest
from app.domain.state_contracts import StateError,canonical_hash
from app.infrastructure.persistence.run_state import owned,one,db_now,append_event,outbox
from app.domain.personal_capabilities import AutomationContent,scheduled_slots
from app.infrastructure.trace_context import new_run_checkpoint


class AutomationRunFactory:
    def __init__(self,scheduler,metadata=None):
        if metadata is None:
            from app.infrastructure.db.schema import metadata
        self.scheduler,self.t=scheduler,metadata.tables

    async def prepare_input_on(self,c,trusted):
        """Read-only preparation before insertion of immutable operation input."""
        uid=trusted['owner_user_id'];revision=await owned(c,self.t['requirement_revisions'],trusted['requirement_revision_id'],uid)
        requirement=await owned(c,self.t['requirements'],revision['requirement_id'],uid)
        if requirement['conversation_id']!=trusted['conversation_id'] or requirement.get('task_id')!=trusted['task_id']:
            raise StateError('AUTOMATION_TARGET_INVALID','自动运行的任务与需求不一致',422)
        baseline=trusted['base_build_version_id'];new_root=False
        if baseline:
            version=await owned(c,self.t['build_versions'],baseline,uid)
            build=await owned(c,self.t['builds'],version['build_id'],uid)
        else:
            t=self.t['builds'];build=await one(c,sa.select(t).where(t.c.user_id==uid,t.c.conversation_id==trusted['conversation_id'],
                t.c.requirement_id==requirement['id'],t.c.state=='active').order_by(t.c.created_at,t.c.id).limit(1))
            if build is None:build={'id':uuid4(),'requirement_id':requirement['id'],'conversation_id':trusted['conversation_id']};new_root=True
        if build['requirement_id']!=requirement['id'] or build['conversation_id']!=trusted['conversation_id']:
            raise StateError('AUTOMATION_TARGET_INVALID','基线配置不属于此任务',422)
        request=AutomationAgentRequest(requirement_id=requirement['id'],expected_requirement_revision_id=revision['id'],
            build_id=build['id'],expected_build_version_id=baseline,mode='generate',source_occurrence_id=trusted['occurrence_id'],
            consent_event_id=trusted['consent_event_id'])
        return {'agent_request':request.model_dump(mode='json'),'automation_build_target':{'build_id':str(build['id']),'new_root':new_root}}

    async def __call__(self,c,trusted):
        if self.scheduler is None:raise StateError('POOL_UNCONFIGURED','后台执行池尚未配置',503)
        if trusted.get('actor_type')!='automation' or trusted.get('effect_policy')!='save_only':
            raise StateError('AUTOMATION_ACTOR_INVALID','自动运行身份无效',403)
        uid=trusted['owner_user_id'];operation=await owned(c,self.t['operations'],trusted['operation_id'],uid)
        raw=operation['input_payload'];request=AutomationAgentRequest.model_validate(raw.get('agent_request'))
        if operation.get('actor_type')!='automation' or operation.get('actor_ref')!=trusted['definition_id'] or operation.get('effect_policy')!='save_only' or operation['state']!='accepted':
            raise StateError('AUTOMATION_ACTOR_INVALID','操作不是此计划已受理的执行',403)
        occurrence=await owned(c,self.t['automation_occurrences'],trusted['occurrence_id'],uid)
        if occurrence['operation_id']!=operation['id'] or occurrence['definition_id']!=trusted['definition_id'] or occurrence['consent_event_id']!=request.consent_event_id or request.source_occurrence_id!=occurrence['id']:
            raise StateError('AUTOMATION_CONTEXT_INVALID','运行来源与批准记录不一致',403)
        # Definition/consent were locked by accept_due. Acquire pool/owner BEFORE
        # requirement/build roots; a full queue aborts the complete outer tx.
        pool=await self.scheduler.check_capacity_on(c,uid,'background')
        requirement=await owned(c,self.t['requirements'],request.requirement_id,uid,lock=True)
        revision=await owned(c,self.t['requirement_revisions'],request.expected_requirement_revision_id,uid)
        if requirement['state']!='active' or requirement['conversation_id']!=trusted['conversation_id'] or requirement.get('task_id')!=trusted['task_id'] or revision['requirement_id']!=requirement['id']:
            raise StateError('AUTOMATION_TARGET_INVALID','准确需求已不可用')
        target=raw['automation_build_target']
        if target.get('new_root'):
            await c.execute(self.t['builds'].insert().values(id=request.build_id,user_id=uid,conversation_id=trusted['conversation_id'],
                task_id=trusted['task_id'],requirement_id=requirement['id'],title='自动检查候选',state='active'))
        build=await owned(c,self.t['builds'],request.build_id,uid,lock=True)
        if build['state']!='active' or build['requirement_id']!=requirement['id'] or build['conversation_id']!=trusted['conversation_id']:
            raise StateError('AUTOMATION_TARGET_INVALID','候选方案目标已不可用')
        if request.expected_build_version_id:
            base=await owned(c,self.t['build_versions'],request.expected_build_version_id,uid)
            if base['build_id']!=build['id']:raise StateError('AUTOMATION_TARGET_INVALID','基线版本属于其他方案')
        now=await db_now(c)
        if trusted['deadline_at']<=now or trusted['deadline_at']>occurrence['deadline_at']:
            raise StateError('RUN_DEADLINE_EXCEEDED','自动运行原期限无效')
        runid=uuid4();values={'id':runid,'user_id':uid,'conversation_id':trusted['conversation_id'],'task_id':trusted['task_id'],
            'requirement_revision_id':revision['id'],'operation_id':operation['id'],'state':'queued','phase':'understanding',
            'checkpoint':new_run_checkpoint(),'checkpoint_schema_version':'oria.checkpoint.v1','deadline_at':trusted['deadline_at']}
        for key,value in {'actor_type':'automation','actor_ref':trusted['definition_id'],'effect_policy':'save_only',
                          'root_run_id':runid,'run_kind':'coordinator'}.items():
            if key in self.t['runs'].c:values[key]=value
        run=await one(c,self.t['runs'].insert().values(**values).returning(self.t['runs']))
        await self.scheduler.admit_on(c,runid,'background','heavy',pool=pool)
        await append_event(c,run,'run.accepted',{'operation_id':str(operation['id']),'run_id':str(runid),'actor_type':'automation','effect_policy':'save_only'})
        await outbox(c,'run.ready',runid,{'run_id':str(runid)})
        return {'operation_id':operation['id'],'run_id':runid}


def make_automation_run_factory(scheduler,metadata=None):
    return AutomationRunFactory(scheduler,metadata)


async def finish_automation_run(personal_service,run_id):
    """Call after authoritative M6 run completion; no active-result adoption."""
    repo=personal_service.repository
    async with repo.engine.connect() as c:
        run=await repo.row(c,'runs',run_id);t=repo.t['automation_occurrences']
        occurrence=await one(c,sa.select(t).where(t.c.run_id==run_id,t.c.user_id==run['user_id']))
        if occurrence is None:return None
        if occurrence['state'] not in ('queued','running'):
            if occurrence['report_id']:return await repo.row(c,'automation_reports',occurrence['report_id'])
            return None
        cancelled=run['state']=='cancelled'
        if cancelled:
            kind=summary=candidate=None
        elif run['state'] not in ('succeeded','failed'):raise StateError('RUN_NOT_TERMINAL','运行尚未结束')
        revision=await repo.row(c,'automation_revisions',occurrence['revision_id'])
        if cancelled:pass
        elif revision['intent_kind']=='price_watch':
            # A real adapter must use finish_price_watch with its actual quote.
            # Generic model prose is never accepted as a current quotation.
            kind,summary,candidate='blocked','尚未取得可核对的新报价，请确认来源后重新启用。',None
        elif run['state']=='failed':kind,summary,candidate='failed','本次检查未完成，请查看失败原因后重试。',None
        else:
            candidate=run.get('result_ref');baseline=occurrence['input_manifest']['target'].get('base_build_version_id')
            different=bool(candidate)
            if candidate and baseline:
                fields=('slot_key','product_id','purchase_quantity','installed_quantity','acquisition','unit_price_minor','units_per_sales_unit')
                items=repo.t['build_items']
                async def projection(version_id):
                    return [dict(x) for x in (await c.execute(sa.select(*[items.c[x] for x in fields]).where(items.c.build_version_id==version_id).order_by(items.c.position))).mappings()]
                different=canonical_hash(await projection(candidate))!=canonical_hash(await projection(UUID(baseline)))
            if candidate is None:
                kind='blocked';summary='本次检查没有形成可对照的新候选，请查看结果后重试。'
            else:
                kind='changed' if different else 'no_change'
                summary='已完成检查，新候选保存在报告中。' if different else '已完成检查，当前候选清单没有变化。'
    if cancelled:
        async with repo.engine.begin() as c:
            root=await repo.row(c,'automation_definitions',occurrence['definition_id'],lock=True)
            current=await repo.row(c,'automation_occurrences',occurrence['id'],lock=True)
            actual=await repo.row(c,'runs',run_id)
            if actual['state']!='cancelled':raise StateError('RUN_NOT_TERMINAL','运行取消状态不一致')
            if current['state'] in ('queued','running'):
                now=await repo.now(c)
                await c.execute(repo.t['automation_occurrences'].update().where(repo.t['automation_occurrences'].c.id==current['id']).values(
                    state='cancelled',reason_code='run_cancelled',finished_at=now))
                if root['active_occurrence_id']==current['id']:
                    content=AutomationContent.model_validate(revision['payload']);future=scheduled_slots(content.schedule,now,limit=1)
                    state=root['state'] if future else 'completed'
                    await c.execute(repo.t['automation_definitions'].update().where(repo.t['automation_definitions'].c.id==root['id']).values(
                        active_occurrence_id=None,state=state,next_scheduled_for_at=future[0] if future and state=='enabled' else None,row_version=root['row_version']+1))
        return None
    try:
        return await repo.finish_automation(occurrence['id'],run_id=run_id,result_kind=kind,summary=summary,
            payload={'run_id':str(run_id),'effect_policy':'save_only','candidate_available':bool(candidate)},candidate_build_version_id=candidate)
    except StateError as exc:
        if exc.code in ('AUTOMATION_STALE','AUTOMATION_TERMINAL'):return None
        raise

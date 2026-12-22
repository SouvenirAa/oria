"""Durable M6 execution boundary; SQL is injectable for offline contract tests."""
from uuid import UUID, uuid4
from datetime import timedelta

import sqlalchemy as sa

from app.domain.agent_contracts import AgentContext, AgentStop, AgentTurnRequest, AutomationAgentRequest, ToolError, ToolResult
from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.persistence.run_state import (RunStateStore, tables, owned, one,
    fenced, db_now, safe_payload)
from app.infrastructure.react.history import CHECKPOINT_KEY, SCHEMA_VERSION
from app.infrastructure.trace_context import attempt_checkpoint, preserve_trace, public_checkpoint


def _checkpoint(state):
    return safe_payload({'phase':state.phase,'tool_calls':state.tool_calls,
        'main_calls':state.main_calls,'total_calls':state.total_calls,
        'progress_generation':state.progress_generation,
        'observed_ids':sorted(state.observed_ids),'evidence_ids':sorted(state.evidence_ids),
        'data':state.data})


def runtime_permissions(actor_type, effect_policy, run_kind='coordinator'):
    permissions = set(AgentContext.__dataclass_fields__['permissions'].default)
    if effect_policy == 'control_only' or run_kind == 'expert':
        return frozenset(permissions & {'catalog:read', 'knowledge:read', 'build:read'})
    if actor_type == 'automation':
        permissions -= {'requirement:write', 'preference:write', 'skill:write'}
    return frozenset(permissions)


class PostgresAgentStore:
    def __init__(self, engine, *, side_effect_tools=(), identity_service=None, scheduler=None, personal_service=None):
        self.engine=engine;self.runs=RunStateStore(engine,scheduler=scheduler)
        self.side_effect_tools=frozenset(side_effect_tools)
        self.identity_service=identity_service
        self.personal_service=personal_service

    def set_registry(self, registry):
        self.side_effect_tools=frozenset(d.name for d in registry if d.side_effect)

    async def _accepted(self,c,uid,key,fingerprint):
        t=tables()['idempotency_records']
        old=await one(c,sa.select(t).where(t.c.user_id==uid,t.c.operation_type=='agent',
            t.c.idempotency_key==key).with_for_update())
        if old:
            if old['input_hash']!=fingerprint:raise StateError('IDEMPOTENCY_CONFLICT','幂等键对应不同输入')
            if old['response_body'] is None:raise StateError('DATA_INCONSISTENCY','已接受请求缺少响应')
            return old['response_body']
        return None

    async def accept(self, uid, cid, request, key, *, deadline_seconds=90):
        request=AgentTurnRequest.model_validate(request)
        if not isinstance(key,str) or not 1<=len(key)<=128:
            raise StateError('INVALID_ARGUMENT','幂等键长度无效',422)
        request_payload=request.model_dump(mode='json')
        if not request.selected_methods:request_payload.pop('selected_methods',None)
        payload={'agent_request':request_payload}
        fingerprint=canonical_hash({'conversation_id':str(cid),'request':payload})
        t=tables()
        async with self.engine.begin() as c:
            replay=await self._accepted(c,uid,key,fingerprint)
            if replay is not None:return replay
            try:
                admission_pool=await self.runs.scheduler.check_capacity_on(c,uid) if self.runs.scheduler is not None else None
            except StateError as exc:
                if exc.code in {'QUEUE_FULL','POOL_DRAINING'}:
                    replay=await self._accepted(c,uid,key,fingerprint)
                    if replay is not None:return replay
                raise
            # Routing applies conversation -> requirement locks as well. Keep
            # that order when cancellation fencing later rechecks the source.
            conversation=await owned(c,t['conversations'],cid,uid,lock=True)
            message=await owned(c,t['messages'],request.source_message_id,uid)
            from app.infrastructure.persistence.multitask import validate_task_budget_on
            await validate_task_budget_on(c,uid,request.expected_requirement_revision_id)
            requirement=await owned(c,t['requirements'],request.requirement_id,uid,lock=True)
            # The first lookup cannot lock an absent key. Another transaction
            # may accept it while this request waits for the requirement lock.
            replay=await self._accepted(c,uid,key,fingerprint)
            if replay is not None:return replay
            revision=await owned(c,t['requirement_revisions'],request.expected_requirement_revision_id,uid)
            if (conversation['state']!='active' or message['role']!='user' or message['redacted_at'] is not None
                    or message['conversation_id']!=cid or requirement['conversation_id']!=cid
                    or requirement['state']!='active' or requirement['current_revision_id']!=revision['id']
                    or revision['requirement_id']!=request.requirement_id):
                raise StateError('VERSION_CONFLICT','来源消息或当前需求不适用于本次运行')
            if request.build_id:
                build=await owned(c,t['builds'],request.build_id,uid)
                if (build['conversation_id']!=cid or build['requirement_id']!=request.requirement_id
                        or build['state']!='active' or build['current_version_id']!=request.expected_build_version_id):
                    raise StateError('VERSION_CONFLICT','方案与需求图或当前版本不一致')
            if (request.mode=='generate' and request.expected_build_version_id is not None
                    and revision['supersedes_id'] is not None and revision['source_message_id']==message['id']):
                payload['requirement_handoff']=True
            if requirement.get('task_id') is not None:
                turn=(await c.execute(sa.text('''SELECT d.id,d.proposal->>'chat_model_id' AS chat_model_id FROM routing_decisions d
                    JOIN message_task_links l ON l.routing_decision_id=d.id
                    WHERE d.user_id=:uid AND d.conversation_id=:cid AND d.source_message_id=:mid
                    AND l.task_id=:tid AND d.state='applied' ORDER BY d.created_at DESC LIMIT 1'''),
                    {'uid':uid,'cid':cid,'mid':request.source_message_id,'tid':requirement['task_id']})).mappings().first()
                if turn:
                    payload['parent_turn_id']=str(turn['id'])
                    if turn['chat_model_id']:payload['chat_model_id']=turn['chat_model_id']
            if 'chat_model_id' not in payload and conversation.get('chat_model_id'):
                payload['chat_model_id']=conversation['chat_model_id']
            accepted=await self.runs.accept_locked(c,uid,cid,revision['id'],'agent',key,
                fingerprint,payload,request.expected_build_version_id,admission_pool=admission_pool,
                deadline_at=(await db_now(c))+timedelta(seconds=deadline_seconds))
            if request.selected_methods:
                if self.personal_service is None:raise StateError('DEPENDENCY_UNAVAILABLE','选购方法尚未接入',503)
                repository=self.personal_service.repository
                for selection in request.selected_methods:
                    content=await repository.method_content_on(c,uid,selection.ref,new_binding=True)
                    if (requirement.get('domain_key','pc_tower') not in content['domain_keys']
                            or 'pc_diy' not in content['capability_keys']):
                        raise StateError('SELECTED_SKILL_UNAVAILABLE','所选方法不适用于当前任务',409)
                    await repository.bind_skill_on(c,uid,UUID(accepted['run_id']),selection.ref,
                        origin=selection.origin,source_message_id=request.source_message_id)
            return accepted

    async def context(self, uid, claim):
        t=tables()
        async with self.engine.begin() as c:
            run=await owned(c,t['runs'],claim['id'],uid)
            operation=await owned(c,t['operations'],run['operation_id'],uid)
            actor=operation.get('actor_type') or 'human'
            effect=operation.get('effect_policy') or 'apply_current'
            if run.get('actor_type') not in (None, actor) or run.get('effect_policy') not in (None, effect):
                raise StateError('ACTOR_IDENTITY_MISMATCH','运行与操作的执行身份不一致')
            raw_request=(operation['input_payload'] or {}).get('agent_request')
            if raw_request is None:
                raise StateError('INVALID_RUN_KIND','当前执行需使用已发布的专用执行器',422)
            request=(AutomationAgentRequest if actor=='automation' else AgentTurnRequest).model_validate(raw_request)
            source_text=None
            if actor=='automation':
                source_text=await self._automation_source_on(c,uid,run,operation,request)
            requirement=await owned(c,t['requirements'],request.requirement_id,uid)
            if actor!='automation' or effect!='save_only':
                from app.infrastructure.persistence.multitask import validate_task_budget_on
                await validate_task_budget_on(c,uid,run['requirement_revision_id'])
            ctx=AgentContext(user_id=uid,conversation_id=run['conversation_id'],run_id=run['id'],
                attempt_id=claim['attempt_id'],worker_id=claim['lease_owner'],fencing_token=claim['fencing_token'],
                requirement_id=request.requirement_id,requirement_revision_id=run['requirement_revision_id'],
                source_message_id=request.source_message_id,deadline_at=run['deadline_at'],
                root_run_id=UUID(str(run.get('root_run_id') or operation['input_payload'].get('root_run_id') or run['id'])),
                task_id=requirement.get('task_id'),domain_key=requirement.get('domain_key') or 'pc_tower',
                purchase_budget_group_revision_id=requirement.get('budget_group_revision_id'),
                parent_turn_id=run.get('parent_turn_id'),actor_type=actor,effect_policy=effect,
                source_occurrence_id=getattr(request,'source_occurrence_id',None),
                slot_epoch=run.get('slot_epoch') if run.get('pool_id') else None,
                run_kind=run.get('run_kind') or 'coordinator',expert_depth=run.get('expert_depth') or 0,
                permissions=runtime_permissions(actor,effect,run.get('run_kind') or 'coordinator'))
            run=await self._guard_on(c,ctx)
            traced=attempt_checkpoint(run.get('checkpoint'))
            if traced!=run.get('checkpoint'):
                await c.execute(t['runs'].update().where(t['runs'].c.id==ctx.run_id).values(checkpoint=traced))
                run=dict(run,checkpoint=traced)
            revision=await owned(c,t['requirement_revisions'],ctx.requirement_revision_id,uid)
            saved=(await c.execute(sa.select(t['build_versions']).where(
                t['build_versions'].c.user_id==uid,t['build_versions'].c.run_id==ctx.run_id))).mappings().all()
            if len(saved)>1:raise StateError('DATA_INCONSISTENCY','同一运行关联多个保存版本')
            checkpoint=public_checkpoint(run['checkpoint'])
            checkpoint['data']=dict(checkpoint.get('data') or {})
            if actor=='automation' and effect=='save_only':
                checkpoint['data']['frozen_requirement']={'requirement_id':str(request.requirement_id),
                    'revision_id':str(run['requirement_revision_id']),'draft':revision['payload']}
            if run.get('resume_checkpoint_ref'):
                checkpoint['data']['resume_manifest']=run['resume_checkpoint_ref']
                refs=run['resume_checkpoint_ref'].get('archive_references') or []
                checkpoint['data']['archive_refs']={r['archive_id']:{k:r[k] for k in ('path','sha256','revision_id')} for r in refs}
            await self._restore_counts(c,ctx,checkpoint)
            # A crash can occur after the atomic version commit and before the
            # next checkpoint. The authoritative saved version wins over memory.
            if saved:
                version=dict(saved[0])
                if version['requirement_revision_id']!=ctx.requirement_revision_id:
                    raise StateError('DATA_INCONSISTENCY','保存版本不属于本次需求修订')
                checkpoint['data']['saved_version_id']=str(version['id'])
                checkpoint['phase']='checking'
            elif checkpoint['data'].get('saved_version_id'):
                raise StateError('DATA_INCONSISTENCY','检查点版本没有本运行的正式保存记录')
            messages=(await c.execute(sa.select(t['messages']).where(t['messages'].c.user_id==uid,
                t['messages'].c.conversation_id==ctx.conversation_id,t['messages'].c.redacted_at.is_(None))
                .order_by(t['messages'].c.sequence))).mappings().all()
            conversation_summary=None
            if ctx.actor_type=='human' and ctx.effect_policy=='apply_current' and ctx.run_kind=='coordinator':
                source=next((message for message in messages if message['id']==ctx.source_message_id),None)
                if source is not None and source['role']=='user':
                    conversation_summary=checkpoint['data'].get(CHECKPOINT_KEY)
                    if conversation_summary is None:
                        conversation_summary=await self._conversation_summary_on(c,ctx,source['sequence'])
            # Conversation history is shared. A task boundary constrains writes,
            # not the user's ability to refer to a previously discussed device.
            # Summaries supply exact references without replacing this task's
            # authoritative requirement, budget or locked components.
            shared_tasks=[]
            if ctx.task_id is not None:
                shared_tasks=[{k:str(v) if isinstance(v,UUID) else v for k,v in r.items()} for r in (await c.execute(sa.text('''
                    SELECT t.id AS task_id,t.title,t.capability,t.domain_key,t.state,
                           t.requirement_id,q.current_revision_id AS requirement_revision_id,
                           t.current_result_id,r.build_version_id,r.selection_version_id
                    FROM conversation_tasks t LEFT JOIN requirements q ON q.id=t.requirement_id
                    LEFT JOIN recommendation_results r ON r.id=t.current_result_id
                    WHERE t.user_id=:uid AND t.conversation_id=:cid ORDER BY t.created_at,t.id
                '''),{'uid':uid,'cid':ctx.conversation_id})).mappings()]
            preferences=t['user_preferences']
            active=(await c.execute(sa.select(preferences.c.preference_key,preferences.c.value,
                preferences.c.version_number).where(preferences.c.user_id==uid,preferences.c.state=='active',
                preferences.c.preference_key.in_(['color','noise_preference','preferred_brands',
                    'excluded_brands','upgrade_preference'])).order_by(preferences.c.preference_key))).mappings().all()
            soft_preferences=[{'key':row['preference_key'],'value':row['value']['value'],
                               'version':row['version_number']} for row in active]
            data={'request':request,'requirement':revision['payload'],'checkpoint':checkpoint,
                  'messages':[dict(row) for row in messages],'preferences':soft_preferences,
                  CHECKPOINT_KEY:conversation_summary,
                  'shared_conversation_tasks':shared_tasks,
                  'run':dict(run,checkpoint=public_checkpoint(run['checkpoint'])),'input_payload':operation['input_payload'], 'source_text':source_text,
                  'source_kind':'automation_revision' if actor=='automation' else 'user_message'}
        # Index/model ports must never execute while the run/requirement transaction is held.
        if self.identity_service is not None:
            requirement_payload=data['requirement']
            usages=[key for key,value in (requirement_payload.get('usage_weights') or {}).items() if value]
            snapshot=await self.identity_service.snapshot_preferences(uid,domain_key=ctx.domain_key,
                recipient=requirement_payload.get('recipient','self'),usage=usages or None,
                exceptions=requirement_payload.get('preference_exceptions') or ())
            data['preference_snapshot']=snapshot
            data['preferences']=snapshot['soft']
            data['checkpoint']['data']['preference_snapshot']=snapshot
        return ctx,data

    async def _conversation_summary_on(self,c,ctx,source_sequence):
        t=tables()
        runs,revisions,messages=t['runs'],t['requirement_revisions'],t['messages']
        operations=t['operations']
        summary=runs.c.checkpoint['data'][CHECKPOINT_KEY]
        current=sa.func.to_jsonb(sa.cast(source_sequence,sa.BigInteger))
        history=messages.join(runs,sa.and_(messages.c.run_id==runs.c.id,
            messages.c.user_id==runs.c.user_id,messages.c.conversation_id==runs.c.conversation_id))
        history=history.join(revisions,sa.and_(revisions.c.id==runs.c.requirement_revision_id,
            revisions.c.user_id==runs.c.user_id))
        history=history.join(operations,sa.and_(operations.c.id==runs.c.operation_id,
            operations.c.user_id==runs.c.user_id))
        query=sa.select(summary).select_from(history).where(
            messages.c.user_id==ctx.user_id,messages.c.conversation_id==ctx.conversation_id,
            messages.c.role=='assistant',messages.c.sequence<source_sequence,messages.c.redacted_at.is_(None),
            runs.c.user_id==ctx.user_id,runs.c.conversation_id==ctx.conversation_id,
            runs.c.task_id==ctx.task_id,revisions.c.requirement_id==ctx.requirement_id,
            operations.c.actor_type=='human',operations.c.effect_policy=='apply_current',runs.c.run_kind=='coordinator',
            runs.c.state=='succeeded',runs.c.cancel_requested_at.is_(None),
            summary['version'].as_string()==str(SCHEMA_VERSION),
            sa.func.jsonb_typeof(summary['source_sequence'])=='number',
            sa.func.jsonb_typeof(summary['through_sequence'])=='number',
            summary['through_sequence']<summary['source_sequence'],summary['source_sequence']<current,
        ).order_by(summary['through_sequence'].desc(),runs.c.finished_at.desc(),runs.c.id.desc()).limit(1)
        return await c.scalar(query)

    async def _automation_source_on(self,c,uid,run,operation,request):
        from app.infrastructure.persistence.automation_context import validate_save_only_context_on
        verified=await validate_save_only_context_on(c,uid,run,operation,request=request,
            read_owned=owned,read_one=one)
        if verified is None:
            raise StateError('AUTOMATION_CONTEXT_INVALID','自动执行必须采用批准的save_only作用域',403)
        return verified['instructions']

    async def _automation_guard_on(self,c,ctx,run):
        t=tables()
        operation=await owned(c,t['operations'],run['operation_id'],ctx.user_id)
        if run.get('run_kind')=='expert':
            if run.get('parent_run_id') is None or ctx.effect_policy!='control_only':
                raise StateError('AUTOMATION_CONTEXT_INVALID','后台专家缺少受控父执行',403)
            parent=await owned(c,t['runs'],run['parent_run_id'],ctx.user_id)
            parent_operation=await owned(c,t['operations'],parent['operation_id'],ctx.user_id)
            request=AutomationAgentRequest.model_validate(parent_operation['input_payload']['agent_request'])
            if (parent.get('actor_type')!='automation' or parent_operation.get('actor_type')!='automation'
                or operation.get('actor_type')!='automation' or operation.get('actor_ref')!=parent_operation.get('actor_ref')
                or operation.get('effect_policy')!='control_only' or run['deadline_at']!=parent['deadline_at']
                or run['requirement_revision_id']!=parent['requirement_revision_id']
                or run['conversation_id']!=parent['conversation_id'] or run.get('task_id')!=parent.get('task_id')
                or parent['state']!='running' or parent.get('cancel_requested_at') is not None
                or ctx.source_occurrence_id!=request.source_occurrence_id):
                raise StateError('AUTOMATION_CONTEXT_INVALID','后台专家与批准父执行不匹配',403)
            return await self._automation_source_on(c,ctx.user_id,parent,parent_operation,request)
        request=AutomationAgentRequest.model_validate(operation['input_payload']['agent_request'])
        return await self._automation_source_on(c,ctx.user_id,run,operation,request)

    async def _restore_counts(self,c,ctx,checkpoint):
        from app.infrastructure.db import schema
        runs=tables()['runs'];child=runs.alias('agent_child_run')
        lineage=sa.select(runs.c.id).where(runs.c.id==(ctx.root_run_id or ctx.run_id),
            runs.c.user_id==ctx.user_id).cte('agent_root_lineage',recursive=True)
        lineage=lineage.union(sa.select(child.c.id).join(lineage,child.c.parent_run_id==lineage.c.id)
            .where(child.c.user_id==ctx.user_id))
        ledger=schema.knowledge_tables['model_invocations']
        models=await one(c,sa.select(sa.func.count().filter(ledger.c.purpose=='main').label('main_calls'),
            sa.func.count().label('total_calls')).select_from(ledger.join(lineage,ledger.c.run_id==lineage.c.id))
            .where(ledger.c.environment=='online'))
        tools=tables()['tool_executions']
        calls=await one(c,sa.select(sa.func.count().label('tool_calls'))
            .select_from(tools.join(lineage,tools.c.run_id==lineage.c.id)))
        recovered={**(models or {'main_calls':0,'total_calls':0}),**(calls or {'tool_calls':0})}
        for name,value in recovered.items():
            prior=checkpoint.get(name,0)
            if type(prior) is not int or prior<0:raise StateError('DATA_INCONSISTENCY','检查点调用计数无效')
            checkpoint[name]=max(prior,value)

    async def _guard_on(self,c,ctx,*,terminal=False,control=False):
        t=tables()
        if terminal:
            run=await owned(c,t['runs'],ctx.run_id,ctx.user_id,lock=True)
            if (run['fencing_token']!=ctx.fencing_token or run['cancel_requested_at'] is not None
                    or run['state'] not in {'waiting_user','succeeded'}):
                raise StateError('LEASE_LOST','终端调用不属于本次运行')
        else:
            run,_=await fenced(c,ctx.run_id,ctx.worker_id,ctx.fencing_token,ctx.user_id)
            if run.get('pool_id') is not None:
                if run['scheduler_state']=='active':
                    now=await db_now(c)
                    if run['slot_epoch']!=ctx.slot_epoch or run['slot_expires_at'] is None or run['slot_expires_at']<=now:
                        raise StateError('SLOT_LOST','执行槽身份已失效')
                elif not (control and run['scheduler_state']=='parked'):
                    raise StateError('SLOT_LOST','当前未持有执行槽')
        if ctx.actor_type=='automation':
            await self._automation_guard_on(c,ctx,run)
        attempt=await one(c,sa.select(t['run_attempts']).where(t['run_attempts'].c.id==ctx.attempt_id,
            t['run_attempts'].c.run_id==ctx.run_id,t['run_attempts'].c.worker_id==ctx.worker_id,
            t['run_attempts'].c.fencing_token==ctx.fencing_token))
        if (attempt is None or (not terminal and attempt['finished_at'] is not None)
                or run['requirement_revision_id']!=ctx.requirement_revision_id
                or run['conversation_id']!=ctx.conversation_id):
            raise StateError('LEASE_LOST','运行尝试身份不一致')
        revision=await owned(c,t['requirement_revisions'],ctx.requirement_revision_id,ctx.user_id)
        frozen_automation=ctx.actor_type=='automation' and ctx.effect_policy in {'save_only','control_only'}
        if ctx.task_id is not None and not frozen_automation:
            from app.infrastructure.persistence.multitask import validate_task_budget_on
            await validate_task_budget_on(c,ctx.user_id,ctx.requirement_revision_id)
        requirement=await owned(c,t['requirements'],ctx.requirement_id,ctx.user_id,lock=True)
        if (revision['requirement_id']!=ctx.requirement_id or requirement['conversation_id']!=ctx.conversation_id
                or (not terminal and (requirement['state']!='active'
                                     or not frozen_automation and requirement['current_revision_id']!=ctx.requirement_revision_id))):
            raise StateError('STALE_REQUIREMENT','当前需求已变化')
        # A cancelled ancestor also cancels a continuation; no renewed deadline.
        parent=run.get('parent_run_id');direct_parent=parent;seen={ctx.run_id}
        while parent:
            if parent in seen:raise StateError('DATA_INCONSISTENCY','运行接续链存在循环')
            seen.add(parent)
            ancestor=await owned(c,t['runs'],parent,ctx.user_id)
            if ancestor['cancel_requested_at'] is not None:raise StateError('CANCELLED','上游运行已取消')
            if ctx.run_kind=='expert' and parent==direct_parent and ancestor['state']!='running':
                raise StateError('CANCELLED','协调运行已终结')
            if ancestor['conversation_id']!=ctx.conversation_id:
                raise StateError('DATA_INCONSISTENCY','运行接续不属于同一会话')
            parent=ancestor.get('parent_run_id')
        return run

    async def guard(self,ctx):
        try:
            async with self.engine.begin() as c:await self._guard_on(c,ctx)
        except StateError as exc:raise AgentStop(exc.code) from exc

    async def _input_identity(self,c,run,call,input_hash):
        operation=await owned(c,tables()['operations'],run['operation_id'],run['user_id'])
        return canonical_hash({'operation_input_hash':operation['input_hash'],
                               'tool':call.name,'tool_input_hash':input_hash})

    async def start(self,ctx,call,input_hash):
        t=tables()['tool_executions']
        async with self.engine.begin() as c:
            run=await self._guard_on(c,ctx)
            identity=await self._input_identity(c,run,call,input_hash)
            old=await one(c,sa.select(t).where(t.c.run_id==ctx.run_id,t.c.tool_call_id==call.id).with_for_update())
            if old and (old['input_hash']!=identity or old['tool_name']!=call.name):
                raise StateError('IDEMPOTENCY_CONFLICT','调用ID对应不同输入')
            if old is None and call.name in self.side_effect_tools:
                old=await one(c,sa.select(t).where(t.c.run_id==ctx.run_id,
                    t.c.tool_name==call.name,t.c.input_hash==identity).order_by(t.c.started_at).with_for_update())
            if old:
                if old['output_projection'] is not None:
                    return ToolResult.model_validate(old['output_projection'])
                if call.name in self.side_effect_tools:
                    return ToolResult(status='error',error=ToolError(code='SIDE_EFFECT_OUTCOME_UNKNOWN',
                        message='先前操作结果需对账，不能自动再次执行。'),
                        requirement_revision_id=ctx.requirement_revision_id)
                await c.execute(t.update().where(t.c.id==old['id']).values(attempt_id=ctx.attempt_id))
                return None
            # The requirement lock in _guard_on serializes new tools from the
            # coordinator and its experts, whose in-memory counters can overlap.
            from app.domain.agent_contracts import AgentPolicy
            counts={}
            await self._restore_counts(c,ctx,counts)
            if counts['tool_calls']>=AgentPolicy().max_tool_calls:raise AgentStop('TOOL_BUDGET_EXHAUSTED')
            now=await db_now(c)
            await c.execute(t.insert().values(id=uuid4(),run_id=ctx.run_id,attempt_id=ctx.attempt_id,
                tool_call_id=call.id,tool_name=call.name,contract_version='1',input_hash=identity,
                # Arbitrary unknown-tool arguments cannot smuggle secrets into audit.
                input_projection={'argument_sha256':canonical_hash(call.arguments)},state='started',
                assertion_results={},started_at=now))
            from app.infrastructure.persistence.run_progress import TOOL_LABELS
            if call.name in TOOL_LABELS:
                from app.infrastructure.persistence.run_state import append_event
                await append_event(c,run,'tool.started',{'tool_call_id':call.id,'tool_name':call.name,
                    'label':TOOL_LABELS[call.name],'state':'running','started_at':now.isoformat()})
            return None

    async def finish(self,ctx,call,input_hash,result,terminal=False):
        result=ToolResult.model_validate(result);projection=safe_payload(result.model_dump(mode='json'))
        t=tables()['tool_executions']
        async with self.engine.begin() as c:
            self_cancel=False
            try:
                run=await self._guard_on(c,ctx,terminal=True) if terminal else await self._guard_on(c,ctx,terminal=False,control=True)
            except StateError:
                if terminal and call.name=='run_cancel' and result.status=='ok':
                    run=await owned(c,tables()['runs'],ctx.run_id,ctx.user_id,lock=True)
                    attempt=await one(c,sa.select(tables()['run_attempts']).where(
                        tables()['run_attempts'].c.id==ctx.attempt_id,
                        tables()['run_attempts'].c.run_id==ctx.run_id,
                        tables()['run_attempts'].c.worker_id==ctx.worker_id,
                        tables()['run_attempts'].c.fencing_token==ctx.fencing_token,
                        tables()['run_attempts'].c.outcome=='cancelled'))
                    if (attempt is None or run['state']!='cancelled'
                            or run['fencing_token']!=ctx.fencing_token+1
                            or run['cancel_requested_at'] is None
                            or run['requirement_revision_id']!=ctx.requirement_revision_id):
                        raise StateError('LEASE_LOST','取消审计不属于本次取消操作')
                    self_cancel=True
                elif result.status!='error':raise
                else:
                # Late failures/cancellation may settle audit only. They never
                # regain business commit eligibility or overwrite a newer attempt.
                    run=await owned(c,tables()['runs'],ctx.run_id,ctx.user_id,lock=True)
                    attempt=await one(c,sa.select(tables()['run_attempts']).where(
                        tables()['run_attempts'].c.id==ctx.attempt_id,
                        tables()['run_attempts'].c.run_id==ctx.run_id,
                        tables()['run_attempts'].c.worker_id==ctx.worker_id,
                        tables()['run_attempts'].c.fencing_token==ctx.fencing_token))
                    if attempt is None:raise StateError('LEASE_LOST','失败审计不属于本次运行尝试')
            identity=await self._input_identity(c,run,call,input_hash)
            row=await one(c,sa.select(t).where(t.c.run_id==ctx.run_id,t.c.tool_call_id==call.id).with_for_update())
            if (row is None or row['input_hash']!=identity or row['attempt_id']!=ctx.attempt_id):
                raise StateError('IDEMPOTENCY_CONFLICT','调用结算身份不一致')
            if row['output_projection'] is not None:
                if canonical_hash(row['output_projection'])!=canonical_hash(projection):
                    raise StateError('IDEMPOTENCY_CONFLICT','调用已结算为不同结果')
                return
            if self_cancel and row['state']!='started':
                raise StateError('IDEMPOTENCY_CONFLICT','取消只能结算本次已开始的调用')
            finished_at=await db_now(c)
            await c.execute(t.update().where(t.c.id==row['id']).values(
                state='failed' if result.status=='error' else 'succeeded',output_projection=projection,
                assertion_results={'contract_validated':True},error=projection['error'],finished_at=finished_at))
            from app.infrastructure.persistence.run_progress import TOOL_LABELS
            # Late settlement remains audit-only after cancellation/fencing loss.
            if call.name in TOOL_LABELS and run['state'] not in {'failed','cancelled','succeeded'}:
                from app.infrastructure.persistence.run_state import append_event
                await append_event(c,run,'tool.completed',{'tool_call_id':call.id,'tool_name':call.name,
                    'label':TOOL_LABELS[call.name],'state':'failed' if result.status=='error' else 'succeeded',
                    'finished_at':finished_at.isoformat()})

    async def checkpoint(self,ctx,state):
        from app.infrastructure.persistence.run_state import append_event
        async with self.engine.begin() as c:
            run=await self._guard_on(c,ctx,control=True)
            payload=preserve_trace(run.get('checkpoint'),_checkpoint(state))
            await c.execute(tables()['runs'].update().where(tables()['runs'].c.id==ctx.run_id)
                .values(phase=state.phase,checkpoint=payload,updated_at=await db_now(c)))
            await append_event(c,run,'run.checkpoint',{'phase':state.phase})
            return public_checkpoint(payload)

    async def record_text_delta(self,ctx,activity_id,delta):
        """Tentative public answer only; final answer still needs citation checks."""
        import re
        from app.infrastructure.persistence.run_state import append_event
        if not isinstance(activity_id,str) or not re.fullmatch(r'model-[1-9][0-9]*',activity_id):return None
        if not isinstance(delta,str) or not delta:return None
        async with self.engine.begin() as c:
            run=await self._guard_on(c,ctx,control=True)
            if run['state']!='running':return None
            for offset in range(0,len(delta),1000):
                await append_event(c,run,'model.text.delta',{'message_id':f'{ctx.attempt_id}:{activity_id}',
                    'delta':delta[offset:offset+1000],'tentative':True})

    async def record_model_activity(self,ctx,activity_id,state,summary=None):
        """Persist public model lifecycle only while this attempt owns the run."""
        import re
        from app.infrastructure.persistence.run_state import append_event
        if not isinstance(activity_id,str) or not re.fullmatch(r'model-[1-9][0-9]*',activity_id):return None
        if state not in {'running','succeeded'}:return None
        identity=f'{ctx.attempt_id}:{activity_id}'
        note=summary.strip()[:500] if isinstance(summary,str) and summary.strip() else None
        async with self.engine.begin() as c:
            try:run=await self._guard_on(c,ctx,control=True)
            except StateError as exc:
                if exc.code in {'LEASE_LOST','SLOT_LOST','STALE_REQUIREMENT','CANCELLED','VERSION_CONFLICT'}:return None
                raise
            if run['state']!='running':return None
            events=tables()['run_events']
            previous=await one(c,sa.select(events).where(events.c.run_id==ctx.run_id,
                events.c.kind=='model.activity',events.c.payload['activity_id'].as_string()==identity)
                .order_by(events.c.sequence.desc()).limit(1))
            if previous:
                old=previous['payload']
                # A validated commentary can arrive after transport completion,
                # but it must never turn a completed model request back on.
                if old['state']=='succeeded':state='succeeded'
                if note is None:note=old.get('public_note')
                if state==old['state'] and note==old.get('public_note'):return None
            elif state!='running':return None
            now=await db_now(c)
            payload={'activity_id':identity,'state':state,
                ('started_at' if previous is None else 'finished_at' if state=='succeeded' else 'started_at'):now.isoformat()}
            if previous and previous['payload'].get('started_at'):
                payload['started_at']=previous['payload']['started_at']
            if previous and previous['payload'].get('finished_at'):
                payload['finished_at']=previous['payload']['finished_at']
            if note:payload['public_note']=note
            await append_event(c,run,'model.activity',payload)
            return payload

    async def publish_business_activity(self,ctx,stage,state,*,category=None,counts=None):
        """Publish trusted inner build work under the actual started tool/fence.

        Progress is observational: a late callback never changes a committed
        result or makes an old attempt regain business write eligibility.
        """
        from app.domain.build_progress import activity_content
        from app.infrastructure.persistence.run_state import append_event
        content=activity_content(stage,state,category=category,counts=counts)
        async with self.engine.begin() as c:
            try:run=await self._guard_on(c,ctx,control=True)
            except StateError as exc:
                if exc.code in {'LEASE_LOST','SLOT_LOST','STALE_REQUIREMENT','CANCELLED','VERSION_CONFLICT'}:
                    return None
                raise
            if run['state']!='running':return None
            tools=tables()['tool_executions']
            active=(await c.execute(sa.select(tools).where(tools.c.run_id==ctx.run_id,
                tools.c.attempt_id==ctx.attempt_id,tools.c.state=='started',
                tools.c.tool_name.in_(['build_generate','build_replace']))
                .order_by(tools.c.started_at,tools.c.id).limit(2))).mappings().all()
            if len(active)!=1:return None
            tool=active[0]
            activity_id=f"{tool['tool_call_id']}:{stage}:{category or '-'}"
            events=tables()['run_events']
            previous=await one(c,sa.select(events).where(events.c.run_id==ctx.run_id,
                events.c.kind=='business.activity',events.c.payload['activity_id'].as_string()==activity_id)
                .order_by(events.c.sequence.desc()).limit(1))
            # The run row lock serializes these observations, including replay.
            if previous and previous['payload']['state'] in {state,'succeeded'}:return None
            if state=='succeeded' and previous is None:return None
            now=await db_now(c)
            payload={'activity_id':activity_id,'tool_call_id':tool['tool_call_id'],
                'tool_name':tool['tool_name'],**content,
                ('started_at' if state=='running' else 'finished_at'):now.isoformat()}
            await append_event(c,run,'business.activity',payload)
            return payload

    async def complete(self,ctx,payload,result_ref=None):
        async with self.engine.begin() as c:
            run=await self._guard_on(c,ctx)
            await self.runs._finish(c,run,'succeeded',await db_now(c),payload=safe_payload(payload),result_ref=result_ref)
            if ctx.actor_type=='human' and payload.get('text'):
                # Same commit as terminal state; retries/late workers cannot add
                # another answer. Lock the conversation to allocate its sequence.
                t=tables();await owned(c,t['conversations'],ctx.conversation_id,ctx.user_id,lock=True)
                messages=t['messages']
                prior=await one(c,sa.select(messages.c.id).where(messages.c.run_id==ctx.run_id,messages.c.role=='assistant'))
                if prior is None:
                    sequence=await c.scalar(sa.select(sa.func.coalesce(sa.func.max(messages.c.sequence),0)+1).where(messages.c.conversation_id==ctx.conversation_id))
                    await c.execute(messages.insert().values(id=uuid4(),user_id=ctx.user_id,conversation_id=ctx.conversation_id,
                        sequence=sequence,role='assistant',body={'text':payload['text'],'result':safe_payload(payload)},
                        body_schema_version='message-v1',run_id=ctx.run_id))

    async def fail(self,ctx,code='CONTRACT_REJECTED'):
        return await self.runs.fail(ctx.user_id,ctx.run_id,ctx.worker_id,ctx.fencing_token,code)

    async def expire(self,ctx):
        return await self.runs.expire(ctx.user_id,ctx.run_id)

    async def cancel_lineage(self,uid,run_id):
        return await self.runs.cancel(uid,run_id)

    async def validate_archive_source(self,ctx,run_id,revision_id,*,archive_id=None,sha256=None):
        """Authorize historical reads only, never current execution authority."""
        try:source_id,source_revision=UUID(str(run_id)),UUID(str(revision_id))
        except (TypeError,ValueError) as exc:raise AgentStop('ARCHIVE_IDENTITY_MISMATCH') from exc
        t=tables()
        try:
            async with self.engine.begin() as c:
                current=await self._guard_on(c,ctx)
                manifest=current.get('resume_checkpoint_ref') or {}
                registered=[r for r in manifest.get('archive_references') or []
                    if r.get('archive_id')==str(archive_id) and r.get('sha256')==sha256
                    and r.get('source_run_id')==str(source_id) and r.get('revision_id')==str(source_revision)]
                if registered and current.get('resume_from_run_id')==source_id:
                    source=await owned(c,t['runs'],source_id,ctx.user_id)
                    revision=await owned(c,t['requirement_revisions'],source_revision,ctx.user_id)
                    if (source['conversation_id']!=ctx.conversation_id or source.get('task_id')!=ctx.task_id
                        or source['requirement_revision_id']!=source_revision or revision['requirement_id']!=ctx.requirement_id
                        or manifest.get('requirement_revision_id')!=str(ctx.requirement_revision_id)
                        or revision['input_hash']!=manifest.get('requirement_input_sha256')):
                        raise StateError('ARCHIVE_IDENTITY_MISMATCH','归档恢复清单与当前任务不一致')
                    if self.identity_service is not None:
                        await self.identity_service.assert_profile_version(ctx.user_id,
                            manifest.get('preference_profile_revision'),connection=c)
                    return {'run_id':str(source_id),'requirement_revision_id':str(source_revision),'historical':True}
                seen=set()
                while current:
                    if current['id'] in seen:raise StateError('DATA_INCONSISTENCY','运行接续链存在循环')
                    seen.add(current['id'])
                    if current['conversation_id']!=ctx.conversation_id:
                        raise StateError('ARCHIVE_IDENTITY_MISMATCH','归档不属于本会话')
                    if current['id']==source_id:
                        if current['requirement_revision_id']!=source_revision:
                            raise StateError('ARCHIVE_IDENTITY_MISMATCH','归档修订与原运行不一致')
                        revision=await owned(c,t['requirement_revisions'],source_revision,ctx.user_id)
                        if revision['requirement_id']!=ctx.requirement_id:
                            raise StateError('ARCHIVE_IDENTITY_MISMATCH','归档不属于本需求')
                        return {'run_id':str(source_id),'requirement_revision_id':str(source_revision),
                                'historical':source_id!=ctx.run_id}
                    parent=current.get('parent_run_id')
                    current=await owned(c,t['runs'],parent,ctx.user_id) if parent else None
        except StateError as exc:raise AgentStop(exc.code) from exc
        raise AgentStop('ARCHIVE_IDENTITY_MISMATCH')

    async def handoff(self,ctx,draft,state):
        from app.infrastructure.persistence.user_state import append_revision_locked
        t=tables()
        async with self.engine.begin() as c:
            if ctx.actor_type!='human' or ctx.effect_policy!='apply_current':
                raise StateError('WRITE_NOT_AUTHORIZED','后台报告或只读研究不能修订用户需求')
            try:
                admission_pool=await self.runs.scheduler.check_capacity_on(c,ctx.user_id) if self.runs.scheduler is not None else None
            except StateError as exc:
                if exc.code in {'QUEUE_FULL','POOL_DRAINING'}:
                    replay=await self._handoff_replay(c,ctx,draft,state)
                    if replay is not None:return replay
                raise
            run=await self._guard_on(c,ctx)
            operation=await owned(c,t['operations'],run['operation_id'],ctx.user_id)
            revision=await append_revision_locked(c,ctx.user_id,ctx.requirement_id,
                ctx.requirement_revision_id,draft,ctx.source_message_id)
            payload=dict(operation['input_payload'])
            request=dict(payload['agent_request'])
            request['expected_requirement_revision_id']=str(revision['id'])
            checkpoint=_checkpoint(state)
            checkpoint['data']=dict(checkpoint['data'])
            # Old archives remain historical and readable through ancestry,
            # but the prior revision's compressed epoch is not current context.
            checkpoint['data'].pop('context_manifest',None)
            checkpoint['data'].pop('context_summary',None)
            checkpoint['data'].pop(CHECKPOINT_KEY,None)
            if request.get('mode') in {'generate','replace'}:
                payload['requirement_handoff']=True
                checkpoint['data'].pop('build_review',None)
            payload.update(agent_request=request,root_run_id=str(ctx.root_run_id or ctx.run_id),
                           inherited_checkpoint=checkpoint)
            fingerprint=canonical_hash({'parent_run_id':str(ctx.run_id),'payload':payload})
            accepted=await self.runs.accept_locked(c,ctx.user_id,ctx.conversation_id,revision['id'],
                'agent','handoff:'+str(ctx.run_id),fingerprint,payload,
                operation['base_build_version_id'],ctx.run_id,deadline_at=ctx.deadline_at,admission_pool=admission_pool)
            child=await owned(c,t['runs'],UUID(accepted['run_id']),ctx.user_id)
            await c.execute(t['runs'].update().where(t['runs'].c.id==UUID(accepted['run_id']))
                .values(checkpoint=preserve_trace(child.get('checkpoint'),checkpoint)))
            await self.runs._finish(c,run,'succeeded',await db_now(c),payload={
                'kind':'requirement_updated','continuation_run_id':accepted['run_id']})
            return {'requirement_revision_id':str(revision['id']),'run_id':accepted['run_id'],
                    'accepted':accepted}

    async def _handoff_replay(self,c,ctx,draft,state):
        """A capacity failure may race an already committed identical handoff."""
        t=tables();key='handoff:'+str(ctx.run_id)
        record=await one(c,sa.select(t['idempotency_records']).where(t['idempotency_records'].c.user_id==ctx.user_id,
            t['idempotency_records'].c.operation_type=='agent',t['idempotency_records'].c.idempotency_key==key))
        if not record or record['response_body'] is None:return None
        child=await owned(c,t['runs'],UUID(record['response_body']['run_id']),ctx.user_id)
        if child['parent_run_id']!=ctx.run_id or child['conversation_id']!=ctx.conversation_id:
            raise StateError('IDEMPOTENCY_CONFLICT','需求交接已对应其他执行')
        revision=await owned(c,t['requirement_revisions'],child['requirement_revision_id'],ctx.user_id)
        from app.domain.state_contracts import RequirementDraft
        proposed=RequirementDraft.model_validate(draft).model_dump(mode='json')
        actual=RequirementDraft.model_validate(revision['payload']).model_dump(mode='json')
        proposed.pop('field_provenance',None);actual.pop('field_provenance',None)
        if canonical_hash(proposed)!=canonical_hash(actual):raise StateError('IDEMPOTENCY_CONFLICT','交接重试的需求不同')
        source=await owned(c,t['runs'],ctx.run_id,ctx.user_id)
        source_op=await owned(c,t['operations'],source['operation_id'],ctx.user_id)
        payload=dict(source_op['input_payload']);request=dict(payload['agent_request'])
        request['expected_requirement_revision_id']=str(revision['id'])
        checkpoint=_checkpoint(state);checkpoint['data']=dict(checkpoint['data'])
        checkpoint['data'].pop('context_manifest',None);checkpoint['data'].pop('context_summary',None)
        checkpoint['data'].pop(CHECKPOINT_KEY,None)
        if request.get('mode') in {'generate','replace'}:
            child_operation=await owned(c,t['operations'],child['operation_id'],ctx.user_id)
            if child_operation['input_payload'].get('requirement_handoff'):
                payload['requirement_handoff']=True
                checkpoint['data'].pop('build_review',None)
        payload.update(agent_request=request,root_run_id=str(ctx.root_run_id or ctx.run_id),inherited_checkpoint=checkpoint)
        fingerprint=canonical_hash({'parent_run_id':str(ctx.run_id),'payload':payload})
        if record['input_hash']!=fingerprint:raise StateError('IDEMPOTENCY_CONFLICT','交接重试的输入身份不同')
        return {'requirement_revision_id':str(revision['id']),'run_id':record['response_body']['run_id'],
            'accepted':record['response_body']}

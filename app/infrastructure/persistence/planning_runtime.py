"""Durable plan CAS and one-level expert dispatch/adoption services."""
from contextlib import nullcontext
from uuid import uuid4
from datetime import timedelta
import sqlalchemy as sa

from app.domain.agent_contracts import AgentContext
from app.domain.state_contracts import StateError,canonical_hash
from app.domain.planning_contracts import validate_steps,ExpertResult,EXPERT_TOOL_ALLOWLISTS
from app.infrastructure.persistence.run_state import db_now,one,owned,fenced,append_event,outbox
from app.infrastructure.persistence.fair_scheduler import SchedulerRuntime
from app.infrastructure.trace_context import new_run_checkpoint


class PlanRuntime:
    def __init__(self,engine,metadata=None,*,required_goal_refs=(),input_manifest=None):
        if metadata is None:
            from app.infrastructure.db.schema import metadata
        self.engine,self.metadata,self.t=engine,metadata,metadata.tables
        self.required_goal_refs=tuple(required_goal_refs)
        self.input_manifest=input_manifest

    async def _parent(self,c,ctx):
        run,now=await fenced(c,ctx.run_id,ctx.worker_id,ctx.fencing_token,ctx.user_id)
        if run.get('expert_depth',0)!=0 or run.get('run_kind')=='expert':raise StateError('EXPERT_DEPTH_EXCEEDED','专家不能再创建计划或派发')
        if run['requirement_revision_id']!=ctx.requirement_revision_id:raise StateError('VERSION_CONFLICT','需求版本已变化')
        req=await owned(c,self.t['requirement_revisions'],ctx.requirement_revision_id,ctx.user_id)
        root=await owned(c,self.t['requirements'],req['requirement_id'],ctx.user_id)
        frozen_automation=ctx.actor_type=='automation' and ctx.effect_policy=='save_only'
        if frozen_automation:
            from app.infrastructure.persistence.agent_state import PostgresAgentStore
            await PostgresAgentStore(self.engine)._guard_on(c,ctx)
        if not frozen_automation and root['current_revision_id']!=ctx.requirement_revision_id:raise StateError('VERSION_CONFLICT','需求已更新')
        return run,now

    def _manifest(self,ctx):
        # Only trusted construction may add resource references. Models supply
        # the goal/steps, not owner, frozen budget, or published profile identity.
        base={'user_id':str(ctx.user_id),'conversation_id':str(ctx.conversation_id),
            'task_id':str(ctx.task_id) if ctx.task_id else None,'requirement_revision_id':str(ctx.requirement_revision_id),
            'budget_group_revision_id':str(ctx.purchase_budget_group_revision_id) if ctx.purchase_budget_group_revision_id else None}
        return {**(self.input_manifest or {}),**base}

    async def create(self,ctx,goal,steps,*,change_reason='initial',_connection=None):
        if not isinstance(goal,str) or not 1<=len(goal)<=2000:raise StateError('PLAN_INVALID','计划目标长度无效',422)
        try:steps=validate_steps(steps,self.required_goal_refs)
        except ValueError as e:raise StateError('PLAN_INVALID',str(e),422) from e
        p,v,s=self.t['execution_plans'],self.t['execution_plan_revisions'],self.t['plan_step_executions']
        async with (self.engine.begin() if _connection is None else nullcontext(_connection)) as c:
            run,now=await self._parent(c,ctx)
            old=await one(c,sa.select(p).where(p.c.coordinator_run_id==ctx.run_id).with_for_update())
            if old:
                current=await self._read_on(c,ctx.user_id,old['id'])
                if current['revision']['goal']!=goal or current['revision']['steps']!=steps:
                    raise StateError('PLAN_EXISTS','当前执行已有计划，请修订现有计划')
                return current
            pid,rid=uuid4(),uuid4();manifest=self._manifest(ctx);sha=canonical_hash(manifest)
            await c.execute(p.insert().values(id=pid,user_id=ctx.user_id,conversation_id=ctx.conversation_id,
                task_id=ctx.task_id,coordinator_run_id=ctx.run_id,requirement_revision_id=ctx.requirement_revision_id,
                current_revision_id=rid,lock_version=1))
            required_refs=set(self.required_goal_refs)|{g for x in steps if x['required'] for g in x['goal_refs']}
            await c.execute(v.insert().values(id=rid,plan_id=pid,user_id=ctx.user_id,revision_number=1,
                source_operation_id=run['operation_id'],goal=goal,change_reason=change_reason,
                requirement_revision_id=ctx.requirement_revision_id,input_manifest_sha256=sha,
                steps=steps,coverage_manifest={'required_goal_refs':sorted(required_refs)},
                content_sha256=canonical_hash([goal,steps,sha])))
            for step in steps:
                await c.execute(s.insert().values(id=uuid4(),plan_id=pid,plan_revision_id=rid,
                    step_key=step['step_key'],user_id=ctx.user_id,coordinator_run_id=ctx.run_id,input_manifest_sha256=sha))
            await append_event(c,run,'plan.created',{'plan_id':str(pid),'revision_id':str(rid),'plan_revision_id':str(rid)})
            return await self._read_on(c,ctx.user_id,pid)

    async def create_and_dispatch(self,ctx,goal,steps,request_key,*,authorization_id=None):
        ready=[step for step in steps if step['execution_kind']=='expert' and not step['depends_on']]
        if not 1<=len(ready)<=3:
            raise StateError('PLAN_INVALID','请指定一到三个可以立即并行的只读专家步骤',422)
        async with self.engine.begin() as c:
            # The plan and all children commit together. Take fee, pool and
            # owner locks before create takes the run lock, as dispatch does.
            parent=await owned(c,self.t['runs'],ctx.run_id,ctx.user_id)
            if parent['pool_id'] is None:
                raise StateError('POOL_REQUIRED','并行专家需要执行池',409)
            if authorization_id is not None:
                await owned(c,self.t['model_cost_authorizations'],authorization_id,ctx.user_id,lock=True)
            pools=self.t['scheduler_pools']
            pool=await one(c,sa.select(pools).where(pools.c.id==parent['pool_id']))
            scheduler=SchedulerRuntime(self.engine,self.metadata,environment=pool['environment_key'])
            pool=await scheduler.pool_on(c,pool['pool_key'])
            await scheduler.owner_on(c,pool,ctx.user_id)
            # Match the existing dispatcher when this coordinator belongs to
            # a larger execution family.
            await owned(c,self.t['runs'],ctx.root_run_id or ctx.run_id,ctx.user_id,lock=True)
            plan=await self.create(ctx,goal,steps,_connection=c)
            executions={step['step_key']:step['id'] for step in plan['executions']}
            dispatches=[]
            for step in ready:
                key=step['step_key']
                dispatches.append(await self.dispatch(ctx,executions[key],step['profile_key'],{},
                    'plan:'+canonical_hash([request_key,key]),authorization_id=authorization_id,background=True,_connection=c))
            return await self._read_on(c,ctx.user_id,plan['plan']['id']),dispatches

    async def _read_on(self,c,user_id,plan_id):
        plan=await owned(c,self.t['execution_plans'],plan_id,user_id)
        revision=await one(c,sa.select(self.t['execution_plan_revisions']).where(self.t['execution_plan_revisions'].c.id==plan['current_revision_id']))
        executions=[dict(r) for r in (await c.execute(sa.select(self.t['plan_step_executions']).where(
            self.t['plan_step_executions'].c.plan_revision_id==plan['current_revision_id']))).mappings()]
        return {'plan':plan,'revision':revision,'executions':executions}

    async def read(self,ctx,plan_id):
        async with self.engine.connect() as c:
            result=await self._read_on(c,ctx.user_id,plan_id)
            if result['plan']['conversation_id']!=ctx.conversation_id or result['plan']['task_id']!=ctx.task_id:
                raise StateError('NOT_FOUND','计划不存在',404)
            return result

    async def revise(self,ctx,plan_id,expected_version,expected_revision_id,steps,*,change_reason):
        p,v,s=self.t['execution_plans'],self.t['execution_plan_revisions'],self.t['plan_step_executions']
        async with self.engine.begin() as c:
            run,now=await self._parent(c,ctx);plan=await owned(c,p,plan_id,ctx.user_id,lock=True)
            if plan['coordinator_run_id']!=ctx.run_id or plan['lock_version']!=expected_version or plan['current_revision_id']!=expected_revision_id:
                raise StateError('PLAN_VERSION_CONFLICT','计划版本已变化')
            if plan['state'] in {'completed','failed','cancelled','superseded'}:
                raise StateError('PLAN_CLOSED','当前计划已经终结')
            old=await one(c,sa.select(v).where(v.c.id==expected_revision_id))
            try:steps=validate_steps(steps,old['coverage_manifest']['required_goal_refs'])
            except ValueError as e:raise StateError('PLAN_INVALID',str(e),422) from e
            rid=uuid4();sha=canonical_hash(self._manifest(ctx))
            await c.execute(v.insert().values(id=rid,plan_id=plan_id,user_id=ctx.user_id,revision_number=expected_version+1,
                parent_revision_id=expected_revision_id,source_operation_id=run['operation_id'],goal=old['goal'],
                change_reason=change_reason,requirement_revision_id=ctx.requirement_revision_id,
                input_manifest_sha256=sha,steps=steps,coverage_manifest=old['coverage_manifest'],
                content_sha256=canonical_hash([old['goal'],steps,sha])))
            await c.execute(p.update().where(p.c.id==plan_id,p.c.lock_version==expected_version).values(
                current_revision_id=rid,lock_version=expected_version+1,updated_at=now))
            # Historical execution rows are retained. Their current-adoption
            # eligibility is invalidated, never copied to the new revision.
            await c.execute(s.update().where(s.c.plan_id==plan_id,s.c.adoption_state.in_(['accepted','pending'])).values(adoption_state='stale'))
            for step in steps:
                await c.execute(s.insert().values(id=uuid4(),plan_id=plan_id,plan_revision_id=rid,
                    step_key=step['step_key'],user_id=ctx.user_id,coordinator_run_id=ctx.run_id,input_manifest_sha256=sha))
            await append_event(c,run,'plan.revised',{'plan_id':str(plan_id),'revision_id':str(rid),'plan_revision_id':str(rid)})
            return await self._read_on(c,ctx.user_id,plan_id)

    async def record_tool_result(self,ctx,step_id,tool_execution_id,*,validate_artifact):
        """Trusted tool-completion hook, never a model 'mark done' endpoint."""
        p,s=self.t['execution_plans'],self.t['plan_step_executions']
        async with self.engine.begin() as c:
            parent,now=await self._parent(c,ctx)
            first=await owned(c,s,step_id,ctx.user_id)
            plan=await owned(c,p,first['plan_id'],ctx.user_id,lock=True)
            step=await owned(c,s,step_id,ctx.user_id,lock=True)
            if plan['coordinator_run_id']!=ctx.run_id or step['plan_revision_id']!=plan['current_revision_id']:
                raise StateError('PLAN_VERSION_CONFLICT','工具结果不属于当前计划')
            revision=await one(c,sa.select(self.t['execution_plan_revisions']).where(
                self.t['execution_plan_revisions'].c.id==plan['current_revision_id']))
            definition=next(x for x in revision['steps'] if x['step_key']==step['step_key'])
            if plan['state']!='active' or definition['execution_kind']!='tool':
                raise StateError('PLAN_ARTIFACT_INVALID','这个步骤不能采用普通工具产物')
            siblings=(await c.execute(sa.select(s).where(s.c.plan_revision_id==plan['current_revision_id']))).mappings()
            by_key={x['step_key']:x for x in siblings}
            if any(by_key[k]['state']!='result_ready' or by_key[k]['adoption_state']!='accepted' for k in definition['depends_on']):
                raise StateError('PLAN_PREREQUISITE_INCOMPLETE','前置步骤尚未采用有效产物')
            execution=await one(c,sa.select(self.t['tool_executions']).where(
                self.t['tool_executions'].c.id==tool_execution_id,self.t['tool_executions'].c.run_id==ctx.run_id))
            if not execution or execution['state']!='succeeded':raise StateError('PLAN_ARTIFACT_INVALID','尚无真实成功工具结果')
            if step['adoption_state']=='accepted':
                if step['source_tool_execution_id']!=tool_execution_id:
                    raise StateError('PLAN_ARTIFACT_CONFLICT','这个步骤已采用另一项准确产物')
                return step
            if execution['started_at']<revision['created_at']:
                raise StateError('PLAN_ARTIFACT_INVALID','不能把计划修订前的结果直接标作本修订产物')
            checked=await validate_artifact(c,step,execution)
            if checked.get('accepted') is not True:raise StateError('PLAN_ARTIFACT_INVALID','工具产物未满足步骤要求')
            manifest=checked.get('manifest',{})
            result=await one(c,s.update().where(s.c.id==step_id).values(state='result_ready',adoption_state='accepted',
                source_tool_execution_id=tool_execution_id,result_manifest=manifest,result_sha256=canonical_hash(manifest),
                validation_results=checked,row_version=step['row_version']+1,finished_at=now).returning(s))
            await append_event(c,parent,'plan.step_result_ready',{'plan_id':str(plan['id']),
                'plan_revision_id':str(step['plan_revision_id']),'step_key':step['step_key'],
                'step_execution_id':str(step_id),'source_tool_execution_id':str(tool_execution_id)})
            return result

    async def bind_tool_call(self,ctx,step_id,tool_call_id):
        """Explicit adoption request; only registered, verified artifacts succeed."""
        async with self.engine.connect() as c:
            execution=await one(c,sa.select(self.t['tool_executions']).where(
                self.t['tool_executions'].c.run_id==ctx.run_id,self.t['tool_executions'].c.tool_call_id==tool_call_id))
        if execution is None:raise StateError('PLAN_ARTIFACT_INVALID','本次执行尚无这个准确工具调用')
        from app.application.agents.plan_artifacts import validate_plan_artifact
        async def validate(c,step,row):return await validate_plan_artifact(c,self.t,ctx,step,row)
        return await self.record_tool_result(ctx,step_id,execution['id'],validate_artifact=validate)

    async def finish(self,ctx,plan_id,expected_version):
        async with self.engine.begin() as c:
            parent,now=await self._parent(c,ctx)
            plan=await owned(c,self.t['execution_plans'],plan_id,ctx.user_id,lock=True)
            if plan['coordinator_run_id']!=ctx.run_id or plan['lock_version']!=expected_version:
                raise StateError('PLAN_VERSION_CONFLICT','计划版本已变化')
            current=await self._read_on(c,ctx.user_id,plan_id)
            executions={x['step_key']:x for x in current['executions']}
            incomplete=[x['step_key'] for x in current['revision']['steps'] if x['required'] and
                (executions[x['step_key']]['state']!='result_ready' or executions[x['step_key']]['adoption_state']!='accepted')]
            if incomplete:raise StateError('PLAN_INCOMPLETE','必要工作尚未完成',incomplete_step_keys=incomplete)
            await c.execute(self.t['execution_plans'].update().where(self.t['execution_plans'].c.id==plan_id).values(state='completed',updated_at=now))
            await append_event(c,parent,'plan.completed',{'plan_id':str(plan_id),'revision_id':str(plan['current_revision_id']),
                'plan_revision_id':str(plan['current_revision_id'])})
            return {'completed':True,'plan_id':plan_id}

    async def dispatch(self,ctx,step_execution_id,profile_key,input_manifest,idempotency_key,*,authorization_id=None,background=False,_connection=None):
        if profile_key not in EXPERT_TOOL_ALLOWLISTS:raise StateError('EXPERT_PROFILE_INVALID','专家能力未发布',422)
        # Extra inputs must already be in the trusted manifest. No free UUID,
        # path, URL, parent ownership or arbitrary system prompt is accepted.
        allowed=self._manifest(ctx)
        if any(k not in allowed or allowed[k]!=value for k,value in input_manifest.items()):
            raise StateError('EXPERT_INPUT_DENIED','专家输入未获当前资源许可',403)
        manifest={**allowed,'profile_key':profile_key}
        if background:manifest['background']=True
        p,s,d,r=self.t['execution_plans'],self.t['plan_step_executions'],self.t['expert_dispatches'],self.t['runs']
        scheduler=SchedulerRuntime(self.engine,self.metadata)
        async with (self.engine.begin() if _connection is None else nullcontext(_connection)) as c:
            initial=await owned(c,r,ctx.run_id,ctx.user_id)
            input_step=await owned(c,s,step_execution_id,ctx.user_id)
            input_revision=await one(c,sa.select(self.t['execution_plan_revisions']).where(
                self.t['execution_plan_revisions'].c.id==input_step['plan_revision_id']))
            input_definition=next(x for x in input_revision['steps'] if x['step_key']==input_step['step_key'])
            manifest.update(task_goal=input_revision['goal'],plan_step=input_definition)
            input_sha=canonical_hash(manifest)
            # Accepted replays return the original child BEFORE capacity checks;
            # replay cannot consume another concurrency or queue reservation.
            old_dispatch=await one(c,sa.select(d).where(d.c.coordinator_run_id==ctx.run_id,
                sa.or_(d.c.plan_step_execution_id==step_execution_id,d.c.dispatch_request_key==idempotency_key)))
            if old_dispatch:
                if old_dispatch['input_sha256']!=input_sha or old_dispatch['plan_step_execution_id']!=step_execution_id:
                    raise StateError('IDEMPOTENCY_CONFLICT','派发身份已经用于其他步骤或输入')
                return old_dispatch
            # Lock fees before pool/root; this does not grant money implicitly.
            if authorization_id is not None:await owned(c,self.t['model_cost_authorizations'],authorization_id,ctx.user_id,lock=True)
            pool=None
            if initial['pool_id'] is not None:
                pool_row=await one(c,sa.select(self.t['scheduler_pools']).where(self.t['scheduler_pools'].c.id==initial['pool_id']))
                scheduler.environment=pool_row['environment_key']
                pool=await scheduler.check_capacity_on(c,ctx.user_id,pool_row['pool_key'])
            if background and pool is None:
                raise StateError('POOL_REQUIRED','并行专家需要执行池',409)
            family=await owned(c,r,ctx.root_run_id or ctx.run_id,ctx.user_id,lock=True)
            parent,now=await self._parent(c,ctx)
            step_initial=await owned(c,s,step_execution_id,ctx.user_id)
            plan=await owned(c,p,step_initial['plan_id'],ctx.user_id,lock=True)
            step=await owned(c,s,step_execution_id,ctx.user_id,lock=True)
            prior=await one(c,sa.select(d).where(d.c.plan_step_execution_id==step_execution_id).with_for_update())
            if prior:
                if prior['input_sha256']!=input_sha or prior['profile_id'] is None:raise StateError('IDEMPOTENCY_CONFLICT','步骤已经派发了不同输入')
                return prior
            if plan['coordinator_run_id']!=ctx.run_id or step['plan_revision_id']!=plan['current_revision_id']:
                raise StateError('PLAN_VERSION_CONFLICT','步骤不属于当前计划')
            revision=await one(c,sa.select(self.t['execution_plan_revisions']).where(self.t['execution_plan_revisions'].c.id==plan['current_revision_id']))
            definition=next(x for x in revision['steps'] if x['step_key']==step['step_key'])
            if definition['execution_kind']!='expert' or definition['profile_key']!=profile_key:raise StateError('EXPERT_PROFILE_INVALID','步骤与专家能力不匹配')
            predecessors=[dict(x) for x in (await c.execute(sa.select(s).where(s.c.plan_revision_id==step['plan_revision_id'],s.c.step_key.in_(definition['depends_on'])))).mappings()]
            if any(x['state']!='result_ready' or x['adoption_state']!='accepted' for x in predecessors):
                raise StateError('PLAN_PREREQUISITE','前置工作尚未完成')
            profile=await one(c,sa.select(self.t['expert_profiles']).where(self.t['expert_profiles'].c.profile_key==profile_key))
            if not profile or profile['state']!='active':raise StateError('EXPERT_PROFILE_DISABLED','专家能力当前不可用')
            profile_revision=await one(c,sa.select(self.t['expert_profile_revisions']).where(self.t['expert_profile_revisions'].c.id==profile['published_revision_id']))
            if profile_revision['publication_state']!='published' or ctx.domain_key not in profile_revision['domain_keys'] or ctx.capability not in profile_revision['capability_keys']:
                raise StateError('EXPERT_PROFILE_DISABLED','专家能力不适用于当前任务')
            active=(await c.execute(sa.select(sa.func.count()).select_from(d.join(r,d.c.child_run_id==r.c.id)).where(
                d.c.coordinator_run_id==ctx.run_id,d.c.slot_released_at.is_(None),
                r.c.state.not_in(['succeeded','failed','cancelled'])))).scalar_one()
            if active>=2 or family['expert_family_accepted_count']>=4:raise StateError('EXPERT_LIMIT','专家派发已达到上限')
            child_id,operation_id,dispatch_id=uuid4(),uuid4(),uuid4()
            operation_values=dict(id=operation_id,user_id=ctx.user_id,
                operation_type='expert.dispatch',input_hash=input_sha,input_payload=manifest,
                input_schema_version='expert-input-v1',requirement_revision_id=ctx.requirement_revision_id,
                task_id=ctx.task_id,budget_group_revision_id=parent.get('budget_group_revision_id'))
            parent_op=await owned(c,self.t['operations'],parent['operation_id'],ctx.user_id)
            for key in ('actor_type','actor_ref','automation_definition_id','automation_occurrence_id'):
                if key in self.t['operations'].c and key in parent_op:operation_values[key]=parent_op[key]
            if 'effect_policy' in self.t['operations'].c:operation_values['effect_policy']='control_only'
            if 'scope_kind' in self.t['operations'].c:operation_values['scope_kind']='task' if ctx.task_id else 'conversation'
            if 'conversation_id' in self.t['operations'].c:operation_values['conversation_id']=ctx.conversation_id
            await c.execute(self.t['operations'].insert().values(**operation_values))
            run_values=dict(id=child_id,user_id=ctx.user_id,conversation_id=ctx.conversation_id,
                requirement_revision_id=ctx.requirement_revision_id,operation_id=operation_id,parent_run_id=ctx.run_id,
                parent_turn_id=parent.get('parent_turn_id'),task_id=ctx.task_id,budget_group_revision_id=parent.get('budget_group_revision_id'),
                run_kind='expert',expert_depth=1,deadline_at=parent['deadline_at'],checkpoint=new_run_checkpoint({'expert_dispatch_id':str(dispatch_id),
                'input_manifest':manifest,'input_sha256':input_sha,'effect_policy':'control_only','profile_revision_id':str(profile_revision['id'])}))
            for key in ('actor_type','actor_ref','automation_definition_id','automation_occurrence_id'):
                if key in r.c and key in parent:run_values[key]=parent[key]
            if 'effect_policy' in r.c:run_values['effect_policy']='control_only'
            await c.execute(r.insert().values(**run_values))
            await c.execute(r.update().where(r.c.id==family['id']).values(expert_family_accepted_count=family['expert_family_accepted_count']+1))
            if pool is not None:await scheduler.admit_on(c,child_id,pool['pool_key'],'heavy',pool=pool)
            await c.execute(s.update().where(s.c.id==step_execution_id).values(state='running',adoption_state='pending',
                child_run_id=child_id,input_manifest_sha256=input_sha,started_at=now,row_version=step['row_version']+1))
            dispatch=await one(c,d.insert().values(id=dispatch_id,user_id=ctx.user_id,coordinator_run_id=ctx.run_id,
                plan_step_execution_id=step_execution_id,profile_id=profile['id'],profile_revision_id=profile_revision['id'],
                profile_sha256=profile_revision['release_manifest_sha256'],child_operation_id=operation_id,child_run_id=child_id,
                dispatch_request_key=idempotency_key,input_manifest=manifest,input_sha256=input_sha,
                accepted_parent_fence=ctx.fencing_token,accepted_plan_version=plan['lock_version'],
                model_cost_authorization_id=authorization_id,execution_scope_key='run:'+str(ctx.root_run_id or ctx.run_id),
                accepted_at=now,deadline_at=parent['deadline_at']).returning(d))
            await append_event(c,parent,'expert.accepted',{'dispatch_id':str(dispatch_id),'child_run_id':str(child_id),
                'step_key':step['step_key'],'step_execution_id':str(step['id']),
                'plan_id':str(plan['id']),'plan_revision_id':str(step['plan_revision_id'])})
            await outbox(c,'run.ready' if background else 'run.accepted',child_id,{'run_id':str(child_id)})
            return dispatch

    async def complete_child(self,ctx,output):
        output=ExpertResult.model_validate(output).model_dump(mode='json')
        d,s,r=self.t['expert_dispatches'],self.t['plan_step_executions'],self.t['runs']
        async with self.engine.begin() as c:
            initial=await one(c,sa.select(d).where(d.c.child_run_id==ctx.run_id,d.c.user_id==ctx.user_id))
            if not initial:raise StateError('NOT_FOUND','专家派发不存在',404)
            # Parent→plan→step→dispatch→child lock order.
            parent=await owned(c,r,initial['coordinator_run_id'],ctx.user_id,lock=True)
            if parent['state']!='running' or parent['cancel_requested_at'] is not None:
                raise StateError('CANCELLED','专家的协调运行已经终结')
            step_first=await owned(c,s,initial['plan_step_execution_id'],ctx.user_id)
            await owned(c,self.t['execution_plans'],step_first['plan_id'],ctx.user_id,lock=True)
            step=await owned(c,s,step_first['id'],ctx.user_id,lock=True)
            dispatch=await owned(c,d,initial['id'],ctx.user_id,lock=True)
            child,now=await fenced(c,ctx.run_id,ctx.worker_id,ctx.fencing_token,ctx.user_id)
            if output['input_sha256']!=dispatch['input_sha256']:raise StateError('EXPERT_INPUT_CHANGED','专家输出不属于派发输入')
            await c.execute(s.update().where(s.c.id==step['id']).values(state='result_ready',result_manifest=output,
                result_sha256=canonical_hash(output),finished_at=now,row_version=step['row_version']+1))
            await c.execute(d.update().where(d.c.id==dispatch['id']).values(slot_released_at=now))
            await append_event(c,child,'expert.result_ready',{'dispatch_id':str(dispatch['id'])})
            await c.execute(r.update().where(r.c.id==child['id']).values(state='succeeded',result_payload=output,finished_at=now,
                lease_owner=None,lease_expires_at=None,scheduler_state='none',slot_expires_at=None))
            await c.execute(self.t['run_attempts'].update().where(self.t['run_attempts'].c.id==ctx.attempt_id).values(finished_at=now,outcome='succeeded'))
        await SchedulerRuntime(self.engine,self.metadata).resume_ready(ctx.run_id)
        return output

    async def adopt_result(self,ctx,step_id,*,expected_plan_version,validate_evidence):
        """Internal server use case. Reading output never implicitly adopts it.
        Validator receives connection+trusted input+output, must re-read evidence
        and return {accepted:bool, manifest:...}; no network inside this lock.
        """
        p,s,d=self.t['execution_plans'],self.t['plan_step_executions'],self.t['expert_dispatches']
        async with self.engine.begin() as c:
            parent,now=await self._parent(c,ctx)
            initial=await owned(c,s,step_id,ctx.user_id)
            plan=await owned(c,p,initial['plan_id'],ctx.user_id,lock=True)
            step=await owned(c,s,step_id,ctx.user_id,lock=True)
            dispatch=await one(c,sa.select(d).where(d.c.plan_step_execution_id==step_id).with_for_update())
            if dispatch is None:raise StateError('EXPERT_RESULT_INVALID','当前步骤尚无专家派发结果')
            profile=await one(c,sa.select(self.t['expert_profiles']).where(self.t['expert_profiles'].c.id==dispatch['profile_id']))
            profile_revision=await one(c,sa.select(self.t['expert_profile_revisions']).where(self.t['expert_profile_revisions'].c.id==dispatch['profile_revision_id']))
            if plan['lock_version']!=expected_plan_version or plan['current_revision_id']!=step['plan_revision_id'] or profile['state']!='active' or profile_revision['publication_state']!='published':
                await c.execute(s.update().where(s.c.id==step_id).values(adoption_state='stale',reason_code='INPUT_OR_PROFILE_CHANGED'))
                return {'accepted':False,'reason':'INPUT_OR_PROFILE_CHANGED'}
            if step['state']!='result_ready' or canonical_hash(step['result_manifest'])!=step['result_sha256']:
                raise StateError('EXPERT_RESULT_INVALID','专家结果尚未完成或指纹不符')
            if step['adoption_state']=='accepted':return {'accepted':True,'manifest':step['validation_results']}
            result=await validate_evidence(c,dispatch['input_manifest'],step['result_manifest'])
            accepted=result.get('accepted') is True and step['result_manifest']['status']!='blocked'
            await c.execute(s.update().where(s.c.id==step_id).values(adoption_state='accepted' if accepted else 'rejected',
                validation_results=result.get('manifest',{}),row_version=step['row_version']+1))
            await append_event(c,parent,'expert.result_adopted' if accepted else 'expert.result_rejected',
                {'step_execution_id':str(step_id),'step_key':step['step_key'],'plan_id':str(plan['id']),
                 'plan_revision_id':str(step['plan_revision_id']),'dispatch_id':str(dispatch['id'])})
            return {'accepted':accepted,'manifest':result.get('manifest',{})}

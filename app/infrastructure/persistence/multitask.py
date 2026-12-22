"""Transactional task, purchase-budget and result persistence; no model calls."""
import json
from uuid import UUID, uuid4
import sqlalchemy as sa
from app.domain.state_contracts import StateError, RequirementDraft, canonical_hash, MAX_SAFE_MINOR
from app.infrastructure.persistence.user_state import append_revision_locked, outbox

TABLES = {'conversations','conversation_tasks','messages','requirements','requirement_revisions','budget_groups',
 'budget_group_revisions','budget_allocations','recommendation_results','build_versions','builds','operations',
 'selection_versions','selection_candidates','group_result_versions','group_result_items','runs'}

async def _one(c,sql,params=None):
    row=(await c.execute(sa.text(sql),params or {})).mappings().first()
    return dict(row) if row else None

async def _all(c,sql,params=None):
    return [dict(r) for r in (await c.execute(sa.text(sql),params or {})).mappings()]

async def _owned(c,table,uid,key,lock=False):
    assert table in TABLES
    row=await _one(c,f'SELECT * FROM {table} WHERE id=:id AND user_id=:uid'+(' FOR UPDATE' if lock else ''),dict(id=key,uid=uid))
    if row is None: raise StateError('NOT_FOUND','资源不存在',404)
    return row


async def result_projection(c,uid,row):
    """Display only frozen version facts; do not silently rewrite saved versions."""
    if not row.get('build_version_id'):return row
    version=await _owned(c,'build_versions',uid,row['build_version_id'])
    count=await _one(c,'SELECT count(*) AS count FROM build_items i JOIN build_versions v ON v.id=i.build_version_id WHERE i.build_version_id=:vid AND v.user_id=:uid AND i.installed_quantity>0',{'vid':version['id'],'uid':uid})
    summary=version.get('result_summary') or {}
    direct=summary.get('confirmation_items')
    display=summary.get('public_presentation') or {}
    if not isinstance(direct,list) and not display:
        from app.application.services.hardware_checks import presentation
        from app.domain.hardware_checks import RuleCheck
        evaluations=await _all(c,'SELECT e.result FROM build_evaluations e JOIN build_versions v ON v.id=e.build_version_id WHERE e.build_version_id=:vid AND v.user_id=:uid',{'vid':version['id'],'uid':uid})
        checks=[]
        for evaluation in evaluations:
            for check in evaluation['result'].get('checks',[]):
                try:checks.append(RuleCheck(**check))
                except (TypeError,ValueError):continue
        display=presentation(checks)
    messages=[]
    items=direct if isinstance(direct,list) else display.get('confirmation_section',{}).get('items',[])
    for item in items:
        text=item if isinstance(direct,list) else item.get('message') if isinstance(item,dict) else item
        if isinstance(text,str) and text and not any(word in text.casefold() for word in ('政策假设','政策参考','条件性参考','harness','fencing','needs_verification')):
            messages.append(text)
    notice=display.get('budget_notice')
    return row|{'version_number':version['version_number'],'item_count':count['count'],
        'confirmation_items':list(dict.fromkeys(messages)),
        'budget_notice':notice if isinstance(notice,str) else None}

async def _message(c,uid,mid,cid):
    row=await _owned(c,'messages',uid,mid)
    if row['conversation_id']!=cid or row['role']!='user' or row.get('redacted_at') is not None:
        raise StateError('INVALID_ARGUMENT','来源必须是本会话用户消息',422)
    return row

async def _insert(c,table,values):
    assert table in TABLES
    values={'id':uuid4(),**values}; encoded={}; slots=[]
    for key,value in values.items():
        assert key.replace('_','').isalnum()
        if isinstance(value,(dict,list)):
            encoded[key]=json.dumps(value,ensure_ascii=False,default=str); slots.append(f'CAST(:{key} AS jsonb)')
        else: encoded[key]=value; slots.append(':'+key)
    return await _one(c,f'INSERT INTO {table} ({",".join(values)}) VALUES ({",".join(slots)}) RETURNING *',encoded)

async def _idem(c,uid,namespace,key,payload,action,*,operation_context=None):
    if not isinstance(key,str) or not 1<=len(key)<=128:raise StateError('INVALID_ARGUMENT','需要有效幂等键',422)
    digest=canonical_hash(payload)
    await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),{'key':canonical_hash([str(uid),namespace,key])})
    old=await _one(c,'SELECT * FROM idempotency_records WHERE user_id=:uid AND operation_type=:ns AND idempotency_key=:key',dict(uid=uid,ns=namespace,key=key))
    if old:
        if old['input_hash']!=digest:raise StateError('IDEMPOTENCY_CONFLICT','幂等键对应不同输入')
        return old['response_body']
    op=await _insert(c,'operations',dict(user_id=uid,operation_type=namespace,input_hash=digest,input_payload=payload,input_schema_version='multitask-v1',state='accepted',**(operation_context or {})))
    result=await action(op['id']); result=json.loads(json.dumps(result,default=str))
    await c.execute(sa.text("UPDATE operations SET state='completed',updated_at=clock_timestamp() WHERE id=:id"),{'id':op['id']})
    await c.execute(sa.text("INSERT INTO idempotency_records(id,user_id,operation_type,idempotency_key,input_hash,operation_id,expires_at,response_status,response_body) VALUES(:id,:uid,:ns,:key,:hash,:op,clock_timestamp()+interval '7 days',200,CAST(:body AS jsonb))"),dict(id=uuid4(),uid=uid,ns=namespace,key=key,hash=digest,op=op['id'],body=json.dumps(result)))
    return result

async def _capability(c,capability,domain):
    row=await _one(c,"SELECT e.* FROM capability_entries e JOIN capability_publications p ON p.id=e.publication_id WHERE p.state='active' AND e.capability=:cap AND e.domain_key=:domain ORDER BY p.published_at DESC LIMIT 1",dict(cap=capability,domain=domain))
    return row and row['status']=='recommendation_enabled'

async def validate_task_budget_on(c,uid,requirement_revision_id,total=None):
    rev=await _owned(c,'requirement_revisions',uid,requirement_revision_id)
    req=await _owned(c,'requirements',uid,rev['requirement_id'])
    if req['current_revision_id']!=rev['id']:raise StateError('TASK_REVISION_CONFLICT','需求已更新')
    tid=req.get('task_id')
    if not tid:return None
    task=await _owned(c,'conversation_tasks',uid,tid)
    if task['requirement_id']!=req['id'] or task['state'] in {'unavailable','archived'} or not await _capability(c,task['capability'],task['domain_key']):
        raise StateError('CAPABILITY_UNAVAILABLE','该任务当前不能执行')
    allocation=await _one(c,"SELECT a.*,g.current_revision_id FROM budget_allocations a JOIN budget_group_revisions v ON v.id=a.budget_group_revision_id JOIN budget_groups g ON g.id=v.budget_group_id WHERE a.task_id=:tid AND g.state='active' AND g.current_revision_id=v.id FOR SHARE OF g",{'tid':tid})
    if allocation:
        if allocation['requirement_revision_id']!=rev['id'] or rev.get('budget_group_revision_id')!=allocation['current_revision_id']:
            raise StateError('BUDGET_REVISION_CONFLICT','预算分配已更新，请重新确认需求')
        if total is not None and total>allocation['limit_minor']:raise StateError('BUDGET_EXCEEDED','结果超过本任务预算',422)
    elif rev.get('budget_group_revision_id') is not None:
        raise StateError('BUDGET_REVISION_CONFLICT','该需求所属预算已失效')
    return task

async def publish_pc_result_on(c,uid,version):
    operation=await _owned(c,'operations',uid,version['operation_id'])
    if operation.get('effect_policy','apply_current') not in {'apply_current','save_only'}:
        raise StateError('FORBIDDEN','当前运行仅允许只读分析',403)
    historical=None
    if operation.get('actor_type')=='automation' and operation.get('effect_policy')=='save_only':
        from app.infrastructure.persistence.automation_context import validate_save_only_context_on
        run=await _owned(c,'runs',uid,version['run_id'])
        historical=await validate_save_only_context_on(c,uid,run,operation,
            expected_requirement_revision_id=version['requirement_revision_id'],
            expected_build_version_id=version['parent_build_version_id'])
    if historical is not None:
        task=await _owned(c,'conversation_tasks',uid,run['task_id']) if run.get('task_id') else None
    else:
        task=await validate_task_budget_on(c,uid,version['requirement_revision_id'],version['new_purchase_total_minor'])
    if task is None:return None
    old=await _one(c,'SELECT * FROM recommendation_results WHERE build_version_id=:vid',{'vid':version['id']})
    if old:return old
    rev=await _owned(c,'requirement_revisions',uid,version['requirement_revision_id'])
    result=await _insert(c,'recommendation_results',dict(user_id=uid,conversation_id=task['conversation_id'],task_id=task['id'],requirement_revision_id=rev['id'],operation_id=version['operation_id'],run_id=version['run_id'],result_key='pc-build',result_type='pc_build',build_version_id=version['id'],budget_group_revision_id=rev.get('budget_group_revision_id'),title=task['title'],purchase_total_minor=version['new_purchase_total_minor'],currency=version['currency'],pricing_mode=version['pricing_mode'],completeness='complete' if version['new_purchase_total_minor'] is not None else 'partial',presentation_schema_version='pc-build-v1'))
    if operation.get('effect_policy','apply_current') != 'save_only':
        await c.execute(sa.text("UPDATE conversation_tasks SET current_result_id=:rid,state='completed',version_number=version_number+1,updated_at=clock_timestamp() WHERE id=:tid"),dict(rid=result['id'],tid=task['id']))
    return result

async def _revise_shared_requirement_on(c,uid,rid,expected,draft,source):
    """M2/clarification/M6 entry: revise the entire allocation graph atomically."""
    from app.domain.multitask_contracts import BudgetRevise
    from app.infrastructure.persistence.user_state import validate_requirement
    req=await _owned(c,'requirements',uid,rid)
    if not req.get('task_id'):return None
    allocation=await _one(c,"SELECT a.*,v.budget_group_id FROM budget_allocations a JOIN budget_group_revisions v ON v.id=a.budget_group_revision_id JOIN budget_groups g ON g.current_revision_id=v.id WHERE a.task_id=:tid AND g.state='active'",{'tid':req['task_id']})
    if not allocation:return None
    if source is None:raise StateError('INVALID_ARGUMENT','共同预算需求修改需要本会话来源消息',422)
    await _message(c,uid,source,req['conversation_id'])
    await validate_requirement(c,uid,draft,req['conversation_id'])
    if req['current_revision_id']!=expected:raise StateError('TASK_REVISION_CONFLICT','需求已更新')
    revision=await _owned(c,'budget_group_revisions',uid,allocation['budget_group_revision_id'])
    if draft.budget_minor!=allocation['limit_minor'] or draft.currency!=revision['currency'] or draft.pricing_mode!=revision['pricing_mode']:
        raise StateError('BUDGET_SCOPE_AMBIGUOUS','调整共同预算请明确修改分配，不能直接覆盖任务上限',422)
    allocations=await _all(c,'SELECT * FROM budget_allocations WHERE budget_group_revision_id=:id',{'id':revision['id']})
    params=BudgetRevise(source_message_id=source,expected_budget_group_revision_id=revision['id'],total_limit_minor=revision['total_limit_minor'],unallocated_minor=revision['unallocated_minor'],fixed_cost_minor=revision['cost_scope'].get('fixed_cost_minor',0),currency=revision['currency'],pricing_mode=revision['pricing_mode'],allocations=[dict(task_id=a['task_id'],expected_requirement_revision_id=a['requirement_revision_id'],limit_minor=a['limit_minor'],locked_by_user=a['locked_by_user']) for a in allocations])
    await PostgresMultitask(None)._budget_on(c,uid,revision['budget_group_id'],params,{str(req['task_id']):draft.model_dump(mode='json')})
    req=await _owned(c,'requirements',uid,rid)
    return await _owned(c,'requirement_revisions',uid,req['current_revision_id'])

class PostgresMultitask:
    def __init__(self,engine):self.engine=engine

    async def create_task(self,uid,cid,data,key):
        async with self.engine.begin() as c:
            async def action(op):
                await _owned(c,'conversations',uid,cid,True);await _message(c,uid,data.source_message_id,cid)
                capability='pc_diy' if data.domain_key=='pc_tower' else 'keyboard_custom' if data.domain_key=='keyboard_custom' else 'single_device'
                ready=await _capability(c,capability,data.domain_key);rid=data.requirement_id;tid=uuid4()
                if data.requirement_id and data.draft is not None:raise StateError('INVALID_ARGUMENT','绑定已有需求时不能同时提交新需求',422)
                if rid:
                    req=await _owned(c,'requirements',uid,rid,True)
                    if req['conversation_id']!=cid or req.get('task_id') or req.get('budget_group_revision_id') or not ready:raise StateError('TASK_SCOPE_AMBIGUOUS','需求不能绑定到该任务')
                elif ready:
                    req=await _insert(c,'requirements',dict(user_id=uid,conversation_id=cid,state='active',domain_key='pc_tower',task_id=tid))
                    rid=req['id'];await append_revision_locked(c,uid,rid,None,data.draft or RequirementDraft(),data.source_message_id)
                task=await _insert(c,'conversation_tasks',dict(id=tid,user_id=uid,conversation_id=cid,task_key=str(uuid4()),title=data.title,capability=capability,domain_key=data.domain_key,task_kind=data.task_kind,requirement_id=rid,state='ready' if ready else 'unavailable',version_number=1,source_message_id=data.source_message_id))
                if rid:await c.execute(sa.text('UPDATE requirements SET task_id=:tid WHERE id=:rid'),dict(tid=task['id'],rid=rid))
                await outbox(c,'task.created',task['id'],{'task_id':str(task['id'])})
                return task
            return await _idem(c,uid,'task.create',key,dict(conversation_id=str(cid),input=data.model_dump(mode='json')),action)

    async def tasks(self,uid,cid):
        async with self.engine.connect() as c:
            await _owned(c,'conversations',uid,cid)
            return await _all(c,'SELECT * FROM conversation_tasks WHERE conversation_id=:cid AND user_id=:uid ORDER BY created_at,id',dict(cid=cid,uid=uid))

    async def focus(self,uid,cid,data):
        async with self.engine.begin() as c:
            conv=await _owned(c,'conversations',uid,cid,True);task=await _owned(c,'conversation_tasks',uid,data.task_id)
            if task['conversation_id']!=cid:raise StateError('NOT_FOUND','资源不存在',404)
            if conv['focus_version']!=data.expected_focus_version:raise StateError('TASK_REVISION_CONFLICT','当前任务已变化')
            return await _one(c,'UPDATE conversations SET focused_task_id=:tid,focus_version=focus_version+1 WHERE id=:cid RETURNING *',dict(tid=data.task_id,cid=cid))

    async def task_state(self,uid,tid):
        async with self.engine.connect() as c:
            task=await _owned(c,'conversation_tasks',uid,tid)
            req=await _owned(c,'requirements',uid,task['requirement_id']) if task['requirement_id'] else None
            return dict(task=task,requirement=req,revision=await _owned(c,'requirement_revisions',uid,req['current_revision_id']) if req else None,result=await _owned(c,'recommendation_results',uid,task['current_result_id']) if task['current_result_id'] else None)

    async def budget(self,uid,data,key):return await self._budget(uid,None,data,key)
    async def revise_budget(self,uid,gid,data,key):return await self._budget(uid,gid,data,key)

    async def _budget(self,uid,gid,data,key,draft_overrides=None,idem_payload=None,idem_namespace=None):
        async with self.engine.begin() as c:
            async def action(op):return await self._budget_on(c,uid,gid,data,draft_overrides)
            payload=idem_payload or dict(group_id=str(gid) if gid else None,input=data.model_dump(mode='json'),draft_overrides=draft_overrides)
            return await _idem(c,uid,idem_namespace or ('budget.revise' if gid else 'budget.create'),key,payload,action)

    async def _budget_on(self,c,uid,gid,data,draft_overrides=None):
        if gid:
            group=await _owned(c,'budget_groups',uid,gid,True);cid=group['conversation_id']
            if group['current_revision_id']!=data.expected_budget_group_revision_id:raise StateError('BUDGET_REVISION_CONFLICT','共同预算已更新')
            prior=await _owned(c,'budget_group_revisions',uid,group['current_revision_id'])
        else:
            cid=data.conversation_id;await _owned(c,'conversations',uid,cid,True)
            group=await _insert(c,'budget_groups',dict(user_id=uid,conversation_id=cid,state='active'));prior=None
        await _message(c,uid,data.source_message_id,cid)
        tasks=[]
        for a in sorted(data.allocations,key=lambda a:str(a.task_id)):
            task=await _owned(c,'conversation_tasks',uid,a.task_id,True)
            if task['conversation_id']!=cid or task['state']=='archived':
                raise StateError('CAPABILITY_UNAVAILABLE','任务尚未具备可分配预算的需求',422)
            other=await _one(c,"SELECT g.id FROM budget_allocations a JOIN budget_group_revisions v ON v.id=a.budget_group_revision_id JOIN budget_groups g ON g.current_revision_id=v.id WHERE a.task_id=:tid AND g.state='active' AND g.id<>:gid",dict(tid=task['id'],gid=group['id']))
            if other:raise StateError('BUDGET_SCOPE_AMBIGUOUS','任务已属于其他共同预算')
            if task['requirement_id'] is None:
                if a.expected_requirement_revision_id is not None:raise StateError('TASK_REVISION_CONFLICT','该任务尚无需求修订')
                tasks.append((a,task,None,None));continue
            req=await _owned(c,'requirements',uid,task['requirement_id'],True)
            if req['current_revision_id']!=a.expected_requirement_revision_id:raise StateError('TASK_REVISION_CONFLICT','需求已更新')
            rev=await _owned(c,'requirement_revisions',uid,req['current_revision_id'])
            if rev['pricing_mode']!=data.pricing_mode or rev['currency']!=data.currency:raise StateError('MIXED_CURRENCY','预算币种或价格性质不一致',422)
            tasks.append((a,task,req,rev))
        if prior:
            old_tasks=await _all(c,'SELECT task_id FROM budget_allocations WHERE budget_group_revision_id=:rid',{'rid':prior['id']})
            removed={r['task_id'] for r in old_tasks}-{a.task_id for a in data.allocations}
            exits={e.task_id:e for e in data.detach_allocations}
            if removed!=set(exits):raise StateError('BUDGET_SCOPE_AMBIGUOUS','移出任务必须明确声明解除预算绑定',422)
            for tid in sorted(removed,key=str):
                task=await _owned(c,'conversation_tasks',uid,tid,True)
                if task['requirement_id'] is None:
                    if exits[tid].expected_requirement_revision_id is not None:raise StateError('TASK_REVISION_CONFLICT','未开放任务无需求修订')
                    continue
                req=await _owned(c,'requirements',uid,task['requirement_id'],True)
                if req['current_revision_id']!=exits[tid].expected_requirement_revision_id:raise StateError('TASK_REVISION_CONFLICT','移出任务需求已更新')
                old=await _owned(c,'requirement_revisions',uid,req['current_revision_id'])
                detached=await _insert(c,'requirement_revisions',dict(user_id=uid,requirement_id=req['id'],revision_number=old['revision_number']+1,supersedes_id=old['id'],source_message_id=data.source_message_id,capability=old['capability'],pricing_mode=old['pricing_mode'],budget_minor=old['budget_minor'],currency=old['currency'],payload=old['payload'],payload_schema_version=old['payload_schema_version'],field_provenance=old['field_provenance'],input_hash=old['input_hash'],task_id=tid,domain_key=task['domain_key'],budget_group_revision_id=None))
                await c.execute(sa.text('UPDATE requirements SET current_revision_id=:rid,budget_group_revision_id=NULL WHERE id=:id'),dict(rid=detached['id'],id=req['id']))
        revision=await _insert(c,'budget_group_revisions',dict(user_id=uid,conversation_id=cid,budget_group_id=group['id'],revision_number=prior['revision_number']+1 if prior else 1,supersedes_id=prior['id'] if prior else None,source_message_id=data.source_message_id,currency=data.currency,total_limit_minor=data.total_limit_minor,unallocated_minor=data.unallocated_minor,pricing_mode=data.pricing_mode,schema_version='purchase-budget-v1',cost_scope={'purpose':prior['cost_scope'].get('purpose') if prior else data.purpose,'fixed_cost_minor':data.fixed_cost_minor,'owned_items_distinct_confirmed':data.owned_items_distinct_confirmed,'confirmation_source_message_id':str(data.source_message_id) if data.owned_items_distinct_confirmed else None},allocation_policy_ref='explicit-user-v1',input_hash=canonical_hash(data)))
        allocations=[]
        for a,task,req,old in tasks:
            if req is None:
                allocations.append(await _insert(c,'budget_allocations',dict(user_id=uid,conversation_id=cid,budget_group_revision_id=revision['id'],task_id=task['id'],requirement_revision_id=None,limit_minor=a.limit_minor,source_kind='explicit_user',source_message_id=data.source_message_id,locked_by_user=a.locked_by_user,explanation='用户明确分配；该品类尚未开放推荐')))
                continue
            payload=dict((draft_overrides or {}).get(str(task['id']),old['payload']));payload['budget_minor']=a.limit_minor
            provenance=dict(payload['field_provenance'])
            if str(task['id']) in (draft_overrides or {}):
                for field in payload.keys()-{'field_provenance'}:
                    if payload.get(field)!=old['payload'].get(field):
                        existing=provenance.get('/'+field,{})
                        if existing.get('source_kind')!='clarification' or existing.get('message_id')!=str(data.source_message_id):
                            provenance['/'+field]={'source_kind':'explicit_user','message_id':str(data.source_message_id),'reason':'task_requirement_revision'}
            provenance['/budget_minor']={'source_kind':'explicit_user','message_id':str(data.source_message_id),'reason':'shared_purchase_allocation'};payload['field_provenance']=provenance
            new=await _insert(c,'requirement_revisions',dict(user_id=uid,requirement_id=req['id'],revision_number=old['revision_number']+1,supersedes_id=old['id'],source_message_id=data.source_message_id,capability=old['capability'],pricing_mode=old['pricing_mode'],budget_minor=a.limit_minor,currency=old['currency'],payload=payload,payload_schema_version=old['payload_schema_version'],field_provenance=provenance,input_hash=canonical_hash(payload),task_id=task['id'],domain_key=task['domain_key'],budget_group_revision_id=revision['id']))
            await c.execute(sa.text('UPDATE requirements SET current_revision_id=:rid,budget_group_revision_id=:gid WHERE id=:id'),dict(rid=new['id'],gid=revision['id'],id=req['id']))
            allocations.append(await _insert(c,'budget_allocations',dict(user_id=uid,conversation_id=cid,budget_group_revision_id=revision['id'],task_id=task['id'],requirement_revision_id=new['id'],limit_minor=a.limit_minor,source_kind='explicit_user',source_message_id=data.source_message_id,locked_by_user=a.locked_by_user,explanation='用户明确分配')))
        await c.execute(sa.text('UPDATE budget_groups SET current_revision_id=:rid,updated_at=clock_timestamp() WHERE id=:id'),dict(rid=revision['id'],id=group['id']))
        await outbox(c,'purchase_budget.revised',group['id'],{'revision_id':str(revision['id'])})
        return dict(group_id=group['id'],revision=revision,allocations=allocations)

    async def revise_task_requirement(self,uid,tid,data,key):
        async with self.engine.begin() as c:
            async def action(op):
                task=await _owned(c,'conversation_tasks',uid,tid)
                if not task['requirement_id'] or not await _capability(c,task['capability'],task['domain_key']):
                    raise StateError('CAPABILITY_UNAVAILABLE','该品类尚未开放推荐',422)
                return await append_revision_locked(c,uid,task['requirement_id'],data.expected_requirement_revision_id,data.draft,data.source_message_id)
            return await _idem(c,uid,'task.requirement.revise',key,dict(task_id=str(tid),input=data.model_dump(mode='json')),action)

    async def results(self,uid,cid):
        async with self.engine.connect() as c:
            await _owned(c,'conversations',uid,cid)
            rows=await _all(c,'SELECT * FROM recommendation_results WHERE user_id=:uid AND conversation_id=:cid ORDER BY created_at DESC,id LIMIT 100',dict(uid=uid,cid=cid))
            return [await result_projection(c,uid,row) for row in rows]

    async def result(self,uid,rid):
        from app.infrastructure.persistence.user_state import version_read
        async with self.engine.connect() as c:
            row=await _owned(c,'recommendation_results',uid,rid)
            row['detail']=await version_read(c,uid,row['build_version_id']) if row['result_type']=='pc_build' else await _owned(c,'selection_versions',uid,row['selection_version_id'])
            return await result_projection(c,uid,row)

    async def group_result(self,uid,data,key):
        async with self.engine.begin() as c:
            async def action(op):
                group=await _owned(c,'budget_groups',uid,data.budget_group_id,True)
                if group['current_revision_id']!=data.budget_group_revision_id or group['current_result_version_id']!=data.expected_result_version_id:raise StateError('BUDGET_REVISION_CONFLICT','共同预算或组合结果已变化')
                revision=await _owned(c,'budget_group_revisions',uid,data.budget_group_revision_id)
                if revision['cost_scope'].get('purpose')!='simultaneous_purchase':raise StateError('BUDGET_SCOPE_AMBIGUOUS','请先确认这些结果是否需要同时购买',422)
                allocations=await _all(c,'SELECT * FROM budget_allocations WHERE budget_group_revision_id=:id',{'id':revision['id']});limits={r['task_id']:r for r in allocations}
                rows=[];seen=set();owned_tasks={};confirmation_items=[];known=revision['cost_scope'].get('fixed_cost_minor',0)
                for rid in data.result_ids:
                    row=await _owned(c,'recommendation_results',uid,rid)
                    if row['task_id'] not in limits or row['task_id'] in seen:raise StateError('INVALID_ARGUMENT','结果归属错误或同任务重复采用',422)
                    allocation=limits[row['task_id']]
                    if row['requirement_revision_id']!=allocation['requirement_revision_id'] or row['budget_group_revision_id']!=revision['id']:raise StateError('BUDGET_REVISION_CONFLICT','结果不适用当前预算分配')
                    if row['currency']!=revision['currency'] or row['pricing_mode']!=revision['pricing_mode']:raise StateError('MIXED_CURRENCY','结果币种或价格性质不一致',422)
                    await validate_task_budget_on(c,uid,row['requirement_revision_id'],row['purchase_total_minor'])
                    if row['purchase_total_minor'] is not None:known+=row['purchase_total_minor']
                    if row['build_version_id']:
                        owned_products=await _all(c,"SELECT DISTINCT product_id FROM build_items WHERE build_version_id=:vid AND acquisition='owned' AND installed_quantity>0",{'vid':row['build_version_id']})
                        for product in owned_products:
                            prior_task=owned_tasks.get(product['product_id'])
                            if prior_task is not None and not revision['cost_scope'].get('owned_items_distinct_confirmed',False):
                                confirmation_items.append('请确认不同配置中复用的同型号配件分别拥有足够数量，可同时安装。')
                            owned_tasks[product['product_id']]=row['task_id']
                    seen.add(row['task_id']);rows.append(row)
                complete=not confirmation_items and seen==set(limits) and all(r['purchase_total_minor'] is not None and r['completeness']=='complete' for r in rows)
                if known>revision['total_limit_minor'] or known>MAX_SAFE_MINOR:raise StateError('BUDGET_EXCEEDED','组合结果超过总预算',422)
                previous=await _owned(c,'group_result_versions',uid,group['current_result_version_id']) if group['current_result_version_id'] else None
                result=await _insert(c,'group_result_versions',dict(user_id=uid,conversation_id=group['conversation_id'],budget_group_id=group['id'],budget_group_revision_id=revision['id'],version_number=previous['version_number']+1 if previous else 1,parent_version_id=previous['id'] if previous else None,operation_id=op,currency=revision['currency'],pricing_mode=revision['pricing_mode'],known_purchase_total_minor=known,purchase_total_minor=known if complete else None,completeness='complete' if complete else 'partial',input_hash=canonical_hash(data)))
                for pos,row in enumerate(rows,1):await _insert(c,'group_result_items',dict(user_id=uid,conversation_id=group['conversation_id'],group_result_version_id=result['id'],task_id=row['task_id'],recommendation_result_id=row['id'],position=pos))
                await c.execute(sa.text('UPDATE budget_groups SET current_result_version_id=:rid WHERE id=:id'),dict(rid=result['id'],id=group['id']))
                result['confirmation_items']=list(dict.fromkeys(confirmation_items))
                return result
            return await _idem(c,uid,'group-result.create',key,data.model_dump(mode='json'),action)

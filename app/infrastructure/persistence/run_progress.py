"""Authorized, finite progress projection; never returns execution manifests."""
from uuid import UUID
from types import SimpleNamespace
import re

import sqlalchemy as sa

from app.domain.planning_contracts import ExpertResult
from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.persistence.run_state import one, owned


PROFILE_LABELS = {'evidence_research':'资料研究', 'candidate_analysis':'候选分析'}
TOOL_LABELS = {'knowledge_search':'查找资料','evidence_read':'回查原文','catalog_search':'查找候选',
    'product_read':'读取商品','price_read':'核对价格','benchmark_read':'核对性能',
    'build_read':'读取配置','build_compare':'比较版本','check_explain':'核对确认事项',
    'requirement_read':'核对本次需求','requirement_revise':'更新本次需求',
    'clarification_present':'确认必要条件','preference_update':'保存已确认偏好',
    'build_generate':'组合并核对主机配置','build_replace':'比较并更换配件','run_cancel':'停止本次任务',
    'plan_create':'整理处理步骤','plan_update':'调整处理步骤','plan_read':'核对处理进度',
    'plan_bind_result':'核对步骤结果','expert_dispatch':'安排专项核对','expert_result_read':'读取专项结果',
    'method_discover':'查找适用选购方法','method_read':'查看选购方法','method_adopt':'采用本次选购方法',
    'method_extract':'整理选购方法草稿','method_save':'保存选购方法','method_activate':'启用已确认方法'}


async def tool_activities_on(c,t,run):
    """Project audited operations, including ordinary runs without an explicit plan."""
    tools,events=t['tool_executions'],t['run_events']
    rows=(await c.execute(sa.select(tools).where(tools.c.run_id==run['id'],
        tools.c.tool_name.in_(TOOL_LABELS)).order_by(tools.c.started_at,tools.c.id).limit(80))).mappings()
    sequences={row['payload'].get('tool_call_id'):row['sequence'] for row in
        (await c.execute(sa.select(events).where(events.c.run_id==run['id'],
            events.c.kind.in_(['tool.started','tool.completed'])).order_by(events.c.sequence))).mappings()}
    items=[]
    for row in rows:
        state=('cancelled' if run['state']=='cancelled' and row['state']=='started' else
            'failed' if run['state']=='failed' and row['state']=='started' else
            'running' if row['state']=='started' else row['state'])
        items.append({'sequence':sequences.get(row['tool_call_id'],0),'tool_call_id':row['tool_call_id'],
            'tool_name':row['tool_name'],'label':TOOL_LABELS[row['tool_name']],
            'source_kind':'tool','state':state,'started_at':row['started_at'],'finished_at':row['finished_at']})
    return items


def business_activity_payload(payload):
    """Rebuild finite service-owned copy instead of trusting persisted prose."""
    from app.domain.build_progress import activity_content
    call_id=payload.get('tool_call_id')
    if (payload.get('tool_name') not in {'build_generate','build_replace'}
            or not isinstance(call_id,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',call_id)):
        return None
    if payload.get('counts') is not None and not isinstance(payload['counts'],dict):return None
    try:
        content=activity_content(payload.get('stage'),payload.get('state'),
            category=payload.get('category'),counts=payload.get('counts'))
    except (ValueError,TypeError):return None
    identity=f"{call_id}:{content['stage']}:{content.get('category') or '-'}"
    if payload.get('activity_id')!=identity:return None
    return {**content,'activity_id':identity,'tool_call_id':call_id,'tool_name':payload['tool_name'],
        **{key:payload[key] for key in ('started_at','finished_at') if key in payload}}


async def business_activities_on(c,t,run):
    events=t['run_events']
    rows=(await c.execute(sa.select(events).where(events.c.run_id==run['id'],
        events.c.kind=='business.activity').order_by(events.c.sequence.desc()).limit(240))).mappings().all()
    items={}
    for row in reversed(rows):
        value=business_activity_payload(row['payload'])
        if value is None:continue
        previous=items.get(value['activity_id'],{})
        items[value['activity_id']]={**previous,**value,'sequence':row['sequence'],
            'source_kind':'business.activity'}
    for item in items.values():
        if item['state']=='running' and run['state'] in {'failed','cancelled'}:
            item['state']=run['state']
    return list(items.values())


def model_activity_payload(payload):
    """Only public driver commentary may accompany finite model status copy."""
    identity=payload.get('activity_id')
    if (not isinstance(identity,str) or not re.fullmatch(r'[0-9a-f-]{36}:model-[1-9][0-9]*',identity)
            or payload.get('state') not in {'running','succeeded'}):return None
    state=payload['state']
    value={'activity_id':identity,'state':state,'label':'整理回答',
        'summary':'正在整理回答' if state=='running' else '已整理本步'}
    note=payload.get('public_note')
    if isinstance(note,str) and note.strip() and len(note)<=500:
        value['public_note']=note.strip()
    return {**value,**{key:payload[key] for key in ('started_at','finished_at') if key in payload}}


async def model_activities_on(c,t,run):
    events=t['run_events']
    rows=(await c.execute(sa.select(events).where(events.c.run_id==run['id'],
        events.c.kind=='model.activity').order_by(events.c.sequence.desc()).limit(120))).mappings().all()
    items={}
    for row in reversed(rows):
        value=model_activity_payload(row['payload'])
        if value is None:continue
        previous=items.get(value['activity_id'],{})
        items[value['activity_id']]={**previous,**value,'sequence':row['sequence'],'source_kind':'model.activity'}
    for item in items.values():
        if item['state']=='running' and run['state'] in {'failed','cancelled','expired','superseded'}:
            item['state']='cancelled' if run['state'] in {'cancelled','superseded'} else 'failed'
            item['summary']='本步整理已停止' if item['state']=='cancelled' else '本步整理未完成'
    return list(items.values())


async def reference_on(c, t, user_id, kind, value):
    try: identity=UUID(str(value))
    except (ValueError,TypeError):return None
    if kind=='knowledge':
        from app.infrastructure.persistence.knowledge_search import PostgresKnowledgeSearch, admitted
        rows=await PostgresKnowledgeSearch(None).rows(c,[identity])
        if not rows or not admitted(rows[0]):return None
        row=rows[0]
        return {'kind':kind,'id':str(identity),'label':row['document']['title'] or '来源资料'}
    if kind=='evidence':
        e=t['evidence_records']
        row=await one(c,sa.select(e).where(e.c.id==identity,e.c.status=='verified',
            e.c.visibility=='public',e.c.user_id.is_(None),
            sa.or_(e.c.valid_from.is_(None),e.c.valid_from<=sa.func.now()),
            sa.or_(e.c.valid_to.is_(None),e.c.valid_to>sa.func.now())))
        if row:return {'kind':kind,'id':str(identity),'label':row['source_title'] or '原始证据'}
    elif kind=='product':
        p=t['products'];row=await one(c,sa.select(p).where(p.c.id==identity,p.c.status=='catalogued'))
        if row:return {'kind':kind,'id':str(identity),'label':row['name']}
    elif kind=='build_version':
        v=t['build_versions'];row=await one(c,sa.select(v).where(v.c.id==identity,v.c.user_id==user_id))
        if row:return {'kind':kind,'id':str(identity),'label':'配置版本 '+str(row['version_number'])}
    return None


async def artifact_on(c,t,user_id,step,definition,dispatch):
    value=step['result_manifest']
    if not value:return None
    empty={'kind':definition['expected_artifact_kind'],'available':False,'summary':None,
        'claims':[],'evidence_refs':[],'conditions':[],'unresolved':[],'references':[]}
    if canonical_hash(value)!=step['result_sha256']:return empty
    references=[]
    if dispatch:
        profile=await one(c,sa.select(t['expert_profiles']).where(t['expert_profiles'].c.id==dispatch['profile_id']))
        revision=await one(c,sa.select(t['expert_profile_revisions']).where(
            t['expert_profile_revisions'].c.id==dispatch['profile_revision_id']))
        if not profile or profile['state']!='active' or not revision or revision['publication_state']!='published':return empty
        try:output=ExpertResult.model_validate(value).model_dump(mode='json')
        except ValueError:return empty
        if output['input_sha256']!=dispatch['input_sha256']:return empty
        # A removed source also invalidates copied prose. Return no stale body
        # through either a fresh GET or a previously persisted run snapshot.
        refs=set(output['evidence_refs'])
        refs.update(ref for claim in output['claims'] for ref in claim['evidence_refs'])
        refs.update(dispatch['input_manifest'].get('evidence_refs',[]))
        for ref in sorted(refs):
            item=await reference_on(c,t,user_id,'knowledge',ref)
            if item is None:return empty
            references.append(item)
        return {**empty,'available':True,'summary':output['summary'],'claims':output['claims'],
            'evidence_refs':output['evidence_refs'],'conditions':output['conditions'],
            'unresolved':output['unresolved'],'references':references}
    execution=await one(c,sa.select(t['tool_executions']).where(
        t['tool_executions'].c.id==step['source_tool_execution_id'],
        t['tool_executions'].c.run_id==step['coordinator_run_id'],t['tool_executions'].c.state=='succeeded'))
    if not execution or canonical_hash(execution['output_projection'])!=value.get('output_sha256'):return empty
    from app.application.agents.plan_artifacts import validate_plan_artifact
    revision=await owned(c,t['execution_plan_revisions'],step['plan_revision_id'],user_id)
    try:
        await validate_plan_artifact(c,t,SimpleNamespace(user_id=user_id,
            requirement_revision_id=revision['requirement_revision_id']),step,execution)
    except (StateError,ValueError):return empty
    for ref in value.get('references',[]):
        kind,key=next(((kind,key) for kind,key in [('knowledge','chunk_id'),('product','product_id'),
            ('build_version','version_id')] if key in ref),(None,None))
        if key:
            item=await reference_on(c,t,user_id,kind,ref[key])
            if item is None:return empty
            references.append(item)
    label=TOOL_LABELS.get(execution['tool_name'],'步骤产物')
    return {**empty,'available':True,'summary':label+'结果已返回','references':references}


async def progress_on(c,t,run):
    uid=run['user_id'];revision=await owned(c,t['requirement_revisions'],run['requirement_revision_id'],uid)
    requirement=await owned(c,t['requirements'],revision['requirement_id'],uid)
    current=requirement['current_revision_id']==revision['id'] and requirement['state']=='active'
    tools=await tool_activities_on(c,t,run)
    business=await business_activities_on(c,t,run)
    model=await model_activities_on(c,t,run)
    stopped={item['tool_call_id']:item['state'] for item in tools if item['state'] in {'failed','cancelled'}}
    for item in business:
        if item['state']=='running' and item['tool_call_id'] in stopped:
            item['state']=stopped[item['tool_call_id']]
    result={'run_id':run['id'],'sequence':run['next_sequence']-1,
        'requirement_revision_id':revision['id'],'current_requirement_revision_id':requirement['current_revision_id'],
        'is_current':current,'cancelled':run['state']=='cancelled','plan':None,
        'activities':sorted([*tools,*business,*model],key=lambda item:item['sequence'])}
    p=t['execution_plans'];plan=await one(c,sa.select(p).where(p.c.coordinator_run_id==run['id'],p.c.user_id==uid))
    if not plan:return result
    v=await owned(c,t['execution_plan_revisions'],plan['current_revision_id'],uid)
    s,d,r=t['plan_step_executions'],t['expert_dispatches'],t['runs']
    executions={x['step_key']:dict(x) for x in (await c.execute(sa.select(s).where(
        s.c.plan_revision_id==v['id'],s.c.plan_id==plan['id'],s.c.user_id==uid))).mappings()}
    steps=[];experts=[]
    for definition in v['steps']:
        step=executions[definition['step_key']]
        dispatch=await one(c,sa.select(d).where(d.c.plan_step_execution_id==step['id'],d.c.user_id==uid,
            d.c.coordinator_run_id==run['id']))
        artifact=await artifact_on(c,t,uid,step,definition,dispatch)
        execution={k:step[k] for k in ('id','state','adoption_state','started_at','finished_at','child_run_id',
            'source_tool_execution_id','reused_from_step_execution_id')}
        execution.update(artifact=artifact,current_adoption=bool(current and run['state']!='cancelled'
            and step['adoption_state']=='accepted' and artifact and artifact['available']))
        steps.append({**{k:definition[k] for k in ('step_key','title','description','execution_kind',
            'required','depends_on','expected_artifact_kind')},'execution':execution})
        if dispatch:
            child=await owned(c,r,dispatch['child_run_id'],uid)
            events=t['run_events']
            activities=[{'sequence':x['sequence'],**{k:x['payload'][k] for k in
                ('source_run_id','source_sequence','source_tool_execution_id','source_kind','phase','state',
                 'tool_name','label') if k in x['payload']},'kind':x['kind']} for x in
                (await c.execute(sa.select(events).where(events.c.run_id==run['id'],events.c.kind=='expert.activity',
                    events.c.payload['dispatch_id'].astext==str(dispatch['id'])).order_by(events.c.sequence.desc()).limit(20))).mappings()]
            scheduled=child['scheduler_state']
            experts.append({'dispatch_id':dispatch['id'],'step_execution_id':step['id'],'child_run_id':child['id'],
                'profile_key':definition.get('profile_key'),'label':PROFILE_LABELS.get(definition.get('profile_key'),'资料助手'),
                **{k:child[k] for k in ('state','phase','started_at','finished_at')},
                'scheduler_status':'finished' if child['state'] in {'succeeded','failed','cancelled'} else
                    'queued' if child['state']=='queued' or scheduled=='waiting' else 'running',
                'activities':list(reversed(activities))})
    result['plan']={**{k:plan[k] for k in ('id','state','current_revision_id')},
        **{k:v[k] for k in ('revision_number','goal','change_reason')},'steps':steps,'experts':experts}
    return result

"""M7 read projections and authenticated durable-event streaming.

Subscriptions never create, resume or cancel execution. PostgreSQL is the cursor
authority; a network disconnect only closes this reader.
"""
import asyncio
import hashlib
import json
import mimetypes
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, StreamingResponse

from app.config import load_settings
from app.domain.state_contracts import StateError
from app.domain.agent_contracts import safe_agent_failure_code
from app.infrastructure.persistence.run_state import TERMINAL, owned, tables, source_message_id_column
from app.presentation.state import owner

router = APIRouter(prefix='/v1', tags=['runtime'])
PUBLICATION_ACTION_LABELS={'skill.publication.submit':'提交审核','skill.publication.approve':'审核通过',
    'skill.publication.reject':'审核驳回','skill.publication.publish':'发布',
    'skill.publication.withdraw':'撤回','skill.publication.block':'安全限制'}


def public_run_error(error):
    """Explain owned failure codes without reflecting provider/exception text."""
    if not isinstance(error,dict):return None
    code=safe_agent_failure_code(error.get('code'))
    messages={
        'MODEL_GRANT_CLOSED':'本次模型使用授权已到期或未开启，暂未生成回答。请重新开启后再试。',
        'MODEL_GRANT_INVALID':'本次模型使用授权不可用，暂未生成回答。请确认后再试。',
        'MODEL_GRANT_SCOPE_DENIED':'当前模型使用授权不包含本次操作，暂未生成回答。',
        'MODEL_CALLS_PAUSED':'模型调用当前已暂停，暂未生成回答。',
        'MODEL_NOT_CONFIGURED':'对话模型尚未配置，暂未生成回答。',
        'COST_LIMIT':'本次模型调用额度不足，暂未完成处理。请确认额度后再试。',
        'MODEL_BUDGET_EXHAUSTED':'本次处理已达到模型调用次数上限，请缩小问题范围后重试。',
        'MODEL_TIMEOUT':'模型响应超时，本次处理未完成，可以稍后重试。',
        'DEADLINE_EXCEEDED':'本次处理已达到执行时限，已完成的内容会保留，可以从这里继续。',
        'DEPENDENCY_UNAVAILABLE':'所需服务暂时不可用，本次处理未完成，可以稍后重试。',
        'MODEL_TRANSPORT_ERROR':'暂时无法连接模型服务，可以稍后重试。',
        'DEPENDENCY_CIRCUIT_OPEN':'所需服务暂时不可用，请稍后重试。',
        'MODEL_RESPONSE_INVALID':'模型返回的内容未通过校验，暂未生成可用回答，可以重试。',
        'BUILD_TARGET_UNAVAILABLE':'本次未能生成新配置。若要调整已有方案，请从该方案重新发起。',
        'BUILD_REVISION_TARGET_UNAVAILABLE':'需求已更新，配置未更新。请打开原方案，从当前版本重新发起调整。',
        'BUILD_REVISION_RESULT_REQUIRED':'需求已更新，配置未更新。可以从这里继续，沿用本次已经确认的要求。',
        'KNOWLEDGE_EVIDENCE_REQUIRED':'本次尚未取得可引用资料，暂未完成回答，可以重试。',
        'KNOWLEDGE_RETRIEVAL_FAILED':'资料检索暂未完成，本次尚未形成回答，可以稍后重试。',
    }
    return {'code':code,'public_message':messages.get(code,'本次处理未完成，请稍后重试。')}


def public_run(row, *, now=None):
    names = ('id','conversation_id','task_id','operation_id','state','phase','created_at',
             'started_at','finished_at','requirement_revision_id','result_ref','result_payload',
             'error','next_sequence','parent_run_id','resume_from_run_id','source_message_id','run_kind')
    value = {key: row.get(key) for key in names}
    value['error']=public_run_error(row.get('error'))
    state, scheduled = row.get('state'), row.get('scheduler_state')
    status = ('finished' if state in TERMINAL else 'waiting_user' if state=='waiting_user'
        else 'waiting_expert' if scheduled=='parked' else 'queued' if scheduled=='waiting' or state=='queued'
        else 'running')
    waited = row.get('queue_wait_ms') or 0
    if status=='queued' and row.get('queue_entered_at'):
        waited += max(0, int(((now or datetime.now(timezone.utc))-row['queue_entered_at']).total_seconds()*1000))
    actions = ['answer_clarification','cancel'] if state=='waiting_user' else ['cancel'] if state not in TERMINAL else []
    if state in {'failed','cancelled'}:actions.append('continue')
    if row.get('result_ref'):actions.append('view_result')
    value.update(scheduler_status=status,
        workload_label='复杂任务' if row.get('workload_class')=='heavy' else '标准任务',
        queued_since=row.get('first_queued_at'),queue_wait_ms=waited,
        queue_deadline_at=row.get('queue_deadline_at'),next_retry_at=None,allowed_next_actions=actions)
    return value


def public_event(row):
    # No hidden model text, tool arguments, lease identity or internal checkpoint.
    names = ('phase','state','result_ref','build_version_id','clarification_id',
             'question_key','reason','question_schema','child_run_id','step_key',
             'plan_id','revision_id','dispatch_id','step_execution_id',
             'scheduler_status','queue_wait_ms','queued_since','queue_deadline_at',
             'next_retry_at','allowed_next_actions','code','plan_revision_id',
             'source_run_id','source_sequence','source_tool_execution_id','source_kind','tool_name','label',
             'tool_call_id','started_at','finished_at')
    payload = row.get('payload') or {}
    value={key:payload[key] for key in names if key in payload}
    if row['kind']=='business.activity':
        from app.infrastructure.persistence.run_progress import business_activity_payload
        value=business_activity_payload(payload) or {}
    elif row['kind']=='model.text.delta':
        import re
        message_id,delta=payload.get('message_id'),payload.get('delta')
        value=({'message_id':message_id,'delta':delta,'tentative':True}
            if isinstance(message_id,str) and re.fullmatch(r'[0-9a-f-]{36}:model-[1-9][0-9]*',message_id)
            and isinstance(delta,str) and 0<len(delta)<=1000 and payload.get('tentative') is True else {})
    elif row['kind']=='model.activity':
        from app.infrastructure.persistence.run_progress import model_activity_payload
        value=model_activity_payload(payload) or {}
    elif row['kind']=='run.finished' and payload.get('error_code'):
        value['error']=public_run_error({'code':payload['error_code']})
    return {'type':'CUSTOM','name':row['kind'],'value':value,
            'run_id':str(row['run_id']),'sequence':row['sequence'],'kind':row['kind'],'payload':value}


def sse(event, payload, sequence=None):
    prefix = f'id: {sequence}\n' if sequence is not None else ''
    return prefix + f'event: {event}\ndata: ' + json.dumps(jsonable_encoder(payload), ensure_ascii=False) + '\n\n'


async def event_stream(request, service, user_id, run_id, after, *, interval=.2, heartbeat=15):
    cursor, idle = after, 0
    while not await request.is_disconnected():
        rows = await service.events(user_id, run_id, after=cursor)
        for row in rows:
            cursor = row['sequence']
            yield sse('run.event', public_event(row), cursor)
        run = await service.get_run(user_id, run_id)
        if run['state'] in TERMINAL | {'waiting_user'} and cursor >= run['next_sequence'] - 1:
            snapshot=public_run(run)
            snapshot['progress']=await service.store.progress(user_id,run_id)
            if snapshot['progress']['sequence']>cursor:
                continue
            yield sse('run.snapshot', snapshot)
            return
        if rows:
            idle = 0
            continue
        idle += interval
        if idle >= heartbeat:
            yield ': heartbeat\n\n'
            idle = 0
        await asyncio.sleep(interval)


@router.get('/conversations/{conversation_id}/runs')
async def conversation_runs(conversation_id: UUID, request: Request, user=Depends(owner)):
    store = request.app.state.run_state_service.store
    async with store.engine.connect() as c:
        await owned(c, tables()['conversations'], conversation_id, user['id'])
        t = tables()['runs']
        source=source_message_id_column(t,user['id'])
        rows = (await c.execute(sa.select(t,source).where(t.c.user_id==user['id'],
            t.c.conversation_id==conversation_id).order_by(t.c.created_at.desc(),t.c.id).limit(100))).mappings()
        return {'items': [public_run(dict(row)) for row in rows]}


@router.get('/conversations/{conversation_id}/budget-groups')
async def budget_groups(conversation_id: UUID,request: Request,user=Depends(owner)):
    from app.infrastructure.db.schema import metadata
    engine=request.app.state.run_state_service.store.engine
    t=metadata.tables
    async with engine.connect() as c:
        await owned(c,t['conversations'],conversation_id,user['id'])
        g=t['budget_groups'];revs=t['budget_group_revisions'];a=t['budget_allocations']
        groups=(await c.execute(sa.select(g).where(g.c.conversation_id==conversation_id,
            g.c.user_id==user['id'],g.c.state=='active').order_by(g.c.created_at,g.c.id))).mappings().all()
        items=[]
        for row in groups:
            revision=await owned(c,revs,row['current_revision_id'],user['id'])
            allocations=(await c.execute(sa.select(a).where(a.c.user_id==user['id'],
                a.c.budget_group_revision_id==revision['id']).order_by(a.c.created_at,a.c.id))).mappings()
            items.append({'group':dict(row),'revision':revision,'allocations':[dict(x) for x in allocations]})
        return {'items':items}


@router.get('/runs/{run_id}/stream')
async def stream(run_id: UUID, request: Request, after: int=Query(0,ge=0),
        last_event_id: str | None=Header(None,alias='Last-Event-ID'), user=Depends(owner)):
    if last_event_id is not None:
        if not last_event_id.isdigit() or len(last_event_id)>19: raise StateError('INVALID_ARGUMENT','事件游标无效',422)
        after=max(after,int(last_event_id))
    service=request.app.state.run_state_service
    # Validate ownership and cursor before sending HTTP 200 stream headers.
    await service.events(user['id'],run_id,after=after)
    return StreamingResponse(event_stream(request,service,user['id'],run_id,after),media_type='text/event-stream',
        headers={'Cache-Control':'no-cache, no-transform','X-Accel-Buffering':'no'})


@router.get('/runs/{run_id}/progress')
async def run_progress(run_id: UUID,request: Request,response: Response,user=Depends(owner)):
    response.headers['Cache-Control']='private, no-store'
    return await request.app.state.run_state_service.store.progress(user['id'],run_id)


@router.get('/runs/{run_id}/clarifications')
async def clarifications(run_id: UUID,request: Request,user=Depends(owner)):
    store=request.app.state.run_state_service.store
    await store.get_run(user['id'],run_id)
    async with store.engine.connect() as c:
        t=tables()['clarifications']
        rows=(await c.execute(sa.select(t).where(t.c.user_id==user['id'],t.c.run_id==run_id,t.c.state=='open')
            .order_by(t.c.created_at,t.c.id))).mappings()
        return {'items':[{key:r[key] for key in ('id','reason','question_key','question_schema','requirement_revision_id')} for r in rows]}


def checked_content_path(reference, root):
    root=Path(root).resolve()
    value=Path(reference)
    if not value.is_absolute():
        parts=value.parts
        if parts and parts[0]=='data':value=Path(*parts[1:])
        value=root/value
    resolved=value.resolve()
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise StateError('NOT_FOUND','归档文件不可用',404)
    return resolved


def content_media(path, mime=None):
    media=mime or mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    return 'application/octet-stream' if media=='image/svg+xml' else media


def archive_metadata(reference, digest):
    path=checked_content_path(reference,load_settings().content_root)
    if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
        raise StateError('DATA_INCONSISTENCY','原始归档校验未通过',409)
    return {'content_sha256':digest,'source_mime_type':content_media(path),'source_bytes':path.stat().st_size}


def content_response(reference, digest, mime=None):
    archive_metadata(reference,digest)
    path=checked_content_path(reference,load_settings().content_root)
    media=content_media(path,mime)
    return FileResponse(path,media_type=media,content_disposition_type='inline',filename=path.name,
        headers={'X-Content-Type-Options':'nosniff',
                 'Content-Security-Policy':"sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'",
                 'ETag':f'"{digest}"','X-Content-SHA256':digest,
                 'Cache-Control':'private, max-age=300'})


@router.get('/media/{asset_id}/content')
async def media_content(asset_id: UUID, request: Request):
    from app.infrastructure.db.schema import media_assets, product_images, products
    repository=request.app.state.catalog_read_service.repository
    async with repository.engine.connect() as c:
        row=(await c.execute(sa.select(media_assets).join(product_images,product_images.c.asset_id==media_assets.c.id)
            .join(products,products.c.id==product_images.c.product_id)
            .where(media_assets.c.id==asset_id,products.c.status=='catalogued').limit(1))).mappings().first()
        if row is None:raise StateError('NOT_FOUND','图片不存在',404)
        return content_response(row['file_key'],row['sha256'],row['mime_type'])


async def knowledge_row(request, chunk_id):
    from app.infrastructure.persistence.knowledge_search import PostgresKnowledgeSearch, admitted
    engine=request.app.state.run_state_service.store.engine
    repository=PostgresKnowledgeSearch(engine)
    # Exact published-source reads do not execute search. A missing dictionary or
    # vector index must not prevent opening an otherwise authorized citation.
    async with engine.connect() as c:
        rows=await repository.rows(c,[chunk_id])
        if not rows or not admitted(rows[0]) or not rows[0]['locator']:
            raise StateError('NOT_FOUND','该原文当前不可引用',404)
        row=rows[0]
        archive_metadata(row['evidence']['content_ref'],row['evidence']['content_sha256'])
        return row


@router.get('/knowledge/{chunk_id}')
async def knowledge_detail(chunk_id: UUID, request: Request):
    row=await knowledge_row(request,chunk_id)
    return {'id':row['id'],'content':row['content'],'locator':row['locator'],
        'source_regions':row.get('source_regions',[]),'conditions':row['conditions'],
        'source_title':row['document']['title'],'source_version':row['document']['version'],
        'source_url':row['evidence']['source_url'],'content_url':f'/v1/knowledge/{chunk_id}/content',
        **archive_metadata(row['evidence']['content_ref'],row['evidence']['content_sha256'])}


@router.get('/knowledge/{chunk_id}/content')
async def knowledge_content(chunk_id: UUID, request: Request):
    row=await knowledge_row(request,chunk_id)
    return content_response(row['evidence']['content_ref'],row['evidence']['content_sha256'])


async def my_roles(request, user_id):
    from app.domain.personal_capabilities import REGISTRY_VERSION
    repo=request.app.state.personal_capabilities_service.repository
    async with repo.engine.connect() as c:
        t=repo.t['role_assignments'];now=await repo.now(c)
        return list((await c.execute(sa.select(t.c.role_key).where(t.c.user_id==user_id,
            t.c.revoked_at.is_(None),sa.or_(t.c.expires_at.is_(None),t.c.expires_at>now),
            t.c.permission_registry_version==REGISTRY_VERSION))).scalars())


@router.get('/admin/skill-publications')
async def review_queue(request: Request, state: str=Query('submitted',max_length=30),
        limit: int=Query(50,ge=1,le=100),offset: int=Query(0,ge=0),user=Depends(owner)):
    from app.domain.personal_capabilities import ROLES
    roles=await my_roles(request,user['id'])
    permitted={'skill.publication.review','skill.publication.publish','skill.platform.edit','skill.safety.block','governance.case.manage'}
    if not any(ROLES.get(role,set()) & permitted for role in roles):
        raise StateError('ACCESS_DENIED','没有查看审核目录的权限',403)
    repo=request.app.state.personal_capabilities_service.repository
    async with repo.engine.connect() as c:
        from app.domain.personal_capabilities import PublicSnapshot
        p,v=repo.t['skill_publications'],repo.t['skill_revisions']
        query=sa.select(p,v.c.revision_number).join(v,v.c.id==p.c.revision_id).where(p.c.state==state)
        total=await c.scalar(sa.select(sa.func.count()).select_from(query.subquery()))
        rows=(await c.execute(query.order_by(p.c.created_at.desc(),p.c.id).offset(offset).limit(limit))).mappings().all()
        a,u=repo.t['governance_audit_events'],repo.t['users'];items=[]
        for row in rows:
            value={k:row[k] for k in ('id','skill_id','revision_id','revision_number','channel','publication_number',
                'state','lock_version','snapshot_sha256','review_event_id','submitted_at','published_at','withdrawn_at','blocked_at')}
            value['snapshot']=PublicSnapshot.model_validate(row['snapshot']).model_dump(mode='json')
            records=(await c.execute(sa.select(a.c.action,a.c.actor_kind,u.c.display_name,a.c.created_at)
                .outerjoin(u,u.c.id==a.c.actor_user_id).where(a.c.subject_type=='skill_publication',a.c.subject_id==row['id'],
                    a.c.outcome=='applied',a.c.action.in_(PUBLICATION_ACTION_LABELS)).order_by(a.c.created_at,a.c.id))).mappings()
            value['audit_events']=[{'action':r['action'],'action_label':PUBLICATION_ACTION_LABELS[r['action']],
                'actor_name':r['display_name'] or ('平台初始化' if r['actor_kind']=='bootstrap' else
                    '平台服务' if r['actor_kind']=='service' else '用户'), 'created_at':r['created_at']} for r in records]
            items.append(value)
        return {'items':items,'total':total}


@router.get('/admin/platform-skills')
async def platform_drafts(request:Request,q:str=Query('',max_length=100),
        limit:int=Query(24,ge=1,le=100),offset:int=Query(0,ge=0),user=Depends(owner)):
    repo=request.app.state.personal_capabilities_service.repository
    async with repo.engine.connect() as c:
        await repo.permission(c,user['id'],'skill.platform.edit')
        root,revision=repo.t['skills'],repo.t['skill_revisions']
        query=sa.select(root.c.id,root.c.state,root.c.lock_version,root.c.latest_revision_id,
            root.c.active_revision_id,root.c.updated_at,revision.c.title,revision.c.summary,
            revision.c.revision_number).join(revision,sa.and_(revision.c.id==root.c.latest_revision_id,
                revision.c.skill_id==root.c.id)).where(root.c.owner_kind=='platform',
                root.c.owner_user_id.is_(None),root.c.state.not_in(['blocked','deleted']),revision.c.redacted_at.is_(None))
        needle=q.strip().casefold()
        if needle:query=query.where(sa.func.strpos(sa.func.lower(sa.func.coalesce(revision.c.title,'')+' '+sa.func.coalesce(revision.c.summary,'')),needle)>0)
        total=await c.scalar(sa.select(sa.func.count()).select_from(query.subquery()))
        rows=(await c.execute(query.order_by(root.c.updated_at.desc(),root.c.id).offset(offset).limit(limit))).mappings()
        return {'items':[dict(r) for r in rows],'total':total}


@router.get('/governance/cases')
async def case_queue(request: Request,limit: int=Query(50,ge=1,le=100),
        offset: int=Query(0,ge=0),user=Depends(owner)):
    roles=await my_roles(request,user['id'])
    repo=request.app.state.personal_capabilities_service.repository
    async with repo.engine.connect() as c:
        t=repo.t['governance_audit_events']
        query=sa.select(t).where(t.c.case_id.is_not(None)).distinct(t.c.case_id).order_by(t.c.case_id,t.c.case_version.desc())
        if 'governance_operator' not in roles:query=query.where(t.c.owner_user_id==user['id'])
        sub=query.subquery();total=await c.scalar(sa.select(sa.func.count()).select_from(sub))
        rows=(await c.execute(sa.select(sub).order_by(sub.c.created_at.desc(),sub.c.id).offset(offset).limit(limit))).mappings()
        # A buyer never sees internal reviewer notes through this list.
        return {'items':[{'case_id':r['case_id'],'case_version':r['case_version'],
            'state':r['payload'].get('state'),'created_at':r['created_at']} for r in rows],'total':total}


@router.get('/me/model-authorizations')
async def authorizations(request: Request,purpose: str=Query('skill_extract',max_length=40),user=Depends(owner)):
    repo=request.app.state.personal_capabilities_service.repository
    from app.domain.state_contracts import canonical_hash
    async with repo.engine.connect() as c:
        t=repo.t['model_cost_authorizations'];now=await repo.now(c)
        rows=(await c.execute(sa.select(t).where(t.c.user_id==user['id'],t.c.state=='active',
            t.c.valid_from<=now,t.c.expires_at>now,t.c.automation_definition_id.is_(None)))).mappings()
        return {'items':[{'id':r['id'],'label':'已批准的模型费用授权','currency':r['currency'],
            'lifetime_limit':r['lifetime_limit']} for r in rows if purpose in r['authorized_payload'].get('purposes',[])
            and canonical_hash(r['authorized_payload'])==r['authorized_payload_sha256']]}


async def evidence_row(request, evidence_id):
    from app.infrastructure.db.schema import knowledge_tables
    engine=request.app.state.run_state_service.store.engine
    async with engine.connect() as c:
        t=knowledge_tables['evidence_records']
        row=(await c.execute(sa.select(t).where(t.c.id==evidence_id,t.c.visibility=='public',t.c.user_id.is_(None),t.c.status=='verified',
            sa.or_(t.c.valid_from.is_(None),t.c.valid_from<=sa.func.now()),
            sa.or_(t.c.valid_to.is_(None),t.c.valid_to>sa.func.now())))).mappings().first()
        if row is None:raise StateError('NOT_FOUND','证据当前不可引用',404)
        return dict(row)


@router.get('/evidence/{evidence_id}')
async def evidence_detail(evidence_id: UUID,request: Request):
    row=await evidence_row(request,evidence_id)
    from app.infrastructure.db.schema import knowledge_tables
    from app.infrastructure.persistence.knowledge_search import PostgresKnowledgeSearch,admitted
    engine=request.app.state.run_state_service.store.engine
    chunks,docs=knowledge_tables['knowledge_chunks'],knowledge_tables['knowledge_documents']
    async with engine.connect() as c:
        ids=list((await c.execute(sa.select(chunks.c.id).join(docs,docs.c.id==chunks.c.document_id)
            .where(docs.c.evidence_id==evidence_id,docs.c.status.in_(['verified','published']),
                docs.c.body_status=='body_present',chunks.c.eligible_for_online.is_(True))
            .order_by(docs.c.id,chunks.c.chunk_index).limit(21))).scalars())
        candidates=await PostgresKnowledgeSearch(engine).rows(c,ids) if ids else []
    fragments=[{'id':r['id'],'content':r['content'],'locator':r['locator'],
        'source_regions':r.get('source_regions',[]),'conditions':r['conditions'],
        'source_title':r['document']['title'],'source_version':r['document']['version']}
        for r in candidates if admitted(r)]
    # A document can back several independently located excerpts. Preserve each
    # identity rather than pretending their concatenation has one precise anchor.
    preview=fragments[:20]
    return {'id':row['id'],'source_title':row['source_title'] or '原始证据',
        'source_version':row['source_version'],'source_url':row['source_url'],
        'source_kind':row['source_kind'],'locator':row['locator'],
        'content':'\n\n'.join(f['content'] for f in preview) or None,
        'conditions':[x for f in preview for x in f['conditions']],
        'fragments':preview,'preview_truncated':len(ids)>20,
        'content_url':f'/v1/evidence/{evidence_id}/content',
        **archive_metadata(row['content_ref'],row['content_sha256'])}


@router.get('/evidence/{evidence_id}/content')
async def evidence_content(evidence_id: UUID,request: Request):
    row=await evidence_row(request,evidence_id)
    return content_response(row['content_ref'],row['content_sha256'])

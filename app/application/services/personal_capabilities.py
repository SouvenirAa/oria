"""P1 capabilities; optional model extraction shares the unified cost gateway."""
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4
import sqlalchemy as sa

from app.domain.personal_capabilities import SkillRef
from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.persistence.personal_capabilities import wire
from app.infrastructure.persistence.user_state import one
from app.application.services.method_extraction import conversation_chunks, extract_conversation_method


class PersonalCapabilitiesService:
    def __init__(self, repository, *, cost_runtime=None, extractor=None,
                 extraction_profile_sha256=None, extraction_upper_bound=Decimal('0'),run_factory=None,model_operations=None):
        self.repository=repository
        self.cost_runtime,self.extractor=cost_runtime,extractor
        self.extraction_profile_sha256=extraction_profile_sha256
        self.extraction_upper_bound=extraction_upper_bound
        self.run_factory=run_factory
        self.model_operations=model_operations

    def __getattr__(self,name):
        return getattr(self.repository,name)

    async def bind_method(self,uid,run_id,data,key):
        async def action(c,opid):
            return await self.repository.bind_skill_on(c,uid,run_id,data.ref,origin=data.origin,source_message_id=data.source_message_id)
        return await self.repository.operation(uid,'skill.bind',key,{'run_id':run_id,'data':data.model_dump(mode='json')},action)

    async def run_now(self,uid,did,data,key):
        if not data.confirm_this_execution:raise StateError('CONFIRM_REQUIRED','请确认现在运行此计划',422)
        async with self.repository.engine.connect() as c:now=await self.repository.now(c)
        return await self.repository.accept_due(did,now,self.run_factory,trigger_kind='manual',uid=uid,
            expected_row_version=data.expected_row_version,manual_key=key)

    async def extract_method(self,uid,data,key):
        """An explicit request produces an inactive personal draft, never saves silently.

        Acceptance is persisted before I/O; ambiguous failure stays terminal and
        retrying the same key does not issue another physical model request.
        """
        if self.model_operations is None and (not self.cost_runtime or not self.extractor or not self.extraction_profile_sha256):
            raise StateError('EXTRACTION_UNAVAILABLE','方法提炼尚未配置，请手动添加方法',503)
        from app.infrastructure.persistence.model_cost import CallContext
        r=self.repository;t=r.t
        request=data.model_dump(mode='json');digest=canonical_hash(request)
        if not isinstance(key,str) or not 1<=len(key)<=128:raise StateError('INVALID_ARGUMENT','无效幂等键',422)
        async with r.engine.begin() as c:
            await r.active_user(c,uid);await r.owned(c,'conversations',uid,data.conversation_id)
            await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),{'key':canonical_hash([str(uid),'skill.extract',key])})
            idem=t['idempotency_records'];old=await one(c,sa.select(idem).where(idem.c.user_id==uid,idem.c.operation_type=='skill.extract',idem.c.idempotency_key==key))
            if old:
                if old['input_hash']!=digest:raise StateError('IDEMPOTENCY_CONFLICT','输入已改变')
                if old['response_status']==200:return old['response_body']
                raise StateError('EXTRACTION_ALREADY_ACCEPTED','该提炼请求已受理或已结束，请查看操作状态，不会重复调用',409,operation_id=str(old['operation_id']))
            if data.source_message_ids is not None:
                sources=await r.sources(c,uid,data.source_message_ids,data.conversation_id)
                sources.sort(key=lambda row:row['sequence'])
            else:
                messages=t['messages']
                sources=[dict(row) for row in (await c.execute(sa.select(messages).where(
                    messages.c.user_id==uid,messages.c.conversation_id==data.conversation_id,
                    messages.c.role.in_(['user','assistant']),messages.c.redacted_at.is_(None)
                ).order_by(messages.c.sequence))).mappings()]
            if not sources:raise StateError('SOURCE_UNAVAILABLE','该对话没有可提炼的有效消息',422)
            chunks=conversation_chunks(sources)
            # Frozen server policy for this explicit operation, never renewed per chunk.
            operation_seconds=min(900,max(180,(len(chunks)*2+1)*90))
            snapshot={**request,'resolved_source_message_ids':[str(row['id']) for row in sources],
                'extraction_policy':'whole-turn-map-reduce-v1','deadline_seconds':operation_seconds}
            opid=uuid4();accepted={'id':opid,'user_id':uid,'operation_type':'skill.extract','input_hash':digest,'input_payload':request,
                'input_schema_version':'skill-extract-v1','state':'accepted'}
            accepted['input_payload']=snapshot
            for k,v in {'scope_kind':'conversation','conversation_id':data.conversation_id,'source_message_id':sources[0]['id']}.items():
                if k in t['operations'].c:accepted[k]=v
            await c.execute(t['operations'].insert().values(**accepted))
            iid=uuid4();await c.execute(idem.insert().values(id=iid,user_id=uid,operation_type='skill.extract',idempotency_key=key,
                input_hash=digest,operation_id=opid,response_status=202,response_body={'operation_id':str(opid),'state':'accepted'},
                expires_at=sa.func.clock_timestamp()+sa.text("interval '7 days'")))
            now=await r.now(c)
        try:
            async def complete(prompt):
                if self.model_operations is not None:
                    return await self.model_operations.complete(uid,opid,'skill_extract',prompt,authorization_id=data.authorization_id)
                return await self.cost_runtime.complete(CallContext(kind='online_operation',user_id=uid,operation_id=opid,
                    conversation_id=data.conversation_id,deadline_at=now+timedelta(seconds=operation_seconds)),'skill_extract',prompt,
                    authorization_id=data.authorization_id,provider_profile_sha256=self.extraction_profile_sha256,
                    upper_bound=self.extraction_upper_bound,invoke=self.extractor)
            content=await extract_conversation_method(chunks,data.instruction,complete)
            async with r.engine.begin() as c:
                await r.active_user(c,uid);await r.owned(c,'conversations',uid,data.conversation_id)
                messages=t['messages']
                available=(await c.execute(sa.select(messages.c.id).where(messages.c.user_id==uid,
                    messages.c.conversation_id==data.conversation_id,messages.c.id.in_([x['id'] for x in sources]),
                    messages.c.redacted_at.is_(None),messages.c.role.in_(['user','assistant'])))).scalars().all()
                if len(available)!=len(sources):raise StateError('SOURCE_UNAVAILABLE','来源消息已经删除或变化，未保存提炼结果',409)
                operation=await r.owned(c,'operations',uid,opid,lock=True)
                if operation['state']!='accepted':raise StateError('OPERATION_CLOSED','提炼操作已结束')
                sid=uuid4();await c.execute(t['skills'].insert().values(id=sid,owner_kind='user',owner_user_id=uid,created_by_user_id=uid,state='draft'))
                rev=await r.insert_revision(c,uid,sid,content,opid,1,source_kind='conversation_extract',sources=sources)
                await c.execute(t['skills'].update().where(t['skills'].c.id==sid).values(latest_revision_id=rev['id']))
                await r.audit(c,uid,'skill.extract','skill',sid,key=key,owner=uid,sha=rev['content_sha256'],payload={'operation_id':str(opid),'activated':False})
                result=wire({'skill':await r.row(c,'skills',sid),'revision':rev,'operation_id':opid})
                await c.execute(t['operations'].update().where(t['operations'].c.id==opid).values(state='completed',result_ref=sid,updated_at=sa.func.clock_timestamp()))
                await c.execute(idem.update().where(idem.c.id==iid).values(response_status=200,response_body=result))
                return result
        except BaseException:
            async with r.engine.begin() as c:
                await c.execute(t['operations'].update().where(t['operations'].c.id==opid,t['operations'].c.state=='accepted').values(state='failed',updated_at=sa.func.clock_timestamp()))
                await c.execute(t['idempotency_records'].update().where(t['idempotency_records'].c.id==iid).values(response_status=409,response_body={'operation_id':str(opid),'state':'failed','retry_requires_new_request':True}))
            raise

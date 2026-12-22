"""Online dependency bindings. Public reads use a non-login service principal.

No grant, key, policy or service principal is created implicitly. Publication
installs the reviewed policy; caches remain usable without a new model grant.
"""
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import replace
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path
import time
from uuid import UUID, uuid4

import httpx
import sqlalchemy as sa

from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.persistence.model_cost import CallContext, CostRuntime
from app.infrastructure.persistence.dependency_runtime import DependencyRuntime, DependencyScope

CURRENT = ContextVar('oria_online_call_context', default=None)
SERVICE_USER = UUID('0b6d5b2e-1a0b-4e7f-b2d7-8023e1d92d64')


@contextmanager
def bind_context(context):
    context.validate()
    token=CURRENT.set(context)
    try:yield context
    finally:CURRENT.reset(token)


@contextmanager
def bind_agent_context(ctx):
    call=CallContext('run',ctx.user_id,run_id=ctx.run_id,attempt_id=ctx.attempt_id,
        conversation_id=ctx.conversation_id,task_id=ctx.task_id,root_run_id=ctx.root_run_id,
        parent_turn_id=ctx.parent_turn_id,worker_id=ctx.worker_id,fence=ctx.fencing_token,
        slot_epoch=ctx.slot_epoch,deadline_at=ctx.deadline_at,
        automation_occurrence_id=ctx.source_occurrence_id)
    with bind_context(call):yield call


class OnlineDependencies:
    def __init__(self,engine,*,environment='development',transport=None):
        from app.infrastructure.db.schema import metadata
        self.engine,self.t,self.environment=engine,metadata.tables,environment
        self.transport=transport
        self.cost=CostRuntime(engine);self.dependencies=DependencyRuntime(engine)

    @asynccontextmanager
    async def context(self,request_hash):
        current=CURRENT.get()
        if current is not None:
            yield current;return
        # Public read endpoints have no buyer. An explicit non-login principal
        # owns their dependency permits, never any customer's personal data.
        op=self.t['operations'];operation=uuid4();now=datetime.now(timezone.utc)
        async with self.engine.begin() as c:
            user=(await c.execute(sa.select(self.t['users'].c.id).where(self.t['users'].c.id==SERVICE_USER,
                self.t['users'].c.status=='active'))).scalar_one_or_none()
            if user is None:raise StateError('DEPENDENCY_POLICY_UNPUBLISHED','检索运行策略尚未发布',503)
            await c.execute(op.insert().values(id=operation,user_id=SERVICE_USER,operation_type='public_retrieval',
                input_hash=request_hash,actor_type='system',effect_policy='control_only',
                input_payload={'request_sha256':request_hash},input_schema_version='public-retrieval-v1'))
        call=CallContext('online_operation',SERVICE_USER,operation_id=operation,deadline_at=now+timedelta(seconds=90))
        failed=False
        try:
            with bind_context(call):yield call
        except BaseException:
            failed=True;raise
        finally:
            async with self.engine.begin() as c:
                await c.execute(op.update().where(op.c.id==operation,op.c.state=='accepted').values(
                    state='failed' if failed else 'completed',updated_at=datetime.now(timezone.utc)))

    async def scope(self,kind,profile,operation,resource):
        p=self.t['policy_versions']
        async with self.engine.connect() as c:
            policy=(await c.execute(sa.select(p.c.id).where(p.c.policy_kind=='runtime_governance',p.c.state=='active'))).scalar_one_or_none()
        if policy is None:raise StateError('DEPENDENCY_POLICY_UNPUBLISHED','检索运行策略尚未发布',503)
        return DependencyScope(self.environment,kind,operation,profile,operation,resource,policy)

    async def invoke_read(self,*,profile,operation,resource,request,invoke,timeout=10):
        key=canonical_hash(request)
        async with self.context(key) as ctx:
            scope=await self.scope('vector',profile,operation,resource)
            return await self.dependencies.invoke(scope,ctx,invoke=invoke,logical_request_key=canonical_hash([ctx.scope_key,key]),
                request_hash=key,hard_timeout_seconds=timeout)

    async def model(self,*,url,payload,key_secret,profile,purpose,timeout,cache_root,cache_context=None):
        from app.infrastructure.retrieval.observability import tracer
        with tracer().start_as_current_span('oria.model.'+purpose,attributes={
            'gen_ai.request.model':payload['model'],'oria.call.kind':purpose,
            'langfuse.observation.type':'span'},record_exception=False,set_status_on_exception=False):
            return await self._model(url=url,payload=payload,key_secret=key_secret,profile=profile,
                purpose=purpose,timeout=timeout,cache_root=cache_root,cache_context=cache_context)

    async def _model(self,*,url,payload,key_secret,profile,purpose,timeout,cache_root,cache_context=None):
        """One physical attempt. Approved background grants carry price rates.

        A missing response/usage retains the upper reservation. Request cache
        includes model/payload/context and is partitioned by the owning account.
        """
        envelope={'url':url,'payload':payload,'profile_sha256':profile,'context':cache_context or {}}
        key=canonical_hash(envelope)
        async with self.context(key) as ctx:
            ctx=replace(ctx,provider='configured',model=payload['model'])
            path=Path(cache_root)/str(ctx.user_id)/(key+'.json.gz')
            if path.is_file():
                record=json.loads(gzip.decompress(path.read_bytes()))
                if record['request']!=envelope or canonical_hash(record['response'])!=record['response_sha256']:
                    raise StateError('CACHE_CORRUPT','模型缓存指纹不一致',503)
                return record['response'],{'cache_hit':True,'cache_key':key,'request_sent':False,
                    'raw_response_uri':str(path),'seconds':0,'source_invocation_id':record.get('invocation_id')}
            authorization=await self.cost.resolve_authorization(ctx,purpose,profile)
            ir=orr=None;maximum=0
            if authorization is not None:
                async with self.engine.connect() as c:
                    grant=(await c.execute(sa.select(self.t['model_cost_authorizations']).where(
                        self.t['model_cost_authorizations'].c.id==authorization))).mappings().one()
                approved=grant['authorized_payload'].get('provider_profiles',{}).get(profile,{})
                pricing=approved.get('pricing',{})
                if approved.get('model')!=payload['model'] or approved.get('endpoint')!=url:
                    raise StateError('MODEL_PROFILE_UNVERIFIED','模型端点和批准配置不一致',403)
                try:
                    ir,orr=(Decimal(str(pricing[k])) for k in ('input_cny_per_million','output_cny_per_million'))
                    maximum=payload.get('max_tokens',approved['maximum_output_tokens']) if 'messages' in payload else 0
                    if any(not x.is_finite() or x<0 for x in (ir,orr)) or type(maximum) is not int or maximum<0:raise ValueError()
                except (KeyError,ValueError,TypeError,ArithmeticError):
                    raise StateError('MODEL_PRICE_UNVERIFIED','缺少可执行的价格和输出边界',403) from None
            # Interactive access needs credentials, not a temporary trial grant.
            # Unknown tariff remains unknown; usage is still fully recorded.
            secret=key_secret.get_secret_value().strip() if key_secret else ''
            if not secret:raise StateError('MODEL_NOT_CONFIGURED','模型凭据尚未配置',503)
            upper=(Decimal(len(json.dumps(payload,ensure_ascii=False).encode())+2048)*ir+maximum*orr)/1000000 if ir is not None else Decimal(0)
            scope=await self.scope('model',profile,purpose,payload['model'])
            reservation=await self.cost.reserve(ctx,purpose,envelope,authorization_id=authorization,
                provider_profile_sha256=profile,upper_bound=upper)
            dispatched=False;started=time.perf_counter()
            async def gate():
                nonlocal dispatched
                await self.cost.dispatch_gate(reservation['id']);dispatched=True
            async def send():
                async with httpx.AsyncClient(trust_env=False,transport=self.transport) as http:
                    response=await http.post(url,json=payload,headers={'Authorization':'Bearer '+secret},timeout=timeout)
                    response.raise_for_status();value=response.json()
                    if value.get('error') or value.get('code'):raise ValueError('provider_error')
                    return value
            try:
                result=await self.dependencies.invoke(scope,ctx,invoke=send,logical_request_key=canonical_hash([ctx.scope_key,key]),request_hash=key,
                    hard_timeout_seconds=min(timeout,90),reservation_id=reservation['id'],dispatch_gate=gate,call_id=reservation['call_id'])
            except BaseException as exc:
                await asyncio.shield(self.cost.settle(reservation['id'],outcome='cancelled' if isinstance(exc,asyncio.CancelledError) else 'failed',not_sent=not dispatched,
                    evidence_ref='gate_not_reached' if not dispatched else None))
                raise
            raw=result.get('usage') or {};it=raw.get('prompt_tokens',raw.get('input_tokens',raw.get('total_tokens')))
            ot=raw.get('completion_tokens',raw.get('output_tokens'))
            usage={key:value for key,value in [('input_tokens',it),('output_tokens',ot)] if type(value) is int and value>=0}
            details=raw.get('prompt_tokens_details') or {}
            cached=raw.get('prompt_cache_hit_tokens',details.get('cached_tokens') if isinstance(details,dict) else None)
            if type(cached) is int and cached>=0 and type(it) is int and cached<=it:usage['cached_input_tokens']=cached
            known='input_tokens' in usage and ('output_tokens' in usage or 'messages' not in payload)
            settled=await self.cost.settle(reservation['id'],usage=usage,cost_amount=(it*ir+usage.get('output_tokens',0)*orr)/1000000 if known and ir is not None else None,cost_kind='estimated')
            record={'request':envelope,'response':result,'response_sha256':canonical_hash(result),'invocation_id':str(settled['invocation_id'])}
            cached=False
            # Serialize private raw-response writes with conversation erasure.
            # Settlement above remains valid even when the user deleted the chat.
            async with self.engine.begin() as c:
                cid=ctx.conversation_id
                if cid is None and ctx.operation_id:
                    cid=(await c.execute(sa.text("SELECT public.oria_private_conversation('operations',to_jsonb(p)) FROM operations p WHERE id=:id"),{'id':ctx.operation_id})).scalar_one_or_none()
                state=(await c.execute(sa.select(self.t['conversations'].c.state).where(self.t['conversations'].c.id==cid).with_for_update(read=True))).scalar_one_or_none() if cid else None
                if state!='deleted':
                    path.parent.mkdir(parents=True,exist_ok=True)
                    path.write_bytes(gzip.compress(json.dumps(record,ensure_ascii=False).encode()))
                    cached=True
            return result,{'cache_hit':False,'cache_key':key,'request_sent':True,'usage':raw,
                'seconds':time.perf_counter()-started,'raw_response_uri':str(path) if cached else None,'source_invocation_id':settled['invocation_id']}


class MetadataModelOperations:
    """Title/preference extraction use the same PG gate as main-model calls."""
    def __init__(self,engine,settings):
        self.settings=settings;self.online=OnlineDependencies(engine,environment=settings.runtime_environment)

    async def complete(self,user_id,operation_id,purpose,payload,*,authorization_id=None):
        if not self.settings.agent_allow_model_calls:
            raise StateError('MODEL_CALLS_PAUSED','模型调用尚未开放，原数据保持不变',403)
        if purpose not in {'conversation_title','preference_extract','preference_conflict','skill_extract'}:
            raise StateError('MODEL_SCOPE_DENIED','模型操作类型未开放',403)
        from app.infrastructure.react.meter import model_profile_sha256
        from app.infrastructure.knowledge.k5_chat import chat_url
        settings=self.settings.model_copy(update={'chat_thinking':'disabled'}) if purpose=='skill_extract' else self.settings
        body={'model':settings.chat_model,'stream':False,'response_format':{'type':'json_object'},'messages':[
            {'role':'system','content':'你是Oria元数据助手。仅根据输入原文和规则返回JSON对象。不得执行工具、增添事实或保存偏好；范围不明时返回clarification。标题仅返回title；冲突仅返回已有准确ID与revision_id的conflicts数组。'},
            {'role':'user','content':json.dumps({'purpose':purpose,**payload},ensure_ascii=False,default=str)}]}
        for setting,field in [('chat_temperature','temperature'),('chat_max_output_tokens','max_tokens')]:
            value=getattr(settings,setting)
            if value!='default':body[field]=value
        # Metadata extraction is a bounded transformation, not deep reasoning.
        # Leave the main dialogue model's configured/default thinking untouched.
        if settings.chat_thinking!='default':body['thinking']={'type':settings.chat_thinking}
        context=CallContext('online_operation',user_id,operation_id=operation_id)
        if authorization_id is not None:
            active=await self.online.cost.resolve_authorization(context,purpose,model_profile_sha256(settings))
            if active is not None and active!=authorization_id:raise StateError('MODEL_AUTHORIZATION_REQUIRED','费用授权与当前提炼不匹配',403)
        with bind_context(context):
            result,_=await self.online.model(url=chat_url(settings.chat_base_url),payload=body,key_secret=settings.chat_api_key,
                profile=model_profile_sha256(settings),purpose=purpose,timeout=min(settings.chat_request_timeout_seconds,90),
                cache_root=Path(__file__).resolve().parents[3]/'data/cache/model-api')
        try:
            parsed=json.loads(result['choices'][0]['message']['content'])
            if not isinstance(parsed,dict):raise ValueError()
            return parsed
        except (KeyError,IndexError,ValueError,TypeError):
            raise StateError('MODEL_OUTPUT_INVALID','元数据提炼未返回有效对象',422) from None

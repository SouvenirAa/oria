"""Durable per-physical-call ledger with an explicit, batch-scoped RMB ceiling."""
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from app.domain.agent_contracts import AgentStop
from app.domain.state_contracts import canonical_hash
from app.infrastructure.db import schema
from app.infrastructure.persistence.run_state import fenced, one


ROOT=Path(__file__).resolve().parents[3]
DEEPSEEK_CHAT_ENDPOINTS={'https://api.deepseek.com','https://api.deepseek.com/v1'}
DEEPSEEK_CHAT_MODELS=('deepseek-v4-pro','deepseek-flash')


def chat_model_settings(settings, model_id=None):
    if model_id is None or model_id==settings.chat_model:
        return settings
    if settings.chat_base_url.rstrip('/') not in DEEPSEEK_CHAT_ENDPOINTS or model_id not in DEEPSEEK_CHAT_MODELS:
        raise AgentStop('CONTEXT_PROFILE_UNVERIFIED')
    return settings.model_copy(update={'chat_model':model_id})


def expert_model_settings(settings):
    limit=getattr(settings,'expert_max_output_tokens',None)
    if (limit is None or settings._custom_chat_id or settings.chat_model!='deepseek-v4-pro'
            or settings.chat_base_url.rstrip('/') not in DEEPSEEK_CHAT_ENDPOINTS
            or settings.chat_max_output_tokens!='default'):
        return settings
    return settings.model_copy(update={'chat_max_output_tokens':limit})


def model_profile_sha256(settings):
    """Public deployment/protocol identity; never includes credentials."""
    profile={'provider':chat_provider(settings),'base_url':settings.chat_base_url.rstrip('/'),
        'model':settings.chat_model,'thinking':settings.chat_thinking,
        'max_output_tokens':settings.chat_max_output_tokens,'protocol':'chat-completions-v1'}
    if settings._custom_chat_id:
        profile.update(custom_model_id=settings._custom_chat_id,context_window_tokens=settings._custom_chat_window)
    return canonical_hash(profile)


def chat_provider(settings):
    return 'custom-openai-compatible' if settings._custom_chat_own_key else 'deepseek'


def context_profile(settings):
    if settings._custom_chat_window is not None:
        return settings._custom_chat_window,settings.chat_max_output_tokens
    # This verified deployment profile is not inferred from a model name prefix.
    if settings.chat_base_url.rstrip('/') not in DEEPSEEK_CHAT_ENDPOINTS or settings.chat_model not in DEEPSEEK_CHAT_MODELS:
        raise AgentStop('CONTEXT_PROFILE_UNVERIFIED')
    output=settings.chat_max_output_tokens
    if output=='default':output=8192 if settings.chat_thinking=='disabled' else 65536
    if output>393216:raise AgentStop('CONTEXT_PROFILE_UNVERIFIED')
    return 1_000_000,output


def numeric_usage(value):
    if not isinstance(value,dict):return {}
    result={}
    for k,v in value.items():
        if isinstance(v,dict):
            child=numeric_usage(v)
            if child:result[k]=child
        elif type(v) in (int,float) and Decimal(str(v)).is_finite() and v>=0:
            result[k]=v
    return result


def tariff(now=None, *, model='deepseek-v4-pro'):
    local=(now or datetime.now(timezone.utc)).astimezone(ZoneInfo('Asia/Shanghai'))
    peak=local.weekday()<5 and (9<=local.hour<12 or 14<=local.hour<18)
    # Holidays may also receive off-peak rates; treating a weekday holiday as
    # peak is conservative and never under-reserves the authorized ceiling.
    prices=peak_upper_tariff(model)
    if not peak:
        return {**{key:prices[key]/2 for key in ('input','cached','output')},
            'version':f'{model}-20261101-offpeak'}
    return prices


def peak_upper_tariff(model='deepseek-v4-pro'):
    # PG authorization always reserves the published ceiling, independent of
    # local clock/holidays. Estimates remain distinct from provider billing.
    prices=(2,'.04',8) if model=='deepseek-flash' else (9,'.30',27)
    return dict(zip(('input','cached','output'),map(Decimal,prices))) | {'version':f'{model}-20261101-peak-upper'}


def protocol_shape(raw):
    """Only bounded structural facts; never provider content or tool values."""
    shape={'response_type':type(raw).__name__}
    if not isinstance(raw,dict):return shape
    choices=raw.get('choices');shape['choices_type']=type(choices).__name__
    if not isinstance(choices,list):return shape
    shape['choice_count']=min(len(choices),100)
    if len(choices)!=1 or not isinstance(choices[0],dict):return shape
    choice=choices[0];finish=choice.get('finish_reason')
    shape['finish_reason']=finish if finish in ('stop','tool_calls','length','content_filter',None) else 'other'
    message=choice.get('message');shape['message_type']=type(message).__name__
    if not isinstance(message,dict):return shape
    shape['assistant_role']=message.get('role')=='assistant'
    content=message.get('content');shape['content_type']=type(content).__name__
    shape['content_length']=min(len(content),1000000) if isinstance(content,str) else None
    calls=message.get('tool_calls',[]);shape['tools_type']=type(calls).__name__
    if not isinstance(calls,list):return shape
    shape['tool_count']=min(len(calls),100)
    ids=[c.get('id') for c in calls if isinstance(c,dict) and isinstance(c.get('id'),str)]
    shape['tool_ids_unique']=len(ids)==len(set(ids))
    shape['tool_fields']=[{'call_type':type(c).__name__} if not isinstance(c,dict) else {
        'id_type':type(c.get('id')).__name__, 'id_nonempty':bool(c.get('id')),
        'function_type':type(c.get('function')).__name__,
        'name_type':type(c.get('function',{}).get('name')).__name__ if isinstance(c.get('function'),dict) else None,
        'arguments_type':type(c.get('function',{}).get('arguments')).__name__ if isinstance(c.get('function'),dict) else None}
        for c in calls[:40]]
    return shape


def usage_projection(raw,errorcode=None,pricing=None):
    usage=numeric_usage((raw or {}).get('usage'))
    def number(key):
        value=usage.get(key)
        return value if type(value) is int and value>=0 else None
    input_tokens,output_tokens=number('prompt_tokens'),number('completion_tokens')
    cached=number('prompt_cache_hit_tokens')
    if cached is None:
        details=usage.get('prompt_tokens_details')
        cached=details.get('cached_tokens') if isinstance(details,dict) else None
        if type(cached) is not int or cached<0:cached=None
    if input_tokens is not None and cached is not None and cached>input_tokens:
        cached=None
    complete=input_tokens is not None and output_tokens is not None
    # Callers supply their reservation tariff; the default is conservative.
    # Provider invoice remains authoritative, no claim of billed exactness.
    pricing=peak_upper_tariff() if pricing is None else pricing
    cost=((Decimal(input_tokens-(cached or 0))*pricing['input']+Decimal(cached or 0)*pricing['cached']+
           Decimal(output_tokens)*pricing['output'])/1_000_000) if complete and pricing else None
    return {'state':'succeeded' if not errorcode else 'cancelled' if errorcode=='CANCELLED' else 'failed',
        'input_tokens':input_tokens,'output_tokens':output_tokens,'cached_input_tokens':cached,
        'known_fields':{'input_tokens':input_tokens is not None,'output_tokens':output_tokens is not None,
                        'cached_input_tokens':cached is not None},
        'raw_usage':usage,'usage_source':'reported' if usage else 'unknown',
        'usage_completeness':'complete' if complete else 'partial' if usage else 'unknown',
        'cost_amount':str(cost) if cost is not None else None,
        'cost_currency':'CNY' if cost is not None else None,'cost_kind':'estimated' if cost is not None else 'unknown',
        'pricing_version':pricing['version'] if pricing else None,
        'returned_model':str(raw['model'])[:256] if raw and raw.get('model') is not None else None,
        'provider_request_id':str(raw['id'])[:256] if raw and raw.get('id') is not None else None,
        'error':({'code':errorcode,'protocol_shape':protocol_shape(raw)} if errorcode=='MODEL_RESPONSE_INVALID'
                 else {'code':errorcode}) if errorcode else None}


class PostgresModelMeter:
    def __init__(self,engine,store,ctx,state,settings,*,authorization_id=None,provider_profile_sha256=None,purpose='main',require_pg_authorization=False):
        self.engine,self.store,self.ctx,self.state,self.settings=engine,store,ctx,state,settings
        self.window,self.output_reserve=context_profile(settings)
        self.authorization_id,self.provider_profile_sha256=authorization_id,provider_profile_sha256
        self.purpose=purpose
        self.require_pg_authorization=require_pg_authorization

    def grant(self):
        if not self.settings.agent_allow_model_calls or not self.settings.agent_model_grant_file:
            raise AgentStop('MODEL_CALLS_PAUSED')
        path=(ROOT/self.settings.agent_model_grant_file).resolve()
        if not path.is_relative_to(ROOT/'data/reports') or not path.is_file():raise AgentStop('MODEL_GRANT_INVALID')
        grant=json.loads(path.read_text('utf-8'))
        if (grant.get('model')!=self.settings.chat_model or grant.get('base_url')!=self.settings.chat_base_url.rstrip('/')
                or grant.get('purpose')!='main' or grant.get('state')!='approved'
                or datetime.fromisoformat(grant['expires_at'])<=datetime.now(timezone.utc)
                or str(self.ctx.user_id) not in grant.get('allowed_user_ids',[])
                or not isinstance(grant.get('approved_by'),str) or not grant['approved_by']):
            raise AgentStop('MODEL_GRANT_INVALID')
        limit=Decimal(str(grant['limit_cny']))
        if not limit.is_finite() or not 0<limit<=5:raise AgentStop('MODEL_GRANT_INVALID')
        budget_id=grant.get('budget_id')
        if not isinstance(budget_id,str) or not 1<=len(budget_id)<=128:raise AgentStop('MODEL_GRANT_INVALID')
        # Authorization budget identity survives grant closure, new user fixtures,
        # expiry refresh and process restart; none can silently grant another ¥5.
        return canonical_hash([budget_id,grant['approved_by'],grant['model'],grant['base_url']]),limit

    async def before_call(self,payload):
        if self.authorization_id is not None or self.require_pg_authorization:
            return await self._before_authorized_call(payload)
        if self.purpose!='main':raise AgentStop('MODEL_GRANT_SCOPE_DENIED')
        grant,limit=self.grant()
        await self.store.guard(self.ctx)
        meta=payload['_oria_meter']
        bound=meta['input_upper_bound']
        if type(bound) is not int or bound+self.output_reserve+2048>self.window:raise AgentStop('CONTEXT_LIMIT')
        pricing=tariff(model=self.settings.chat_model)
        reserve=(Decimal(bound)*pricing['input']+Decimal(self.output_reserve)*pricing['output'])/1_000_000
        if self.state.main_calls>=12 or self.state.total_calls>=20:raise AgentStop('MODEL_BUDGET_EXHAUSTED')
        table=schema.knowledge_tables['model_invocations'];project='model-budget:'+grant
        async with self.engine.begin() as c:
            await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:k,0))'),
                {'k':'m6-root:'+str(self.ctx.root_run_id or self.ctx.run_id)})
            await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:k,0))'),{'k':project})
            await fenced(c,self.ctx.run_id,self.ctx.worker_id,self.ctx.fencing_token,self.ctx.user_id)
            counts=(await c.execute(sa.text('''WITH RECURSIVE lineage(id) AS (
                SELECT id FROM runs WHERE id=:root AND user_id=:uid
                UNION SELECT child.id FROM runs child JOIN lineage parent ON child.parent_run_id=parent.id WHERE child.user_id=:uid)
                SELECT count(*) FILTER(WHERE m.purpose='main') main_calls,count(*) total_calls
                FROM model_invocations m JOIN lineage l ON m.run_id=l.id WHERE m.environment='online' '''),
                {'root':self.ctx.root_run_id or self.ctx.run_id,'uid':self.ctx.user_id})).mappings().one()
            if counts['main_calls']>=12 or counts['total_calls']>=20:raise AgentStop('MODEL_BUDGET_EXHAUSTED')
            parent_turn=getattr(self.ctx,'parent_turn_id',None)
            if parent_turn is not None:
                counts=(await c.execute(sa.text('''SELECT count(*) FILTER(WHERE purpose='main') main_calls,
                    count(*) total_calls FROM model_invocations WHERE parent_turn_id=:turn
                    AND environment='online' '''),{'turn':parent_turn})).mappings().one()
                if counts['main_calls']>=12 or counts['total_calls']>=20:raise AgentStop('MODEL_BUDGET_EXHAUSTED')
            # Legacy grants used m6:<identity>; count those reservations too so
            # a namespace upgrade cannot replenish an already spent allowance.
            rows=(await c.execute(sa.select(table.c.cost_amount,table.c.usage_units).where(
                table.c.project_ref.in_([project,'m6:'+grant])))).mappings()
            spent=sum((r['cost_amount'] if r['cost_amount'] is not None else Decimal(r['usage_units'].get('reserved_cost_micros',0))/1_000_000 for r in rows),Decimal(0))
            if spent+reserve>limit:raise AgentStop('COST_LIMIT')
            call_id=uuid4()
            from app.infrastructure.retrieval.observability import current_ids
            trace_id,span_id=current_ids()
            turn_identity={'parent_turn_id':parent_turn,'user_id':self.ctx.user_id,'conversation_id':self.ctx.conversation_id} if parent_turn is not None else {}
            row=await one(c,table.insert().values(**turn_identity,id=uuid4(),call_id=call_id,run_id=self.ctx.run_id,
                attempt_id=self.ctx.attempt_id,purpose='main',provider='deepseek',model=self.settings.chat_model,
                requested_model=self.settings.chat_model,request_hash=meta['request_hash'],state='started',
                started_at=sa.func.clock_timestamp(),offline_batch_ref=None,offline_batch_sha=None,attempt_index=0,
                usage_source='unknown',usage_completeness='unknown',known_fields={},raw_usage={},
                usage_units={'reserved_cost_micros':int(reserve*1_000_000),'input_upper_bound':bound},
                environment='online',project_ref=project,cost_kind='unknown',trace_id=trace_id,span_id=span_id).returning(table))
        self.state.main_calls=max(self.state.main_calls,counts['main_calls'])+1
        self.state.total_calls=max(self.state.total_calls,counts['total_calls'])+1
        await self.store.checkpoint(self.ctx,self.state)
        return {'call_id':call_id,'settlement_version':row['settlement_version'],'pricing':pricing}

    async def after_call(self,ref,raw_response,errorcode=None):
        if ref.get('reservation_id') is not None:
            from app.infrastructure.persistence.model_cost import CostRuntime
            if ref.get('dependency_permit_id') is not None:
                from app.infrastructure.persistence.dependency_runtime import DependencyRuntime,classify_outcome
                status=int(errorcode.removeprefix('MODEL_HTTP_')) if errorcode and errorcode.startswith('MODEL_HTTP_') and errorcode.removeprefix('MODEL_HTTP_').isdigit() else None
                outcome=classify_outcome(status=status,cancelled=errorcode in {'CANCELLED','DEADLINE_EXCEEDED'},
                    error=TimeoutError() if errorcode in {'MODEL_TIMEOUT','MODEL_TRANSPORT_ERROR'} else ValueError() if errorcode else None)
                await DependencyRuntime(self.engine).finish(ref['dependency_permit_id'],outcome,code=errorcode)
            projected=usage_projection(raw_response,errorcode,ref.get('pricing'))
            await CostRuntime(self.engine).settle(ref['reservation_id'],cost_amount=projected['cost_amount'],
                usage={k:projected[k] for k in ('input_tokens','output_tokens','cached_input_tokens') if projected[k] is not None},
                outcome=projected['state'],cost_kind='estimated')
            # Settlement owns cost/usage; attach only our safe failure code and
            # protocol shape to this exact physical call, even after cancellation.
            if projected['error']:
                ledger=schema.knowledge_tables['model_invocations']
                async with self.engine.begin() as c:
                    await c.execute(ledger.update().where(ledger.c.call_id==ref['call_id'],
                        ledger.c.user_id==self.ctx.user_id,ledger.c.state.in_(['failed','cancelled'])).values(error=projected['error']))
            return
        await self.store.runs.settle_invocation(self.ctx.user_id,ref['call_id'],ref['settlement_version'],
                                               usage_projection(raw_response,errorcode,ref.get('pricing')))
        from app.infrastructure.retrieval.observability import record_usage
        projected=usage_projection(raw_response,errorcode,ref.get('pricing'))
        record_usage(projected,outcome=projected['state'],completeness=projected['usage_completeness'],
            cost=projected['cost_amount'],currency=projected['cost_currency'],cost_kind=projected['cost_kind'])

    async def _before_authorized_call(self,payload):
        if not self.settings.agent_allow_model_calls:raise AgentStop('MODEL_CALLS_PAUSED')
        from app.infrastructure.persistence.model_cost import CostRuntime,CallContext
        if not self.provider_profile_sha256:raise AgentStop('MODEL_PROFILE_UNVERIFIED')
        await self.store.guard(self.ctx)
        meta=payload['_oria_meter'];bound=meta['input_upper_bound']
        if type(bound) is not int or bound+self.output_reserve+2048>self.window:raise AgentStop('CONTEXT_LIMIT')
        own_key=self.settings._custom_chat_own_key
        if own_key and getattr(self.ctx,'source_occurrence_id',None) is not None:
            raise AgentStop('MODEL_CALLS_PAUSED')
        pricing=False if own_key else peak_upper_tariff(self.settings.chat_model)
        reserve=(Decimal(bound)*pricing['input']+Decimal(self.output_reserve)*pricing['output'])/1_000_000 if pricing else Decimal(0)
        ctx=CallContext('run',self.ctx.user_id,run_id=self.ctx.run_id,attempt_id=self.ctx.attempt_id,
            conversation_id=self.ctx.conversation_id,task_id=self.ctx.task_id,root_run_id=self.ctx.root_run_id,
            parent_turn_id=self.ctx.parent_turn_id,worker_id=self.ctx.worker_id,fence=self.ctx.fencing_token,
            slot_epoch=getattr(self.ctx,'slot_epoch',None),deadline_at=self.ctx.deadline_at,
            automation_occurrence_id=getattr(self.ctx,'source_occurrence_id',None),
            provider=chat_provider(self.settings),model=self.settings.chat_model)
        runtime=CostRuntime(self.engine)
        purpose='expert' if getattr(self.ctx,'expert_depth',0)==1 and self.purpose=='main' else self.purpose
        if ctx.automation_occurrence_id is not None:
            from dataclasses import replace
            occurrence=schema.metadata.tables['automation_occurrences']
            async with self.engine.connect() as c:
                row=await one(c,sa.select(occurrence).where(occurrence.c.id==ctx.automation_occurrence_id,occurrence.c.user_id==ctx.user_id))
            if not row:raise AgentStop('MODEL_CONTEXT_INVALID')
            ctx=replace(ctx,automation_definition_id=row['definition_id'])
        authorization=await runtime.resolve_authorization(ctx,purpose,self.provider_profile_sha256)
        reservation=await runtime.reserve(ctx,purpose,
            {'request_hash':meta['request_hash'],'input_upper_bound':bound},authorization_id=authorization,
            provider_profile_sha256=self.provider_profile_sha256,upper_bound=reserve)
        from app.infrastructure.persistence.dependency_runtime import DependencyRuntime,DependencyScope
        pools=schema.metadata.tables['scheduler_pools'];runs=schema.metadata.tables['runs']
        async with self.engine.connect() as c:
            pool=await one(c,sa.select(pools).join(runs,runs.c.pool_id==pools.c.id).where(runs.c.id==ctx.run_id))
        if not pool:raise AgentStop('DEPENDENCY_POLICY_UNAVAILABLE')
        dependencies=DependencyRuntime(self.engine)
        permit=await dependencies.admit(DependencyScope(pool['environment_key'],'model','chat-main',self.provider_profile_sha256,
            'chat_completions','main-shared',pool['policy_version_id']),ctx,call_id=reservation['call_id'],request_hash=reservation['request_hash'],
            logical_request_key='run:'+str(ctx.run_id)+':'+meta['request_hash'],
            hard_timeout_seconds=self.settings.chat_request_timeout_seconds,reservation_id=reservation['id'])
        await runtime.dispatch_gate(reservation['id'])
        await dependencies.mark_sending(permit['id'])
        if purpose=='main':self.state.main_calls+=1
        self.state.total_calls+=1
        # The authoritative invocation/reservation is already committed. A
        # separate checkpoint failure must not hide whether a request was sent.
        return {'call_id':reservation['call_id'],'reservation_id':reservation['id'],'pricing':pricing,
            'dependency_permit_id':permit['id'],'dependency_timeout_seconds':max(0,
                (permit['expires_at']-datetime.now(timezone.utc)).total_seconds()-1),
            'dependency_deadline_limited':permit['expires_at']>=self.ctx.deadline_at}

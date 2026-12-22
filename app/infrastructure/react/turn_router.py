"""Main-model routing before a requirement exists, with its own online ledger.

No transport retry. An uncertain physical call is reserved permanently until
explicit reconciliation; replaying a message cannot obtain a fresh cost budget.
"""
import asyncio
from datetime import datetime,timezone,timedelta
from decimal import Decimal,InvalidOperation
import hashlib
import json
from uuid import uuid4,uuid5,NAMESPACE_URL
import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from pydantic import ValidationError
from app.domain.agent_contracts import AgentStop
from app.domain.state_contracts import canonical_hash,StateError
from app.domain.turn_routing import RouteProposal
from app.infrastructure.db import schema
from app.infrastructure.react.custom_endpoint import CustomEndpointTransport
from app.infrastructure.react.meter import ROOT,chat_model_settings,chat_provider,context_profile,tariff,peak_upper_tariff,usage_projection,model_profile_sha256

USAGE_ROUTING_RULE='明确提到用途时，将其写入usage_weights：游戏gaming、办公office、计算compute、渲染rendering、视频剪辑editing、存储storage、通用general；按用户表达主次保留相对权重。同一任务可有多个用途，不把“偶尔剪辑”丢弃；未提用途则留空，不从其他任务继承，不自行添加容量或性能硬门槛。'
BUDGET_SCOPE_ROUTING_RULE='用户明确选择主机、整机或台式电脑，未提显示器、键鼠等外设时，预算归该主机任务，不自动包括外设，也不因未提外设范围而填uncertainties；例如“预算10000，游戏主机推荐”可按主机预算创建generate任务。预算可以为空，未给金额本身不强制澄清。明确同时提到其他设备时，区分独立预算和共同预算；共预算分配、目标指代、互斥购买或金额确有歧义时仍填uncertainties，不擅自分配或扩大预算。'
CONVERSATION_ROUTING_RULE='在conversation_title中将当前主题提炼为8至20字的简短单行标题，最多40字；问候也有简短主题，不复制完整提示词、不虚构条件。你同时是Oria的对话助手。问候、能力介绍、普通交流和无需查证的一般解释，用conversation_answer直接自然回答，actions和uncertainties留空；不要因为没有品类、预算或已有任务就追问买什么，也不要将普通交流绑定当前采购任务。能力介绍以capability_registry为准：目前仅pc_diy开放完整推荐，耳机、音箱、显示器、键盘等未开放推荐时如实说明。需要核对具体硬件、兼容条件或厂商原文的问题，仍用knowledge动作检索，不在conversation_answer编造证据、价格、跑分或已执行工具。只有真正影响选购操作的歧义才用uncertainties；有采购动作时conversation_answer留空。'
KNOWLEDGE_ROUTING_RULE='知识问答也需要合法任务绑定：当前没有准确已存在target_task_id时，必须用intent=create_task、execution_intent=knowledge创建question任务；intent=ask仅用于已有tasks中准确UUID，不得虚构UUID或省略target_task_id。例：用户问“主机选购要确认什么？”且无已有任务，返回{"actions":[{"action_key":"pc-question","intent":"create_task","execution_intent":"knowledge","capability":"pc_diy","domain_key":"pc_tower","title":"主机选购条件","source_text":"主机选购要确认什么？"}]}；source_text必须逐字摘录当前输入。不要用ask表达新问题，不要求为了知识问答补采购预算。'


REBALANCE_ROUTING_RULE='用户明确要求重配已有主机的多个配件或重新分配配件预算时，使用 revise_task 和 generate，引用已有 tasks 里的准确任务 ID。source_text 保留明确改配和配件约束的原句，例如“其他配件换好一点，可以降低 CPU 和显卡预算，内存我要16G*2”。只有整体预算确实变更时才写 budget_minor；调整配件的预算占比不等于改变总额。单独换一件仍按已有换件路径处理。'


def route_parse_diagnostics(error):
    """Keep schema coordinates and stable error types, never provider text."""
    return [{'loc':list(item['loc']),'type':item['type']} for item in
        error.errors(include_url=False,include_context=False,include_input=False)[:16]]


class ConfiguredModelRouter:
    version='configured-main-v7-fast-routing'
    def __init__(self,engine,settings,transport=None,*,legacy_file_grant=False,policy_version_id=None,environment='development'):
        # Routing also answers lightweight conversation. Do not spend a main
        # reasoning round before deciding whether any task work is needed.
        # Copy rather than mutate the main model's user-configured defaults;
        # profile hashing and reservation now describe the effective wire mode.
        self.engine,self.settings,self.transport=engine,settings if settings._custom_chat_id else settings.model_copy(update={'chat_thinking':'disabled'}),transport
        self.legacy_file_grant,self.policy_version_id,self.environment=legacy_file_grant,policy_version_id,environment

    def for_chat_model(self, model_id):
        settings=chat_model_settings(self.settings,model_id)
        if settings is self.settings:return self
        return self.for_chat_model_settings(settings)

    def for_chat_model_settings(self, settings):
        return ConfiguredModelRouter(self.engine,settings,self.transport,legacy_file_grant=self.legacy_file_grant,
            policy_version_id=self.policy_version_id,environment=self.environment)

    async def parse_response(self,raw,uid,cid,did):
        try:
            choice=raw['choices'][0]
            if len(raw['choices'])!=1 or choice['finish_reason']!='stop' or choice['message'].get('tool_calls'):
                raise ValueError()
            return RouteProposal.model_validate_json(choice['message']['content'])
        except ValidationError as error:
            decision=schema.multitask_tables['routing_decisions']
            async with self.engine.begin() as c:
                await c.execute(decision.update().where(decision.c.id==did,decision.c.user_id==uid,
                    decision.c.conversation_id==cid,decision.c.state=='proposed').values(
                        proposal=decision.c.proposal.op('||')(sa.cast({'parse_diagnostics':route_parse_diagnostics(error)},JSONB))))
            raise AgentStop('MODEL_RESPONSE_INVALID') from None
        except (KeyError,ValueError,TypeError,IndexError):raise AgentStop('MODEL_RESPONSE_INVALID') from None

    def grant(self,uid):
        s=self.settings
        if not s.routing_allow_model_calls or not s.routing_model_grant_file:raise AgentStop('ROUTING_CALLS_PAUSED')
        path=(ROOT/s.routing_model_grant_file).resolve()
        if not path.is_relative_to(ROOT/'data/reports') or not path.is_file():raise AgentStop('ROUTING_GRANT_INVALID')
        try:g=json.loads(path.read_text('utf-8'))
        except (OSError,ValueError):raise AgentStop('ROUTING_GRANT_INVALID') from None
        if not isinstance(g,dict):raise AgentStop('ROUTING_GRANT_INVALID')
        try:
            valid=(g.get('purpose')=='routing' and g.get('state')=='approved'
                and g.get('model')==s.chat_model and g.get('base_url')==s.chat_base_url.rstrip('/')
                and str(uid) in g.get('allowed_user_ids',[]) and isinstance(g.get('approved_by'),str) and bool(g.get('approved_by'))
                and datetime.fromisoformat(g['expires_at'])>datetime.now(timezone.utc))
            limit=Decimal(str(g['limit_cny']))
            valid=valid and limit.is_finite() and 0<limit<=5 and isinstance(g['budget_id'],str) and 1<=len(g['budget_id'])<=128
        except (KeyError,ValueError,TypeError,InvalidOperation):valid=False
        if not valid:raise AgentStop('ROUTING_GRANT_INVALID')
        # Same explicit grant identity as M6; purchase budget is never consulted.
        return 'model-budget:'+canonical_hash([g['budget_id'],g['approved_by'],g['model'],g['base_url']]),limit

    async def route_for(self,uid,cid,did,text,tasks,request,shared_context=None):
        # A completed provider result is reusable even after its grant closes;
        # closure forbids NEW requests, not replaying the already-paid response.
        decisions=schema.multitask_tables['routing_decisions']
        async with self.engine.connect() as c:
            saved=(await c.execute(sa.select(decisions.c.proposal).where(decisions.c.id==did,
                decisions.c.user_id==uid,decisions.c.conversation_id==cid))).scalar_one_or_none()
            if saved and saved.get('model_proposal') is not None:
                return RouteProposal.model_validate(saved['model_proposal'])
        if not self.settings.routing_allow_model_calls:raise AgentStop('ROUTING_CALLS_PAUSED')
        if not self.legacy_file_grant:
            return await self._pg_route(uid,cid,did,text,tasks,request,shared_context)
        if self.settings._custom_chat_id:raise AgentStop('ROUTING_CALLS_PAUSED')
        project,limit=self.grant(uid)
        s=self.settings
        if not s.chat_api_key or s.chat_max_retries!=0:raise AgentStop('MODEL_NOT_CONFIGURED')
        window,output=context_profile(s)
        async with self.engine.connect() as c:
            capabilities=[dict(r) for r in (await c.execute(sa.text('''
                SELECT e.capability,e.domain_key,e.status,e.requirement_schema_ref,e.result_schema_ref
                FROM capability_entries e JOIN routing_decisions d ON d.capability_publication_id=e.publication_id
                WHERE d.id=:did AND d.user_id=:uid AND d.conversation_id=:cid
                ORDER BY e.capability,e.domain_key
            '''),{'did':did,'uid':uid,'cid':cid})).mappings()]
        if not capabilities:raise AgentStop('ROUTING_CONTEXT_UNAVAILABLE')
        summary=[{k:t.get(k) for k in ('id','title','domain_key','capability','version_number','state',
            'requirement_id','requirement_revision_id','requirement_payload','budget_group_revision_id',
            'current_result_id','build_version_id','selection_version_id')} for t in tasks]
        payload={'model':s.chat_model,'stream':False,'response_format':{'type':'json_object'},'messages':[
            {'role':'system','content':'你是Oria任务路由器。仅返回符合给定JSON Schema的对象，不执行工具。金额单位分；不确定目标或预算归属时填uncertainties且不修改任务。execution_intent区分当前明确生成配置generate、知识问答knowledge、协助澄清assist；不得从历史继承生成意图，问答和否定不得标generate。不生成build或权限身份。保留准确型号、否定、数量和来源文字。不输出思考过程。'+USAGE_ROUTING_RULE+BUDGET_SCOPE_ROUTING_RULE+CONVERSATION_ROUTING_RULE+KNOWLEDGE_ROUTING_RULE+REBALANCE_ROUTING_RULE},
            {'role':'user','content':json.dumps({'text':text,'tasks':summary,
                'target_task_id':str(request.target_task_id) if request.target_task_id else None,
                'shared_conversation':shared_context or [],
                'capability_registry':capabilities,
                'schema':RouteProposal.model_json_schema()},ensure_ascii=False,default=str)}]}
        if s.chat_temperature!='default':payload['temperature']=s.chat_temperature
        if s.chat_max_output_tokens!='default':payload['max_tokens']=s.chat_max_output_tokens
        if s.chat_thinking!='default':payload['thinking']={'type':s.chat_thinking}
        from app.infrastructure.react.public_stream import routing_text_sink
        if routing_text_sink.get() is not None:payload.update(stream=True,stream_options={'include_usage':True})
        wire=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()
        bound=len(wire)+2048
        if bound+output>window:raise AgentStop('CONTEXT_LIMIT')
        prices=tariff(model=s.chat_model);reserve=(Decimal(bound)*prices['input']+Decimal(output)*prices['output'])/1_000_000
        ledger=schema.knowledge_tables['model_invocations'];decision=schema.multitask_tables['routing_decisions']
        async with self.engine.begin() as c:
            await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:k,0))'),{'k':project})
            row=(await c.execute(sa.select(decision).where(decision.c.id==did,decision.c.user_id==uid,decision.c.conversation_id==cid).with_for_update())).mappings().one()
            if row['proposal'].get('model_proposal') is not None:return RouteProposal.model_validate(row['proposal']['model_proposal'])
            existing=(await c.execute(sa.select(ledger.c.id).where(ledger.c.routing_decision_id==did))).first()
            if existing:raise AgentStop('ROUTING_ALREADY_INVOKED')
            if row['state']!='proposed':raise AgentStop('ROUTING_STATE_CHANGED')
            # Older M6 used a different project prefix for the SAME authorization
            # identity. Namespace migration must not grant that budget twice.
            legacy='m6:'+project.removeprefix('model-budget:')
            costs=(await c.execute(sa.select(ledger.c.cost_amount,ledger.c.usage_units).where(ledger.c.project_ref.in_([project,legacy])))).mappings()
            spent=sum((r['cost_amount'] if r['cost_amount'] is not None else Decimal(r['usage_units'].get('reserved_cost_micros',0))/1_000_000 for r in costs),Decimal(0))
            if spent+reserve>limit:raise AgentStop('COST_LIMIT')
            call=uuid4()
            await c.execute(ledger.insert().values(id=uuid4(),call_id=call,context_kind='conversation_turn',routing_decision_id=did,parent_turn_id=did,user_id=uid,conversation_id=cid,
                run_id=None,attempt_id=None,offline_batch_ref=None,offline_batch_sha=None,purpose='routing',provider='deepseek',model=s.chat_model,
                requested_model=s.chat_model,request_hash=hashlib.sha256(wire).hexdigest(),state='started',started_at=sa.func.clock_timestamp(),
                attempt_index=0,usage_source='unknown',usage_completeness='unknown',known_fields={},raw_usage={},
                usage_units={'reserved_cost_micros':int(reserve*1_000_000),'input_upper_bound':bound},environment='online',project_ref=project,cost_kind='unknown'))
        raw=None;code=None;parsed=None
        try:
            async with httpx.AsyncClient(transport=self.transport or httpx.AsyncHTTPTransport(retries=0),trust_env=False,follow_redirects=False,
                    timeout=httpx.Timeout(s.chat_request_timeout_seconds,connect=s.chat_connect_timeout_seconds)) as client:
                if payload['stream']:
                    from app.infrastructure.react.public_stream import read_provider_stream
                    raw=await read_provider_stream(client,s.chat_base_url.rstrip('/')+'/chat/completions',
                        {'Authorization':'Bearer '+s.chat_api_key.get_secret_value(),'Content-Type':'application/json'},
                        wire,on_text=routing_text_sink.get(),field='conversation_answer')
                else:
                    response=await client.post(s.chat_base_url.rstrip('/')+'/chat/completions',content=wire,
                        headers={'Authorization':'Bearer '+s.chat_api_key.get_secret_value(),'Content-Type':'application/json'})
                    try:raw=response.json()
                    except ValueError:raise AgentStop('MODEL_RESPONSE_INVALID') from None
                    if response.status_code!=200:raise AgentStop('MODEL_HTTP_'+str(response.status_code))
                parsed=await self.parse_response(raw,uid,cid,did)
        except asyncio.CancelledError:code='CANCELLED';raise
        except httpx.TimeoutException:code='MODEL_TIMEOUT';raise AgentStop(code) from None
        except httpx.RequestError:code='MODEL_TRANSPORT_ERROR';raise AgentStop(code) from None
        except AgentStop as error:code=error.code;raise
        finally:
            await asyncio.shield(self.settle(uid,cid,did,call,raw,code,prices,parsed))
        return parsed

    async def _pg_route(self,uid,cid,did,text,tasks,request,shared_context):
        from app.infrastructure.retrieval.observability import tracer
        with tracer().start_as_current_span('oria.model.routing',attributes={
            'gen_ai.request.model':self.settings.chat_model,'gen_ai.provider.name':chat_provider(self.settings),
            'langfuse.observation.type':'span'},record_exception=False,set_status_on_exception=False):
            return await self._pg_route_observed(uid,cid,did,text,tasks,request,shared_context)

    async def _pg_route_observed(self,uid,cid,did,text,tasks,request,shared_context):
        from app.infrastructure.persistence.model_cost import CostRuntime,CallContext
        from app.infrastructure.persistence.dependency_runtime import DependencyRuntime,DependencyScope
        from app.infrastructure.persistence.run_state import one
        s=self.settings
        decision=schema.metadata.tables['routing_decisions'];pools=schema.metadata.tables['scheduler_pools']
        async with self.engine.connect() as c:
            row=await one(c,sa.select(decision).where(decision.c.id==did,decision.c.user_id==uid,decision.c.conversation_id==cid))
            if not row or row['state']!='proposed':raise AgentStop('ROUTING_STATE_CHANGED')
            policy=self.policy_version_id
            if policy is None:
                policy=(await c.execute(sa.select(pools.c.policy_version_id).where(pools.c.environment_key==self.environment,
                    pools.c.pool_key=='chat_interactive'))).scalar_one_or_none()
            capabilities=[dict(r) for r in (await c.execute(sa.text('''SELECT e.capability,e.domain_key,e.status,e.requirement_schema_ref,e.result_schema_ref
                FROM capability_entries e JOIN routing_decisions d ON d.capability_publication_id=e.publication_id
                WHERE d.id=:did AND d.user_id=:uid AND d.conversation_id=:cid ORDER BY e.capability,e.domain_key'''),
                {'did':did,'uid':uid,'cid':cid})).mappings()]
        if not policy:raise AgentStop('DEPENDENCY_POLICY_UNAVAILABLE')
        if not capabilities:raise AgentStop('ROUTING_CONTEXT_UNAVAILABLE')
        context=CallContext('conversation_turn',uid,routing_decision_id=did,parent_turn_id=did,conversation_id=cid,
            deadline_at=row['created_at']+timedelta(seconds=90),provider=chat_provider(s),model=s.chat_model)
        profile=model_profile_sha256(s);cost=CostRuntime(self.engine)
        try:authorization=await cost.resolve_authorization(context,'routing',profile)
        except StateError as error:
            if error.code=='MODEL_GRANT_CLOSED':raise AgentStop('ROUTING_CALLS_PAUSED') from error
            raise AgentStop(error.code) from error
        if not s.chat_api_key or s.chat_max_retries!=0:raise AgentStop('MODEL_NOT_CONFIGURED')
        summary=[{k:t.get(k) for k in ('id','title','domain_key','capability','version_number','state',
            'requirement_id','requirement_revision_id','requirement_payload','budget_group_revision_id',
            'current_result_id','build_version_id','selection_version_id')} for t in tasks]
        payload={'model':s.chat_model,'stream':False,'response_format':{'type':'json_object'},'messages':[
            {'role':'system','content':'你是Oria任务路由器。仅返回给定JSON Schema对象，不执行工具。金额单位分；目标、预算、继续来源不清时填uncertainties。execution_intent区分当前明确生成配置generate、知识问答knowledge、协助澄清assist；不得从历史继承生成意图，问答和否定不得标generate。不生成build或权限身份。保留准确型号、否定、数量和来源文字，不输出隐藏思考。'+USAGE_ROUTING_RULE+BUDGET_SCOPE_ROUTING_RULE+CONVERSATION_ROUTING_RULE+KNOWLEDGE_ROUTING_RULE+REBALANCE_ROUTING_RULE},
            {'role':'user','content':json.dumps({'text':text,'tasks':summary,'target_task_id':str(request.target_task_id) if request.target_task_id else None,
                'shared_conversation':shared_context or [],'capability_registry':capabilities,'schema':RouteProposal.model_json_schema()},ensure_ascii=False,default=str)}]}
        if s.chat_temperature!='default':payload['temperature']=s.chat_temperature
        if s.chat_max_output_tokens!='default':payload['max_tokens']=s.chat_max_output_tokens
        if s.chat_thinking!='default':payload['thinking']={'type':s.chat_thinking}
        from app.infrastructure.react.public_stream import routing_text_sink
        if s._custom_chat_own_key or routing_text_sink.get() is not None:
            payload.update(stream=True,stream_options={'include_usage':True})
        wire=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode();bound=len(wire)+2048
        window,output=context_profile(s)
        if bound+output>window:raise AgentStop('CONTEXT_LIMIT')
        prices=False if s._custom_chat_own_key else peak_upper_tariff(s.chat_model)
        upper=(Decimal(bound)*prices['input']+Decimal(output)*prices['output'])/1_000_000 if prices else Decimal(0)
        reservation=await cost.reserve(context,'routing',payload,authorization_id=authorization,provider_profile_sha256=profile,
            upper_bound=upper,call_id=uuid5(NAMESPACE_URL,'oria:routing:'+str(did)))
        raw=None;parsed=None;code=None;dispatched=False
        async def gate():
            nonlocal dispatched
            await cost.dispatch_gate(reservation['id']);dispatched=True
        async def physical():
            nonlocal raw,parsed
            transport=self.transport or (CustomEndpointTransport() if s._custom_chat_own_key else httpx.AsyncHTTPTransport(retries=0))
            async with httpx.AsyncClient(transport=transport,trust_env=False,follow_redirects=False,
                    timeout=httpx.Timeout(s.chat_request_timeout_seconds,connect=s.chat_connect_timeout_seconds)) as client:
                if payload['stream']:
                    from app.infrastructure.react.public_stream import read_provider_stream
                    raw=await read_provider_stream(client,s.chat_base_url.rstrip('/')+'/chat/completions',
                        {'Authorization':'Bearer '+s.chat_api_key.get_secret_value(),'Content-Type':'application/json'},
                        wire,on_text=routing_text_sink.get(),field='conversation_answer')
                else:
                    response=await client.post(s.chat_base_url.rstrip('/')+'/chat/completions',content=wire,
                        headers={'Authorization':'Bearer '+s.chat_api_key.get_secret_value(),'Content-Type':'application/json'})
                    if response.status_code!=200:
                        error=AgentStop('MODEL_HTTP_'+str(response.status_code));error.status_code=response.status_code
                        raise error
                    try:raw=response.json()
                    except ValueError:raise AgentStop('MODEL_RESPONSE_INVALID') from None
                parsed=await self.parse_response(raw,uid,cid,did)
                return parsed
        try:
            parsed=await DependencyRuntime(self.engine).invoke(DependencyScope(self.environment,'model','chat-main',profile,
                'chat_completions','main-shared',policy),context,invoke=physical,logical_request_key='routing:'+str(did),
                request_hash=reservation['request_hash'],hard_timeout_seconds=min(90,s.chat_request_timeout_seconds),
                reservation_id=reservation['id'],call_id=reservation['call_id'],dispatch_gate=gate)
        except asyncio.CancelledError:code='CANCELLED';raise
        except BaseException as error:code=getattr(error,'code',type(error).__name__);raise
        finally:
            if dispatched:
                usage=usage_projection(raw if isinstance(raw,dict) else None,code,prices)
                await asyncio.shield(cost.settle(reservation['id'],cost_amount=usage['cost_amount'],cost_kind='estimated',
                    usage={k:usage[k] for k in ('input_tokens','output_tokens','cached_input_tokens') if usage[k] is not None},outcome=usage['state']))
        async with self.engine.begin() as c:
            current=await one(c,sa.select(decision).where(decision.c.id==did,decision.c.user_id==uid).with_for_update())
            if current['state']=='proposed':await c.execute(decision.update().where(decision.c.id==did).values(
                proposal={**current['proposal'],'model_proposal':parsed.model_dump(mode='json')}))
        return parsed

    async def settle(self,uid,cid,did,call,raw,code,prices,parsed):
        ledger=schema.knowledge_tables['model_invocations'];decision=schema.multitask_tables['routing_decisions']
        changes=usage_projection(raw if isinstance(raw,dict) else None,code,prices)
        if changes['cost_amount'] is not None:changes['cost_amount']=Decimal(changes['cost_amount'])
        async with self.engine.begin() as c:
            row=(await c.execute(sa.select(ledger).where(ledger.c.call_id==call,ledger.c.routing_decision_id==did,
                ledger.c.user_id==uid,ledger.c.conversation_id==cid).with_for_update())).mappings().one()
            if row['settlement_version']!=0:return
            await c.execute(ledger.update().where(ledger.c.id==row['id'],ledger.c.settlement_version==0).values(**changes,
                settlement_version=1,settlement_hash=canonical_hash(changes),finished_at=sa.func.clock_timestamp()))
            if parsed is not None:
                prior=(await c.execute(sa.select(decision.c.proposal).where(decision.c.id==did).with_for_update())).scalar_one()
                await c.execute(decision.update().where(decision.c.id==did,decision.c.state=='proposed').values(
                    proposal=prior|{'model_proposal':parsed.model_dump(mode='json')}))

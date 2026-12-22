"""One PostgreSQL identity/reservation ledger for every physical model call.

No endpoint, key, model fallback, or automatic paid call is configured here.
Network work is an explicitly injected callable and runs outside transactions.
"""
from dataclasses import asdict, dataclass,replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal,ROUND_CEILING
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo
import asyncio
import sqlalchemy as sa

from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.persistence.run_state import db_now, one, owned, fenced
from app.infrastructure.persistence.cost_exposure import ACTION,exposure_floors,budget_totals


@dataclass(frozen=True)
class CallContext:
    kind: str
    user_id: UUID | None
    operation_id: UUID | None = None
    run_id: UUID | None = None
    attempt_id: UUID | None = None
    parent_turn_id: UUID | None = None
    routing_decision_id: UUID | None = None
    conversation_id: UUID | None = None
    task_id: UUID | None = None
    root_run_id: UUID | None = None
    offline_batch_ref: str | None = None
    offline_batch_sha: str | None = None
    worker_id: str | None = None
    fence: int | None = None
    slot_epoch: int | None = None
    deadline_at: datetime | None = None
    automation_definition_id: UUID | None = None
    automation_occurrence_id: UUID | None = None
    provider: str | None = None
    model: str | None = None

    def validate(self):
        if self.kind not in {'run','conversation_turn','online_operation','offline_batch'}:
            raise StateError('MODEL_CONTEXT_INVALID','模型调用关联无效',422)
        if self.kind == 'run':
            valid = all(x is not None for x in (self.user_id,self.run_id,self.attempt_id,self.worker_id,self.fence))
        elif self.kind == 'conversation_turn':
            valid = all(x is not None for x in (self.user_id,self.conversation_id,self.routing_decision_id)) and self.parent_turn_id == self.routing_decision_id
        elif self.kind == 'online_operation':
            valid = self.user_id is not None and self.operation_id is not None
        else:
            valid = bool(self.offline_batch_ref and self.offline_batch_sha and len(self.offline_batch_sha)==64)
        if not valid or (self.kind != 'run' and (self.run_id or self.attempt_id)) or (self.kind != 'offline_batch' and (self.offline_batch_ref or self.offline_batch_sha)):
            raise StateError('MODEL_CONTEXT_INVALID','模型调用关联不完整',422)
        return self

    @property
    def scope_key(self):
        self.validate()
        if self.automation_occurrence_id: return 'automation:'+str(self.automation_occurrence_id)
        if self.kind == 'run': return 'run:'+str(self.root_run_id or self.run_id)
        if self.kind == 'conversation_turn': return f'turn:{self.user_id}:{self.conversation_id}:{self.parent_turn_id}'
        if self.kind == 'online_operation': return 'operation:'+str(self.operation_id)
        return 'offline:'+canonical_hash([self.offline_batch_ref,self.offline_batch_sha])

    def payload(self):
        return {k:(str(v) if isinstance(v,UUID) else v.isoformat() if isinstance(v,datetime) else v)
                for k,v in asdict(self).items() if v is not None}

    @classmethod
    def from_payload(cls, payload):
        result=dict(payload)
        for k in cls.__dataclass_fields__:
            if k.endswith('_id') and k!='worker_id' and result.get(k) is not None: result[k]=UUID(result[k])
        if result.get('deadline_at'): result['deadline_at']=datetime.fromisoformat(result['deadline_at'])
        return cls(**result)


def period_bounds(now, kind, timezone_name):
    local=now.astimezone(ZoneInfo(timezone_name))
    start=local.replace(hour=0,minute=0,second=0,microsecond=0)
    if kind=='calendar_day': end=start+timedelta(days=1)
    elif kind=='calendar_week':
        start-=timedelta(days=start.weekday());end=start+timedelta(days=7)
    elif kind=='calendar_month':
        start=start.replace(day=1)
        end=start.replace(year=start.year+1,month=1) if start.month==12 else start.replace(month=start.month+1)
    else: raise StateError('MODEL_GRANT_INVALID','费用授权周期无效',422)
    return start.astimezone(timezone.utc),end.astimezone(timezone.utc)


class CostRuntime:
    def __init__(self,engine,metadata=None):
        if metadata is None:
            from app.infrastructure.db.schema import metadata
        self.engine,self.t=engine,metadata.tables

    async def _automation_on(self,c,context,now,*,authorization_id=None,lock=False):
        if context.automation_occurrence_id is None:
            if context.automation_definition_id is not None:raise StateError('MODEL_CONTEXT_INVALID','自动化模型调用缺少准确执行批次',403)
            if context.kind=='run':
                run=await owned(c,self.t['runs'],context.run_id,context.user_id)
                op=await owned(c,self.t['operations'],run['operation_id'],context.user_id)
                if op.get('actor_type')=='automation':
                    request=op['input_payload'].get('agent_request',{})
                    occurrence=request.get('source_occurrence_id')
                    if occurrence:context=replace(context,automation_occurrence_id=UUID(occurrence))
                    else:raise StateError('MODEL_CONTEXT_INVALID','自动化运行缺少准确费用批次',403)
            if context.automation_occurrence_id is None:return context,None
        occurrence=await owned(c,self.t['automation_occurrences'],context.automation_occurrence_id,context.user_id)
        definition=await owned(c,self.t['automation_definitions'],occurrence['definition_id'],context.user_id,lock=lock)
        if lock:occurrence=await owned(c,self.t['automation_occurrences'],context.automation_occurrence_id,context.user_id,lock=True)
        revision=await owned(c,self.t['automation_revisions'],occurrence['revision_id'],context.user_id)
        bound=revision['model_cost_authorization_id']
        if (bound is None or authorization_id is not None and bound!=authorization_id
            or context.automation_definition_id is not None and context.automation_definition_id!=definition['id']
            or occurrence['state'] not in {'queued','running'} or occurrence['deadline_at']<=now
            or definition['current_revision_id']!=revision['id'] or definition['control_epoch']!=occurrence['accepted_control_epoch']
            or occurrence['consent_event_id']!=revision['consent_event_id'] or revision['consent_event_id'] is None
            or definition['state']!='enabled' and not (definition['state']=='paused' and occurrence['trigger_kind']=='manual')):
            raise StateError('AUTOMATION_MODEL_NOT_AUTHORIZED','当前自动化没有匹配的模型调用授权',403)
        if context.kind=='run' and (context.root_run_id or context.run_id)!=occurrence['run_id']:
            raise StateError('MODEL_CONTEXT_INVALID','模型费用不属于本次自动化执行',403)
        normalized=replace(context,automation_definition_id=definition['id'])
        return normalized,{'authorization_id':bound,'single_execution_limit':revision['single_execution_cost_limit'],
            'period_limit':revision['period_cost_limit'],'lifetime_limit':revision['lifetime_cost_limit'],
            'currency':revision['cost_currency']}

    async def resolve_authorization(self,context,purpose,provider_profile_sha256):
        """Interactive calls use normal metered access (None).

        Automation and offline work still resolve one exact approved grant;
        normal access never creates a grant or reopens a historical allowance.
        """
        context.validate();t=self.t['model_cost_authorizations']
        async with self.engine.connect() as c:
            now=await db_now(c)
            context,automation=await self._automation_on(c,context,now)
            if context.kind!='offline_batch' and automation is None:
                await self._context_on(c,context,now)
                return None
            rows=[dict(r) for r in (await c.execute(sa.select(t).where(t.c.user_id==context.user_id,
                t.c.state=='active',t.c.valid_from<=now,t.c.expires_at>now))).mappings()]
        matches=[]
        for row in rows:
            if automation is not None and row['id']!=automation['authorization_id']:continue
            if automation is not None and row['automation_definition_id']!=context.automation_definition_id:continue
            scope=row['authorized_payload']
            if canonical_hash(scope)!=row['authorized_payload_sha256']:continue
            if purpose not in scope.get('purposes',[]) or provider_profile_sha256 not in scope.get('provider_profile_sha256s',[]):continue
            if any(scope.get(k) is not None and scope[k]!=str(getattr(context,k)) for k in
                ('conversation_id','task_id','automation_definition_id')):continue
            if row['automation_definition_id'] is not None and row['automation_definition_id']!=context.automation_definition_id:continue
            if context.kind=='offline_batch' and scope.get('offline_batch_sha')!=context.offline_batch_sha:continue
            matches.append(row['id'])
        if not matches:raise StateError('MODEL_GRANT_CLOSED','当前请求没有有效模型费用授权',403)
        if len(matches)!=1:raise StateError('MODEL_GRANT_AMBIGUOUS','存在多个适用授权，请明确选择',409)
        return matches[0]

    async def authorize(self,user_id,authorization_id,approval_event_id,payload,*,single_execution_limit,
                        period_limit,lifetime_limit,expires_at,period_kind='calendar_day',
                        period_timezone='Asia/Shanghai',supersedes_id=None):
        """Materialize an already-approved immutable audit decision; this method
        cannot manufacture consent or recharge a closed authorization.
        """
        amounts=[Decimal(str(v)) for v in (single_execution_limit,period_limit,lifetime_limit)]
        if any(not v.is_finite() or v<0 for v in amounts):raise StateError('MODEL_GRANT_INVALID','费用授权金额无效',422)
        maximum=payload.get('maximum_physical_calls')
        if maximum is not None and (type(maximum) is not int or maximum<=0):
            raise StateError('MODEL_GRANT_INVALID','调用次数上限必须为正整数',422)
        t=self.t['model_cost_authorizations']
        async with self.engine.begin() as c:
            now=await db_now(c);period_bounds(now,period_kind,period_timezone)
            approval=await one(c,sa.select(self.t['governance_audit_events']).where(self.t['governance_audit_events'].c.id==approval_event_id))
            if not approval or approval['owner_user_id']!=user_id or approval['outcome']!='applied' or approval['action']!='model_cost.authorize' or approval['subject_id']!=authorization_id or approval['snapshot_sha256']!=canonical_hash(payload):
                raise StateError('MODEL_GRANT_UNAPPROVED','模型费用授权缺少准确批准记录',403)
            if expires_at<=now:raise StateError('MODEL_GRANT_INVALID','费用授权已过期',422)
            old=await one(c,sa.select(t).where(t.c.id==authorization_id))
            if old:
                if old['user_id']!=user_id or old['approval_event_id']!=approval_event_id or old['authorized_payload_sha256']!=canonical_hash(payload):
                    raise StateError('IDEMPOTENCY_CONFLICT','费用授权身份冲突')
                return old
            version=1
            if supersedes_id:
                previous=await owned(c,t,supersedes_id,user_id,lock=True);version=previous['authorization_version']+1
                if previous['state']=='active':await c.execute(t.update().where(t.c.id==supersedes_id).values(state='closed',closed_at=now,revocation_reason='SUPERSEDED'))
            return await one(c,t.insert().values(id=authorization_id,user_id=user_id,authorization_version=version,
                supersedes_id=supersedes_id,approval_event_id=approval_event_id,authorized_payload=payload,
                authorized_payload_sha256=canonical_hash(payload),automation_definition_id=UUID(payload['automation_definition_id']) if payload.get('automation_definition_id') else None,
                valid_from=now,expires_at=expires_at,currency='CNY',single_execution_limit=amounts[0],period_limit=amounts[1],
                lifetime_limit=amounts[2],period_kind=period_kind,period_timezone=period_timezone,
                period_policy_sha256=canonical_hash([period_kind,period_timezone])).returning(t))

    async def close(self,user_id,authorization_id,reason='CLOSED_BY_USER'):
        t=self.t['model_cost_authorizations']
        async with self.engine.begin() as c:
            row=await owned(c,t,authorization_id,user_id,lock=True)
            if row['state']!='active':return row
            return await one(c,t.update().where(t.c.id==authorization_id).values(state='closed',closed_at=await db_now(c),revocation_reason=reason).returning(t))

    async def _context_on(self,c,ctx,now):
        ctx.validate()
        if ctx.deadline_at is not None and ctx.deadline_at <= now:
            raise StateError('RUN_DEADLINE_EXCEEDED','执行期限已过')
        if ctx.kind=='run':
            run,_=await fenced(c,ctx.run_id,ctx.worker_id,ctx.fence,ctx.user_id)
            if run['run_kind']=='expert':
                parent=await owned(c,self.t['runs'],run['parent_run_id'],ctx.user_id)
                if parent['state']!='running' or parent['cancel_requested_at'] is not None:
                    raise StateError('CANCELLED','协调运行已终结')
            attempt=await one(c,sa.select(self.t['run_attempts']).where(
                self.t['run_attempts'].c.id==ctx.attempt_id,self.t['run_attempts'].c.run_id==ctx.run_id))
            if not attempt or attempt['fencing_token']!=ctx.fence: raise StateError('LEASE_LOST','模型调用租约已变化')
            if run.get('pool_id') is not None and (run['scheduler_state']!='active' or run['slot_epoch']!=ctx.slot_epoch or not run['slot_expires_at'] or run['slot_expires_at']<=now):
                raise StateError('SLOT_LOST','执行槽已释放')
            return min(ctx.deadline_at,run['deadline_at']) if ctx.deadline_at else run['deadline_at']
        elif ctx.kind=='online_operation':
            op=await owned(c,self.t['operations'],ctx.operation_id,ctx.user_id)
            if op['state']!='accepted': raise StateError('OPERATION_CLOSED','操作已终结')
            if ctx.conversation_id and op.get('conversation_id')!=ctx.conversation_id: raise StateError('NOT_FOUND','操作不存在',404)
            if ctx.task_id and op.get('task_id')!=ctx.task_id:raise StateError('NOT_FOUND','任务操作不存在',404)
            seconds=90
            if op['operation_type']=='skill.extract' and op.get('input_payload',{}).get('extraction_policy')=='whole-turn-map-reduce-v1':
                frozen=op['input_payload'].get('deadline_seconds')
                if type(frozen) is int and 180<=frozen<=900:seconds=frozen
            original_deadline=op['created_at']+timedelta(seconds=seconds)
            deadline=min(ctx.deadline_at,original_deadline) if ctx.deadline_at else original_deadline
            if deadline<=now:raise StateError('RUN_DEADLINE_EXCEEDED','操作原始期限已过')
            return deadline
        elif ctx.kind=='conversation_turn':
            row=await owned(c,self.t['routing_decisions'],ctx.routing_decision_id,ctx.user_id)
            if row['conversation_id']!=ctx.conversation_id or row['state']=='rejected': raise StateError('NOT_FOUND','会话轮次不存在',404)
            deadline=min(ctx.deadline_at,row['created_at']+timedelta(seconds=90)) if ctx.deadline_at else row['created_at']+timedelta(seconds=90)
            if deadline<=now:raise StateError('RUN_DEADLINE_EXCEEDED','会话轮次原始期限已过')
            return deadline
        # Offline identity is registered by the caller's immutable batch manifest;
        # the grant must explicitly name its SHA, never infer online as offline.

    async def _grant_on(self,c,ctx,authorization_id,purpose,profile,now):
        if authorization_id is None:
            if ctx.kind=='offline_batch' or ctx.automation_occurrence_id is not None:
                raise StateError('MODEL_GRANT_CLOSED','后台批次仍需明确费用授权',403)
            return None
        grant=await owned(c,self.t['model_cost_authorizations'],authorization_id,ctx.user_id,lock=True)
        if grant['state']!='active' or not grant['valid_from']<=now<grant['expires_at']:
            raise StateError('MODEL_GRANT_CLOSED','模型费用授权当前不可用')
        scope=grant['authorized_payload']
        if canonical_hash(scope)!=grant['authorized_payload_sha256']:
            raise StateError('MODEL_GRANT_INVALID','模型费用授权指纹无效')
        if purpose not in scope.get('purposes',[]) or profile not in scope.get('provider_profile_sha256s',[]):
            raise StateError('MODEL_SCOPE_DENIED','本调用不在费用授权范围内',403)
        for key in ('conversation_id','task_id','automation_definition_id'):
            if scope.get(key) is not None and scope[key]!=str(getattr(ctx,key)):
                raise StateError('MODEL_SCOPE_DENIED','费用授权作用域不符',403)
        if ctx.kind=='offline_batch' and scope.get('offline_batch_sha')!=ctx.offline_batch_sha:
            raise StateError('MODEL_SCOPE_DENIED','离线批次未获授权',403)
        return grant

    async def reserve(self,ctx,purpose,payload,*,authorization_id,provider_profile_sha256,upper_bound,call_id=None):
        async with self.engine.begin() as c:
            return await self.reserve_on(c,ctx,purpose,payload,authorization_id=authorization_id,
                provider_profile_sha256=provider_profile_sha256,upper_bound=upper_bound,call_id=call_id)

    async def _budget_on(self,c,grant,ctx,now):
        # Called with the exact grant locked, before any physical dispatch.
        grants=self.t['model_cost_authorizations'];r=self.t['model_call_reservations'];ledger=self.t['model_invocations']
        condition=grants.c.id==grant['id']
        if grant['automation_definition_id'] is not None:
            condition=sa.and_(grants.c.user_id==ctx.user_id,grants.c.automation_definition_id==grant['automation_definition_id'])
            await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),
                {'key':'model-automation:'+str(grant['automation_definition_id'])})
        family=[dict(x) for x in (await c.execute(sa.select(grants).where(condition))).mappings()]
        ids=[x['id'] for x in family]
        rows=(await c.execute(sa.select(r,ledger.c.cost_amount).outerjoin(ledger,r.c.invocation_id==ledger.c.id)
            .where(r.c.authorization_id.in_(ids)))).mappings().all()
        audit=self.t['governance_audit_events']
        events=(await c.execute(sa.select(audit).where(audit.c.subject_id.in_(ids),audit.c.action==ACTION,
            audit.c.outcome=='applied'))).mappings().all()
        floors=exposure_floors(rows,events,family)
        start,end=period_bounds(now,grant['period_kind'],grant['period_timezone'])
        return budget_totals(rows,floors,start=start,end=end,scope_key=ctx.scope_key)

    @staticmethod
    def _check_budget(grant,totals,upper=Decimal(0)):
        if any(totals[k]+upper>grant[limit] for k,limit in (
            ('lifetime','lifetime_limit'),('period','period_limit'),('execution','single_execution_limit'))):
            raise StateError('COST_LIMIT','模型调用费用上限已达到')

    async def reserve_on(self,c,ctx,purpose,payload,*,authorization_id,provider_profile_sha256,upper_bound,call_id=None):
        ctx.validate();upper=Decimal(str(upper_bound));call_id=call_id or uuid4()
        if not upper.is_finite() or upper<0: raise StateError('MODEL_COST_INVALID','费用预留必须为非负有限值',422)
        upper=upper.quantize(Decimal('.00000001'),rounding=ROUND_CEILING)
        now=await db_now(c)
        ctx,automation=await self._automation_on(c,ctx,now,authorization_id=authorization_id)
        # Shared grant first, then operation/root. All callers use this order.
        grant=await self._grant_on(c,ctx,authorization_id,purpose,provider_profile_sha256,now)
        if automation is not None:
            ctx,automation=await self._automation_on(c,ctx,now,authorization_id=authorization_id,lock=True)
            if grant['currency']!=automation['currency'] or grant['automation_definition_id']!=ctx.automation_definition_id:
                raise StateError('MODEL_SCOPE_DENIED','自动化费用授权未准确绑定定义',403)
            grant={**grant,**{k:min(grant[k],automation[k]) for k in ('single_execution_limit','period_limit','lifetime_limit')}}
        request_hash=canonical_hash(payload)
        r=self.t['model_call_reservations']
        old=await one(c,sa.select(r).where(r.c.call_id==call_id))
        if old:
            if old['user_id']!=ctx.user_id or old['request_hash']!=request_hash or old['authorization_id']!=authorization_id or old['execution_scope_key']!=ctx.scope_key:
                raise StateError('IDEMPOTENCY_CONFLICT','调用身份已用于其他请求')
            return old
        await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),
            {'key':'model-execution:'+ctx.scope_key})
        deadline=await self._context_on(c,ctx,now)
        if deadline is not None:ctx=replace(ctx,deadline_at=deadline)
        period_kind,period_timezone=(grant['period_kind'],grant['period_timezone']) if grant else ('calendar_day','Asia/Shanghai')
        start,end=period_bounds(now,period_kind,period_timezone)
        # Replacement automation grants retain their family's previous exposure.
        if grant is not None:self._check_budget(grant,await self._budget_on(c,grant,ctx,now),upper)
        return await one(c,r.insert().values(id=uuid4(),call_id=call_id,authorization_id=authorization_id,
            user_id=ctx.user_id,context_kind=ctx.kind,operation_id=ctx.operation_id,run_id=ctx.run_id,
            attempt_id=ctx.attempt_id,routing_decision_id=ctx.routing_decision_id,parent_turn_id=ctx.parent_turn_id,
            automation_definition_id=ctx.automation_definition_id,automation_occurrence_id=ctx.automation_occurrence_id,
            request_hash=request_hash,purpose=purpose,provider_profile_sha256=provider_profile_sha256,
            reserved_amount=upper,currency=grant['currency'] if grant else 'CNY',period_start_at=start,period_end_at=end,
            period_policy_sha256=grant['period_policy_sha256'] if grant else canonical_hash([period_kind,period_timezone]),execution_scope_key=ctx.scope_key,
            context_payload=ctx.payload()).returning(r))

    async def dispatch_gate(self,reservation_id):
        async with self.engine.begin() as c: return await self.dispatch_gate_on(c,reservation_id)

    async def dispatch_gate_on(self,c,reservation_id):
        r=self.t['model_call_reservations'];ledger=self.t['model_invocations']
        initial=await one(c,sa.select(r).where(r.c.id==reservation_id))
        if not initial: raise StateError('NOT_FOUND','调用预留不存在',404)
        ctx=CallContext.from_payload(initial['context_payload']);now=await db_now(c)
        grant=await self._grant_on(c,ctx,initial['authorization_id'],initial['purpose'],initial['provider_profile_sha256'],now)
        ctx,automation=await self._automation_on(c,ctx,now,authorization_id=initial['authorization_id'],lock=True)
        if automation is not None and grant['automation_definition_id']!=ctx.automation_definition_id:
            raise StateError('MODEL_SCOPE_DENIED','自动化不可借用一般模型授权',403)
        if automation is not None:
            if grant['currency']!=automation['currency']:
                raise StateError('MODEL_SCOPE_DENIED','自动化费用币种不符',403)
            grant={**grant,**{k:min(grant[k],automation[k]) for k in ('single_execution_limit','period_limit','lifetime_limit')}}
        await c.execute(sa.text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),
            {'key':'model-execution:'+ctx.scope_key})
        await self._context_on(c,ctx,now)
        row=await one(c,sa.select(r).where(r.c.id==reservation_id).with_for_update())
        if row['state']!='reserved': raise StateError('MODEL_ALREADY_DISPATCHED','调用已经发送或终结')
        # A trusted correction may have arrived after reserve. The current row
        # is already counted; do not add its reservation a second time.
        if grant is not None:self._check_budget(grant,await self._budget_on(c,grant,ctx,now))
        counts=(await c.execute(sa.select(sa.func.count()).select_from(r).where(
            r.c.execution_scope_key==ctx.scope_key,r.c.state.in_(['dispatched','unknown','settled'])))).scalar_one()
        maximum=grant['authorized_payload'].get('maximum_physical_calls') if grant else None
        if maximum is not None:
            if type(maximum) is not int or maximum<=0:raise StateError('MODEL_GRANT_INVALID','调用次数上限无效',422)
            grant_calls=(await c.execute(sa.select(sa.func.count()).select_from(r).where(
                r.c.authorization_id==row['authorization_id'],r.c.state.in_(['dispatched','unknown','settled'])))).scalar_one()
            if grant_calls>=maximum:raise StateError('MODEL_BUDGET_EXHAUSTED','本次授权调用次数已达到上限')
        mains=(await c.execute(sa.select(sa.func.count()).select_from(r).where(
            r.c.execution_scope_key==ctx.scope_key,r.c.purpose=='main',r.c.state.in_(['dispatched','unknown','settled'])))).scalar_one()
        if counts>=20 or row['purpose']=='main' and mains>=12: raise StateError('MODEL_BUDGET_EXHAUSTED','调用次数已达到上限')
        if row['purpose']=='expert':
            child_calls=(await c.execute(sa.select(sa.func.count()).where(r.c.run_id==ctx.run_id,
                r.c.state.in_(['dispatched','unknown','settled'])))).scalar_one()
            if child_calls>=6:raise StateError('EXPERT_MODEL_LIMIT','专家调用次数已达到上限')
        # Grant lock serializes the family reservation/dispatch counters.
        invocation_id=uuid4()
        published_profile=grant['authorized_payload'].get('provider_profiles',{}).get(row['provider_profile_sha256'],{}) if grant else {
            'provider':ctx.provider or 'configured','model':ctx.model or row['provider_profile_sha256']}
        from app.infrastructure.retrieval.observability import current_ids,record_call_start
        record_call_start(row['call_id'],ctx,row['purpose'],row['provider_profile_sha256'])
        trace_id,span_id=current_ids()
        values=dict(id=invocation_id,call_id=row['call_id'],context_kind=ctx.kind,operation_id=ctx.operation_id,
            reservation_id=row['id'],run_id=ctx.run_id,attempt_id=ctx.attempt_id,user_id=ctx.user_id,
            conversation_id=ctx.conversation_id,routing_decision_id=ctx.routing_decision_id,parent_turn_id=ctx.parent_turn_id,
            purpose=row['purpose'],provider=published_profile.get('provider','configured'),model=published_profile.get('model',row['provider_profile_sha256']),
            requested_model=published_profile.get('model',row['provider_profile_sha256']),request_hash=row['request_hash'],state='started',
            started_at=now,offline_batch_ref=ctx.offline_batch_ref,offline_batch_sha=ctx.offline_batch_sha,
            attempt_index=0,usage_source='unknown',usage_completeness='unknown',known_fields={},raw_usage={},
            usage_units={'reserved_cost_micros':int(row['reserved_amount']*1_000_000)},environment='offline' if ctx.kind=='offline_batch' else 'online',
            project_ref='authorization:'+str(row['authorization_id']) if row['authorization_id'] else 'online:'+ctx.scope_key,cost_kind='unknown',trace_id=trace_id,span_id=span_id)
        await c.execute(ledger.insert().values(**values))
        return await one(c,r.update().where(r.c.id==row['id'],r.c.state=='reserved').values(
            state='dispatched',dispatch_started_at=now,invocation_id=invocation_id).returning(r))

    async def settle(self,reservation_id,*,cost_amount=None,usage=None,outcome='succeeded',evidence_ref=None,not_sent=False,cost_kind='reported'):
        r=self.t['model_call_reservations'];ledger=self.t['model_invocations']
        async with self.engine.begin() as c:
            row=await one(c,sa.select(r).where(r.c.id==reservation_id).with_for_update())
            if not row: raise StateError('NOT_FOUND','预留不存在',404)
            if row['state'] in {'settled','released_not_sent'}: return row
            if not_sent:
                if row['state']!='reserved' or not evidence_ref: raise StateError('MODEL_SEND_UNCERTAIN','不能证明未发送，费用预留继续保留')
                return await one(c,r.update().where(r.c.id==row['id']).values(state='released_not_sent',
                    settled_at=await db_now(c),outcome_evidence_ref=evidence_ref,settlement_version=row['settlement_version']+1).returning(r))
            if row['state'] not in {'dispatched','unknown'}: raise StateError('MODEL_NOT_DISPATCHED','未发送调用不能结算')
            known=cost_amount is not None
            if cost_kind not in {'reported','estimated'}:raise StateError('MODEL_COST_INVALID','费用性质无效',422)
            cost=Decimal(str(cost_amount)) if known else None
            if known and (not cost.is_finite() or cost<0): raise StateError('MODEL_COST_INVALID','实际费用无效',422)
            usage=usage or {}
            for key in ('input_tokens','output_tokens','cached_input_tokens'):
                if usage.get(key) is not None and (type(usage[key]) is not int or usage[key]<0): raise StateError('USAGE_INVALID','用量无效',422)
            if any(type(v) in (int,float) and (not Decimal(str(v)).is_finite() or v<0) for v in usage.values()):
                raise StateError('USAGE_INVALID','模型用量必须为非负有限数值',422)
            prior=await one(c,sa.select(ledger).where(ledger.c.id==row['invocation_id']).with_for_update())
            fingerprint=canonical_hash([str(cost) if cost is not None else None,usage,outcome,cost_kind,evidence_ref])
            if prior['settlement_hash']==fingerprint:return row
            reported={k:usage.get(k) if usage.get(k) is not None else prior[k]
                for k in ('input_tokens','output_tokens','cached_input_tokens')}
            if reported['input_tokens'] is not None and reported['cached_input_tokens'] is not None and reported['cached_input_tokens']>reported['input_tokens']:
                raise StateError('USAGE_INVALID','缓存用量不能超过输入',422)
            raw={**prior['raw_usage'],**{k:v for k,v in usage.items() if type(v) in (int,float)}}
            complete=reported['input_tokens'] is not None and (reported['output_tokens'] is not None or row['purpose'] in {'embedding','rerank'})
            now=await db_now(c)
            await c.execute(ledger.update().where(ledger.c.id==row['invocation_id']).values(
                state=outcome if outcome in {'succeeded','failed','cancelled','unknown'} else 'unknown',
                **reported,raw_usage=raw,
                usage_source='reported' if raw else prior['usage_source'],usage_completeness='complete' if complete else 'partial' if raw else 'unknown',
                known_fields={k:reported[k] is not None for k in ('input_tokens','output_tokens','cached_input_tokens')},
                cost_amount=cost,cost_currency=row['currency'] if known else None,cost_kind=cost_kind if known else 'unknown',
                finished_at=now,settlement_version=ledger.c.settlement_version+1,settlement_hash=fingerprint))
            from app.infrastructure.retrieval.observability import record_usage
            record_usage(reported,outcome=outcome,completeness='complete' if complete else 'partial' if raw else 'unknown',
                cost=cost,currency=row['currency'] if known else None,cost_kind=cost_kind if known else 'unknown')
            return await one(c,r.update().where(r.c.id==row['id']).values(state='settled' if known else 'unknown',
                settled_at=now,settlement_version=row['settlement_version']+1,outcome_evidence_ref=evidence_ref).returning(r))

    async def complete(self,context,purpose,payload,*,authorization_id,provider_profile_sha256,upper_bound,invoke):
        reservation=await self.reserve(context,purpose,payload,authorization_id=authorization_id,
            provider_profile_sha256=provider_profile_sha256,upper_bound=upper_bound)
        sent=await self.dispatch_gate(reservation['id'])
        try:
            deadline=sent.get('context_payload',{}).get('deadline_at')
            if deadline:
                remaining=(datetime.fromisoformat(deadline)-datetime.now(timezone.utc)).total_seconds()
                async with asyncio.timeout(max(0,remaining)):result=await invoke(payload)
            else:result=await invoke(payload)
        except BaseException as exc:
            await asyncio.shield(self.settle(sent['id'],outcome='cancelled' if isinstance(exc,asyncio.CancelledError) else 'failed'))
            raise
        await self.settle(sent['id'],cost_amount=result.get('_cost_amount'),usage=result.get('_usage'),
            evidence_ref=result.get('_usage_evidence_ref'))
        return {k:v for k,v in result.items() if not k.startswith('_')}

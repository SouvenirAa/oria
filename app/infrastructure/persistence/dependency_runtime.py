"""Distributed single-probe dependency breaker; PostgreSQL is authoritative."""
import asyncio
import httpx
from dataclasses import dataclass
from datetime import datetime,timedelta,timezone
from uuid import uuid4
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.persistence.run_state import db_now, one
from app.infrastructure.persistence.model_cost import CallContext, CostRuntime


def classify_outcome(*,status=None,error=None,cancelled=False,business_empty=False):
    if cancelled: return 'cancelled'
    if business_empty: return 'business'
    if status==429: return 'rate_limit'
    if status in (401,403): return 'auth'
    if status is not None and 400<=status<500: return 'local'
    if status is not None and status>=500 or isinstance(error,(TimeoutError,ConnectionError,OSError,httpx.TimeoutException,httpx.NetworkError)):
        return 'failure'
    source=getattr(error,'source',None) if error is not None else None
    if source is not None and source is not error:
        return classify_outcome(error=source)
    if error is not None: return 'local'
    return 'success'


@dataclass(frozen=True)
class DependencyScope:
    environment: str
    dependency_kind: str
    provider_profile_ref: str
    provider_profile_sha256: str
    operation_key: str
    resource_key: str
    policy_version_id: object

    @property
    def scope_key(self):
        return canonical_hash([self.environment,self.dependency_kind,self.provider_profile_sha256,
                               self.operation_key,self.resource_key])


class DependencyRuntime:
    def __init__(self,engine,metadata=None):
        if metadata is None:
            from app.infrastructure.db.schema import metadata
        self.engine,self.metadata,self.t=engine,metadata,metadata.tables

    async def _transition_on(self,c,circuit,state,epoch,now):
        # Technical notification only. No run/event-sequence or business locks
        # are acquired while the circuit is locked.
        await c.execute(self.t['outbox_events'].insert().values(id=uuid4(),topic='dependency.state_changed',
            aggregate_id=circuit['id'],payload_schema_version='oria.dependency.v1',
            payload={'scope_key':circuit['scope_key'],'state':state,'epoch':epoch},available_at=now))

    async def recover_configuration(self,scope,expected_epoch,approval_event_id,*,service_principal):
        """Apply an exact audited configuration repair; never auto-enable grants.

        This trusted maintenance port is not exposed as an Agent tool or public
        API. The next request must still acquire the single recovery probe.
        """
        payload={'scope_key':scope.scope_key,'expected_epoch':expected_epoch,
            'provider_profile_sha256':scope.provider_profile_sha256,'action':'configuration_repaired'}
        circuits=self.t['dependency_circuits']
        async with self.engine.begin() as c:
            approval=await one(c,sa.select(self.t['governance_audit_events']).where(
                self.t['governance_audit_events'].c.id==approval_event_id))
            circuit=await one(c,sa.select(circuits).where(circuits.c.scope_key==scope.scope_key).with_for_update())
            if (not service_principal or not approval or not circuit or approval['actor_kind']!='service'
                    or approval['service_principal']!=service_principal or approval['outcome']!='applied'
                    or approval['action']!='dependency.configuration_repaired'
                    or approval['subject_type']!='dependency_circuit' or approval['subject_id']!=circuit['id']
                    or approval['expected_subject_version']!=expected_epoch
                    or approval['snapshot_sha256']!=canonical_hash(payload)):
                raise StateError('DEPENDENCY_REPAIR_NOT_APPROVED','依赖配置恢复尚未获准确运维批准',403)
            if circuit['epoch']!=expected_epoch:
                raise StateError('DEPENDENCY_VERSION_CONFLICT','依赖状态已变化，请重新核对并批准')
            if circuit['config_state']!='disabled_auth':
                raise StateError('DEPENDENCY_REPAIR_NOT_APPLICABLE','当前依赖并非认证停用状态')
            now=await db_now(c);epoch=circuit['epoch']+1
            result=await one(c,circuits.update().where(circuits.c.id==circuit['id']).values(
                config_state='enabled',disabled_at=None,disabled_reason=None,state='open',epoch=epoch,
                probe_permit_id=None,rate_limited_until=None,retry_at=now,eligible_failure_streak=0,
                recovery_failure_count=0,cooldown_seconds=60,last_transition_at=now,updated_at=now,
                last_outcome_code='CONFIGURATION_REPAIR_APPROVED',row_version=circuit['row_version']+1).returning(circuits))
            await self._transition_on(c,circuit,'open',epoch,now)
            return result

    async def admit(self,scope,context,*,call_id,request_hash,logical_request_key,
                    physical_attempt_index=0,hard_timeout_seconds=15,reservation_id=None,owner_instance='local'):
        context.validate()
        await self.validate_context(context)
        if not 0<=physical_attempt_index<=2 or not 0<hard_timeout_seconds<=600:
            raise StateError('DEPENDENCY_LIMIT','依赖尝试或期限不合规',422)
        circuits,permits=self.t['dependency_circuits'],self.t['dependency_call_permits']
        async with self.engine.begin() as c:
            now=await db_now(c)
            await c.execute(insert(circuits).values(id=uuid4(),scope_key=scope.scope_key,
                environment=scope.environment,dependency_kind=scope.dependency_kind,
                provider_profile_ref=scope.provider_profile_ref,provider_profile_sha256=scope.provider_profile_sha256,
                operation_key=scope.operation_key,resource_key=scope.resource_key,policy_version_id=scope.policy_version_id)
                .on_conflict_do_nothing(index_elements=['scope_key']))
            circuit=await one(c,sa.select(circuits).where(circuits.c.scope_key==scope.scope_key).with_for_update())
            old=await one(c,sa.select(permits).where(permits.c.call_id==call_id))
            if old:
                if old['circuit_id']!=circuit['id'] or old['request_hash']!=request_hash:
                    raise StateError('IDEMPOTENCY_CONFLICT','依赖调用身份冲突')
                return old
            # Expire a probe under its circuit lock before choosing a successor.
            if circuit['probe_permit_id'] is not None:
                prior=await one(c,sa.select(permits).where(permits.c.id==circuit['probe_permit_id']).with_for_update())
                if prior and prior['state'] in {'admitted','sending'} and prior['expires_at']<=now:
                    await c.execute(permits.update().where(permits.c.id==prior['id']).values(state='expired',finished_at=now))
                    circuit.update(state='open',epoch=circuit['epoch']+1,probe_permit_id=None,retry_at=now)
                    await c.execute(circuits.update().where(circuits.c.id==circuit['id']).values(
                        state='open',epoch=circuit['epoch'],probe_permit_id=None,retry_at=now,last_transition_at=now))
                    await self._transition_on(c,circuit,'open',circuit['epoch'],now)
            if circuit['config_state']!='enabled': raise StateError('DEPENDENCY_DISABLED','当前依赖配置已停用',503)
            if circuit['rate_limited_until'] is not None and circuit['rate_limited_until']>now:
                raise StateError('DEPENDENCY_RATE_LIMITED','当前依赖处于配额冷却',503,retry_at=circuit['rate_limited_until'].isoformat())
            kind='regular'
            if circuit['state']=='half_open' or circuit['state']=='open' and circuit['retry_at']>now:
                raise StateError('DEPENDENCY_OPEN','当前依赖暂不可用',503)
            if circuit['state']=='open': kind='probe'
            count=(await c.execute(sa.select(sa.func.count()).select_from(permits).where(
                permits.c.circuit_id==circuit['id'],permits.c.logical_request_key==logical_request_key))).scalar_one()
            if count>=3: raise StateError('DEPENDENCY_RETRY_EXHAUSTED','依赖尝试已达到上限')
            if scope.dependency_kind=='model' and reservation_id is None:
                raise StateError('MODEL_GRANT_REQUIRED','模型依赖必须先有费用预留',403)
            # No run/pool/cost locks while holding this circuit. Recheck live
            # execution and cost separately in the final dispatch gate.
            deadline=context.deadline_at
            expires=min(now+timedelta(seconds=hard_timeout_seconds+1),deadline) if deadline else now+timedelta(seconds=hard_timeout_seconds+1)
            if expires<=now+timedelta(seconds=1): raise StateError('RUN_DEADLINE_EXCEEDED','无剩余依赖调用时间')
            permit_id=uuid4()
            permit=await one(c,permits.insert().values(id=permit_id,circuit_id=circuit['id'],call_id=call_id,
                circuit_epoch=circuit['epoch'],permit_kind=kind,context_kind=context.kind,
                run_id=context.run_id,attempt_id=context.attempt_id,online_operation_id=context.operation_id,
                routing_decision_id=context.routing_decision_id,parent_turn_id=context.parent_turn_id,
                offline_batch_ref=context.offline_batch_ref,offline_batch_sha=context.offline_batch_sha,
                reservation_id=reservation_id,logical_request_key=logical_request_key,
                physical_attempt_index=physical_attempt_index,request_hash=request_hash,
                accepted_run_fence=context.fence,accepted_slot_epoch=context.slot_epoch,
                owner_instance=owner_instance,admitted_at=now,expires_at=expires).returning(permits))
            if kind=='probe':
                await c.execute(circuits.update().where(circuits.c.id==circuit['id']).values(
                    state='half_open',probe_permit_id=permit_id,last_transition_at=now,row_version=circuits.c.row_version+1))
                await self._transition_on(c,circuit,'half_open',circuit['epoch'],now)
            return permit

    async def validate_context(self,context):
        # Validate run/owner in its own short transaction before touching the
        # dependency lock; never circuit→run, and never invent an offline batch.
        async with self.engine.begin() as c:
            await CostRuntime(self.engine,metadata=self.metadata)._context_on(c,context,await db_now(c))

    async def mark_sending(self,permit_id):
        circuits,permits=self.t['dependency_circuits'],self.t['dependency_call_permits']
        async with self.engine.begin() as c:
            before=await one(c,sa.select(permits).where(permits.c.id==permit_id))
            if not before: raise StateError('NOT_FOUND','依赖许可不存在',404)
            circuit=await one(c,sa.select(circuits).where(circuits.c.id==before['circuit_id']).with_for_update())
            permit=await one(c,sa.select(permits).where(permits.c.id==permit_id).with_for_update())
            now=await db_now(c)
            if permit['state']!='admitted' or permit['expires_at']<=now or circuit['config_state']!='enabled' or permit['circuit_epoch']!=circuit['epoch']:
                raise StateError('DEPENDENCY_PERMIT_EXPIRED','依赖发送许可失效')
            changes={'state':'sending','sending_at':now}
            if permit['reservation_id']:
                reservation=await one(c,sa.select(self.t['model_call_reservations']).where(self.t['model_call_reservations'].c.id==permit['reservation_id']))
                if not reservation or reservation['state']!='dispatched' or reservation['call_id']!=permit['call_id']:
                    raise StateError('MODEL_NOT_DISPATCHED','本依赖调用尚未通过费用发送门')
                changes['model_invocation_id']=reservation['invocation_id']
            return await one(c,permits.update().where(permits.c.id==permit_id).values(**changes).returning(permits))

    async def finish(self,permit_id,outcome,*,code=None,retry_after_seconds=None,provider_request_id=None):
        if outcome not in {'success','failure','rate_limit','auth','local','business','cancelled','not_sent'}:
            raise StateError('DEPENDENCY_OUTCOME_INVALID','依赖结果分类无效',422)
        circuits,permits=self.t['dependency_circuits'],self.t['dependency_call_permits']
        async with self.engine.begin() as c:
            before=await one(c,sa.select(permits).where(permits.c.id==permit_id))
            if not before: raise StateError('NOT_FOUND','依赖许可不存在',404)
            circuit=await one(c,sa.select(circuits).where(circuits.c.id==before['circuit_id']).with_for_update())
            permit=await one(c,sa.select(permits).where(permits.c.id==permit_id).with_for_update())
            if permit['state'] not in {'admitted','sending'}: return permit
            now=await db_now(c);completion=canonical_hash([outcome,code,provider_request_id])
            eligible=permit['circuit_epoch']==circuit['epoch'] and permit['expires_at']>now
            changes={}
            expired=permit['expires_at']<=now
            if expired and permit['permit_kind']=='probe' and circuit['probe_permit_id']==permit_id and permit['circuit_epoch']==circuit['epoch']:
                # A late reply is audit-only, but its expired probe must not
                # leave the whole dependency permanently stuck in HalfOpen.
                changes.update(state='open',probe_permit_id=None,epoch=circuit['epoch']+1,retry_at=now,
                    last_transition_at=now,updated_at=now,row_version=circuit['row_version']+1)
                await c.execute(circuits.update().where(circuits.c.id==circuit['id']).values(**changes))
                await self._transition_on(c,circuit,'open',changes['epoch'],now)
                changes={}
            if eligible:
                probe=permit['permit_kind']=='probe' and circuit['probe_permit_id']==permit_id
                if outcome=='auth': changes.update(config_state='disabled_auth',disabled_at=now,disabled_reason=code or 'AUTH_DENIED')
                elif outcome=='rate_limit':
                    seconds=max(1,min(float(retry_after_seconds or 60),3600))
                    changes['rate_limited_until']=now+timedelta(seconds=seconds)
                if probe:
                    changes.update(probe_permit_id=None,epoch=circuit['epoch']+1,last_transition_at=now)
                    if outcome=='success': changes.update(state='closed',eligible_failure_streak=0,recovery_failure_count=0,cooldown_seconds=60,retry_at=None)
                    else:
                        cooldown=min(300,circuit['cooldown_seconds']*2) if outcome=='failure' else circuit['cooldown_seconds']
                        changes.update(state='open',retry_at=now+timedelta(seconds=cooldown),cooldown_seconds=cooldown,
                            recovery_failure_count=circuit['recovery_failure_count']+(outcome=='failure'))
                elif circuit['state']=='closed' and outcome in {'success','failure'}:
                    streak=0 if outcome=='success' else circuit['eligible_failure_streak']+1
                    changes['eligible_failure_streak']=streak
                    if streak>=3: changes.update(state='open',epoch=circuit['epoch']+1,opened_at=now,
                        retry_at=now+timedelta(seconds=60),last_transition_at=now,cooldown_seconds=60)
                if changes:
                    changes.update(updated_at=now,last_outcome_code=code,row_version=circuit['row_version']+1)
                    await c.execute(circuits.update().where(circuits.c.id==circuit['id']).values(**changes))
                    if any(k in changes for k in ('state','config_state','rate_limited_until')):
                        await self._transition_on(c,circuit,changes.get('state',circuit['state']),changes.get('epoch',circuit['epoch']),now)
            return await one(c,permits.update().where(permits.c.id==permit_id).values(
                state='expired' if expired else 'cancelled' if outcome=='cancelled' else 'not_sent' if outcome=='not_sent' else 'completed',
                outcome_class=outcome,outcome_code=code,provider_request_id=provider_request_id,
                completion_hash=completion,applied_to_circuit=eligible,finished_at=now,row_version=permit['row_version']+1).returning(permits))

    async def invoke(self,scope,context,*,invoke,logical_request_key,request_hash,
                     hard_timeout_seconds=15,reservation_id=None,dispatch_gate=None,call_id=None):
        permit=await self.admit(scope,context,call_id=call_id or uuid4(),request_hash=request_hash,
            logical_request_key=logical_request_key,hard_timeout_seconds=hard_timeout_seconds,reservation_id=reservation_id)
        try:
            # Gate and circuit are independent short transactions; neither holds
            # a database connection while the physical dependency is executing.
            if dispatch_gate is not None: await dispatch_gate()
            await self.validate_context(context)
            permit=await self.mark_sending(permit['id'])
            timeout=min(hard_timeout_seconds,(permit['expires_at']-datetime.now(timezone.utc)).total_seconds()-1)
            if timeout<=0: raise StateError('DEPENDENCY_PERMIT_EXPIRED','调用期限已过')
            async with asyncio.timeout(timeout): result=await invoke()
        except BaseException as exc:
            status=getattr(exc,'status_code',None) or getattr(getattr(exc,'response',None),'status_code',None)
            outcome=classify_outcome(status=status,error=exc,cancelled=isinstance(exc,asyncio.CancelledError))
            retry_after=getattr(exc,'retry_after_seconds',None)
            header=getattr(getattr(exc,'response',None),'headers',{}).get('Retry-After')
            if retry_after is None and header:
                try:retry_after=float(header)
                except (TypeError,ValueError):pass
            await asyncio.shield(self.finish(permit['id'],outcome,code=type(exc).__name__,
                retry_after_seconds=retry_after))
            raise
        await self.finish(permit['id'],'success')
        return result


DependencyGuard = DependencyRuntime

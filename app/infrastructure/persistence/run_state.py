"""PG authority for operations, fenced execution, durable events and invocation usage."""
from datetime import timedelta
from decimal import Decimal
import json
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app.domain.state_contracts import StateError, canonical_hash
from app.domain.agent_contracts import safe_agent_failure_code
from app.infrastructure.db import schema
from app.infrastructure.trace_context import new_run_checkpoint, preserve_trace, public_checkpoint

TERMINAL = {"succeeded", "failed", "cancelled"}
PURPOSES = {"main", "summarize", "judge", "expert", "translation", "embedding", "rerank", "ocr",
            "routing", "preference_extract", "preference_conflict", "conversation_title", "skill_extract", "automation"}


def tables():
    return schema.state_tables


def source_message_id_column(run_table,user_id):
    """Exact, owner-checked binding, including older validated agent requests."""
    operations,messages=tables()['operations'],tables()['messages']
    source=sa.func.coalesce(sa.cast(operations.c.source_message_id,sa.Text),
        operations.c.input_payload['agent_request']['source_message_id'].astext)
    return sa.select(messages.c.id).select_from(operations.join(messages,
        sa.cast(messages.c.id,sa.Text)==source)).where(operations.c.id==run_table.c.operation_id,
            operations.c.user_id==user_id,messages.c.user_id==user_id,
            messages.c.conversation_id==run_table.c.conversation_id).correlate(run_table).scalar_subquery().label('source_message_id')


def safe_payload(value):
    if not isinstance(value, dict):
        raise StateError("INVALID_ARGUMENT", "载荷必须为对象", http_status=422)
    def check(item):
        if isinstance(item, dict):
            for k, v in item.items():
                if not isinstance(k,str) or k.casefold() in {"authorization", "api_key", "access_token", "refresh_token", "cookie", "chain_of_thought", "hidden_reasoning", "user_id"}:
                    raise StateError("INVALID_ARGUMENT", "载荷包含禁止字段", http_status=422)
                check(v)
        elif isinstance(item, list):
            for v in item: check(v)
    check(value)
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise StateError("INVALID_ARGUMENT", "载荷必须为有限JSON", http_status=422) from error
    if len(encoded.encode()) > 65536:
        raise StateError("INVALID_ARGUMENT", "载荷超出持久合同大小", http_status=422)
    return value


async def one(c, statement):
    row = (await c.execute(statement)).mappings().first()
    return dict(row) if row else None


async def owned(c, table, object_id, user_id, *, lock=False):
    statement = sa.select(table).where(table.c.id == object_id, table.c.user_id == user_id)
    if lock: statement = statement.with_for_update()
    row = await one(c, statement)
    if row is None:
        raise StateError("NOT_FOUND", "资源不存在", http_status=404)
    from app.infrastructure.persistence.user_state import ensure_not_deleted
    await ensure_not_deleted(c,table.name,row)
    return row


async def db_now(c):
    return (await c.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()


async def append_event(c, run, kind, payload, *, version_id=None):
    t = tables()
    sequence = (await c.execute(t["runs"].update().where(t["runs"].c.id == run["id"])
        .values(next_sequence=t["runs"].c.next_sequence + 1).returning(t["runs"].c.next_sequence))).scalar_one() - 1
    await c.execute(t["run_events"].insert().values(id=uuid4(), run_id=run["id"], sequence=sequence, kind=kind,
        payload_schema_version="oria.event.v1", requirement_revision_id=run["requirement_revision_id"],
        build_version_id=version_id, payload=safe_payload(payload)))
    return sequence


async def outbox(c, topic, aggregate_id, payload):
    await c.execute(tables()["outbox_events"].insert().values(id=uuid4(), topic=topic, aggregate_id=aggregate_id,
        payload_schema_version="oria.wakeup.v1", payload=safe_payload(payload)))


async def project_expert_activity(c, run):
    """Materialize committed child observations under the parent lock.

    Readers never lock a child after a parent or change execution. The existing
    parent lock serializes deduplication, including concurrent SSE/HTTP readers.
    """
    from app.infrastructure.persistence.run_progress import TOOL_LABELS
    # Terminal rows and their event high-water marks are immutable. Their final
    # child observations are captured inside _finish before closing the parent.
    if run['state'] in TERMINAL:return run
    t=schema.metadata.tables;d,s,r,e=t['expert_dispatches'],t['plan_step_executions'],t['runs'],t['run_events']
    dispatches=(await c.execute(sa.select(d).where(d.c.coordinator_run_id==run['id'],d.c.user_id==run['user_id'])
        .order_by(d.c.accepted_at,d.c.id))).mappings().all()
    if not dispatches:return run
    existing=(await c.execute(sa.select(e.c.payload).where(e.c.run_id==run['id'],e.c.kind=='expert.activity'))).scalars()
    seen={x.get('source_key') for x in existing}
    for dispatch in dispatches:
        step=await owned(c,s,dispatch['plan_step_execution_id'],run['user_id'])
        child=await owned(c,r,dispatch['child_run_id'],run['user_id'])
        base={'dispatch_id':str(dispatch['id']),'child_run_id':str(child['id']),
            'source_run_id':str(child['id']),'plan_id':str(step['plan_id']),
            'plan_revision_id':str(step['plan_revision_id']),'step_key':step['step_key'],
            'step_execution_id':str(step['id'])}
        observations=[]
        events=(await c.execute(sa.select(e).where(e.c.run_id==child['id'],e.c.kind.in_(
            ['run.checkpoint','expert.result_ready','run.finished','run.failed','run.attempt_started']))
            .order_by(e.c.sequence))).mappings()
        for event in events:
            observations.append((['event',str(child['id']),event['sequence']],
                {'source_sequence':event['sequence'],'source_kind':event['kind'],
                 **{k:event['payload'][k] for k in ('phase','state') if k in event['payload']}}))
        tool=t['tool_executions']
        tools=(await c.execute(sa.select(tool).where(tool.c.run_id==child['id'],
            tool.c.tool_name.in_(TOOL_LABELS)).order_by(tool.c.started_at,tool.c.id))).mappings()
        for row in tools:
            for state in ['started']+([row['state']] if row['state']!='started' else []):
                observations.append((['tool',str(row['id']),state],
                    {'source_kind':'tool.'+state,'source_tool_execution_id':str(row['id']),
                     'tool_name':row['tool_name'],'label':TOOL_LABELS[row['tool_name']],'state':state}))
        observations.append((['status',str(child['id']),child['state'],child['scheduler_state'],child['phase'],child['attempt']],
            {'source_kind':'run.status','state':child['state'],'phase':child['phase'],
             'scheduler_status':child['scheduler_state']}))
        for identity,payload in observations:
            key=canonical_hash(identity)
            if key in seen:continue
            await append_event(c,run,'expert.activity',{**base,**payload,'source_key':key})
            seen.add(key)
    return await owned(c,r,run['id'],run['user_id'])


async def fenced(c, run_id, worker_id, fence, user_id=None):
    t = tables()["runs"]
    statement = sa.select(t).where(t.c.id == run_id)
    if user_id is not None: statement = statement.where(t.c.user_id == user_id)
    run = await one(c, statement.with_for_update())
    now = await db_now(c)
    if run is None:
        raise StateError("NOT_FOUND", "运行不存在", http_status=404)
    if (run["state"] != "running" or run["lease_owner"] != worker_id or run["fencing_token"] != fence
            or run["lease_expires_at"] <= now or run["deadline_at"] <= now or run["cancel_requested_at"] is not None):
        raise StateError("LEASE_LOST", "运行已失去写入资格")
    return run, now


class RunStateStore:
    def __init__(self, engine, scheduler=None):
        self.engine = engine
        self.scheduler = scheduler

    async def accept(self, user_id, conversation_id, revision_id, operation_type, idempotency_key, payload, base_build_version_id=None, parent_run_id=None):
        if parent_run_id is not None:
            raise StateError("INVALID_ARGUMENT", "接续必须消费有效澄清", http_status=422)
        if operation_type not in {"generate", "replace", "revise", "knowledge_question", "continue"}:
            raise StateError("INVALID_ARGUMENT", "操作类型无效", http_status=422)
        if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 128:
            raise StateError("INVALID_ARGUMENT", "幂等键长度无效", http_status=422)
        payload = safe_payload(payload)
        fingerprint = canonical_hash({"conversation_id": str(conversation_id), "revision_id": str(revision_id),
            "operation_type": operation_type, "payload": payload, "base_build_version_id": str(base_build_version_id) if base_build_version_id else None,
            "parent_run_id": str(parent_run_id) if parent_run_id else None})
        async with self.engine.begin() as c:
            return await self.accept_locked(c, user_id, conversation_id, revision_id, operation_type, idempotency_key, fingerprint, payload, base_build_version_id, parent_run_id)

    async def accept_locked(self, c, user_id, conversation_id, revision_id, operation_type, key, fingerprint, payload, base_version=None, parent_run=None, *, deadline_at=None, admission_pool=None):
        t = tables()
        payload = safe_payload(payload)
        if self.scheduler is not None and admission_pool is None:
            # Replay does not consume capacity, including when the queue is full.
            old=await one(c,sa.select(t['idempotency_records']).where(
                t['idempotency_records'].c.user_id==user_id,t['idempotency_records'].c.operation_type==operation_type,
                t['idempotency_records'].c.idempotency_key==key))
            if old is not None:
                if old['input_hash']!=fingerprint:raise StateError('IDEMPOTENCY_CONFLICT','同一幂等键对应不同输入')
                return old['response_body']
            try:
                admission_pool=await self.scheduler.check_capacity_on(c,user_id)
            except StateError as error:
                if error.code not in {'QUEUE_FULL','POOL_DRAINING'}:raise
                # The pool lock may have waited for an identical request to
                # commit. A completed replay never consumes queue capacity.
                replay=await one(c,sa.select(t['idempotency_records']).where(
                    t['idempotency_records'].c.user_id==user_id,t['idempotency_records'].c.operation_type==operation_type,
                    t['idempotency_records'].c.idempotency_key==key))
                if replay is not None and replay['response_body'] is not None:
                    if replay['input_hash']!=fingerprint:raise StateError('IDEMPOTENCY_CONFLICT','同一幂等键对应不同输入')
                    return replay['response_body']
                raise
        conversation = await owned(c, t["conversations"], conversation_id, user_id, lock=True)
        source_id=(payload.get('agent_request') or {}).get('source_message_id')
        if source_id:
            from app.infrastructure.persistence.turn_cancellation import cancelled_on
            source=await owned(c,t['messages'],UUID(str(source_id)),user_id)
            if source['conversation_id']!=conversation_id:raise StateError('NOT_FOUND','来源消息不存在',404)
            if await cancelled_on(c,user_id,conversation_id,source['client_message_id']):
                raise StateError('TURN_CANCELLED','本次回复已停止')
        revision = await owned(c, t["requirement_revisions"], revision_id, user_id)
        if base_version is not None:
            base = await owned(c, t["build_versions"], base_version, user_id)
            base_revision = await owned(c, t["requirement_revisions"], base["requirement_revision_id"], user_id)
            if base_revision["requirement_id"] != revision["requirement_id"]:
                raise StateError("VERSION_CONFLICT", "换件基线不属于本需求")
        if parent_run is not None:
            await owned(c, t["runs"], parent_run, user_id)
        savepoint = await c.begin_nested()
        op_id, record_id = uuid4(), uuid4()
        now = await db_now(c)
        await c.execute(t["operations"].insert().values(id=op_id, user_id=user_id, operation_type=operation_type,
            input_hash=fingerprint, input_payload=payload, input_schema_version="operation-input-v1",
            requirement_revision_id=revision_id, base_build_version_id=base_version, state="accepted"))
        claimed = (await c.execute(insert(t["idempotency_records"]).values(id=record_id, user_id=user_id, operation_type=operation_type,
            idempotency_key=key, input_hash=fingerprint, operation_id=op_id, expires_at=now + timedelta(days=7))
            .on_conflict_do_nothing(index_elements=["user_id", "operation_type", "idempotency_key"]).returning(t["idempotency_records"].c.id))).scalar_one_or_none()
        if claimed is None:
            await savepoint.rollback()
            record = await one(c, sa.select(t["idempotency_records"]).where(t["idempotency_records"].c.user_id == user_id,
                t["idempotency_records"].c.operation_type == operation_type, t["idempotency_records"].c.idempotency_key == key).with_for_update())
            if record["input_hash"] != fingerprint:
                raise StateError("IDEMPOTENCY_CONFLICT", "同一幂等键对应不同输入")
            if record["response_body"] is None:
                raise StateError("DATA_INCONSISTENCY", "幂等记录缺少已接受响应")
            return record["response_body"]
        await savepoint.commit()
        if revision.get('task_id') is not None:
            from app.infrastructure.persistence.multitask import validate_task_budget_on
            await validate_task_budget_on(c,user_id,revision['id'])
        requirement = await owned(c, t["requirements"], revision["requirement_id"], user_id, lock=True)
        if (requirement["conversation_id"] != conversation_id or requirement["current_revision_id"] != revision_id
                or requirement["state"] != "active" or conversation["state"] != "active"):
            raise StateError("VERSION_CONFLICT", "需求修订已变化")
        run = await one(c, t["runs"].insert().values(id=uuid4(), user_id=user_id, conversation_id=conversation_id,
            requirement_revision_id=revision_id, operation_id=op_id, parent_run_id=parent_run, state="queued", phase="understanding",
            parent_turn_id=UUID(payload['parent_turn_id']) if payload.get('parent_turn_id') else None,
            checkpoint=new_run_checkpoint(), checkpoint_schema_version="oria.checkpoint.v1", deadline_at=deadline_at or now + timedelta(seconds=90)).returning(t["runs"]))
        if self.scheduler is not None:
            await self.scheduler.admit_on(c,run['id'],pool=admission_pool,
                workload_class='heavy' if operation_type in {'generate','replace','agent'} else 'standard')
        response = {"operation_id": str(op_id), "run_id": str(run["id"]), "state": "queued"}
        await append_event(c, run, "run.accepted", response)
        await outbox(c, "run.ready", run["id"], {"run_id": str(run["id"])})
        await c.execute(t["idempotency_records"].update().where(t["idempotency_records"].c.id == record_id)
            .values(response_status=202, response_body=response))
        return response

    async def get_run(self, user_id, run_id):
        async with self.engine.connect() as c:
            run=await owned(c,tables()['runs'],run_id,user_id)
            source=await c.scalar(sa.select(source_message_id_column(tables()['runs'],user_id))
                .where(tables()['runs'].c.id==run_id))
            return {**run,'source_message_id':source}

    async def events(self, user_id, run_id, after=0, limit=200):
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise StateError("INVALID_ARGUMENT", "事件游标或数量无效", http_status=422)
        async with self.engine.begin() as c:
            run = await owned(c, tables()["runs"], run_id, user_id, lock=True)
            run = await project_expert_activity(c,run)
            if after >= run["next_sequence"]:
                raise StateError("INVALID_ARGUMENT", "事件游标超出高水位", http_status=422)
            t = tables()["run_events"]
            return [dict(r) for r in (await c.execute(sa.select(t).where(t.c.run_id == run_id,t.c.sequence > after).order_by(t.c.sequence).limit(limit))).mappings()]

    async def progress(self,user_id,run_id):
        from app.infrastructure.persistence.run_progress import progress_on
        async with self.engine.begin() as c:
            run=await owned(c,tables()['runs'],run_id,user_id,lock=True)
            run=await project_expert_activity(c,run)
            return await progress_on(c,schema.metadata.tables,run)

    async def snapshot(self,user_id,run_id):
        async with self.engine.begin() as c:
            t=tables();run=await owned(c,t["runs"],run_id,user_id,lock=True)
            run=await project_expert_activity(c,run)
            from app.infrastructure.persistence.run_progress import progress_on
            progress=await progress_on(c,schema.metadata.tables,run)
            sequence=run["next_sequence"]-1
            old=await one(c,sa.select(t["run_snapshots"]).where(t["run_snapshots"].c.run_id==run_id,t["run_snapshots"].c.sequence==sequence))
            if old:
                # Reauthorize copied prose on every read, even at the same
                # cursor: source/profile withdrawal need not append run events.
                payload={**old['snapshot'],'progress':json.loads(json.dumps(progress,default=str))}
                return {**old,'snapshot':payload,'content_hash':canonical_hash(payload)}
            messages=(await c.execute(sa.select(t["messages"]).where(t["messages"].c.conversation_id==run["conversation_id"],t["messages"].c.user_id==user_id).order_by(t["messages"].c.sequence))).mappings()
            questions=(await c.execute(sa.select(t["clarifications"]).where(t["clarifications"].c.run_id==run_id,t["clarifications"].c.user_id==user_id,t["clarifications"].c.state=="open"))).mappings()
            payload={"run_id":str(run_id),"state":run["state"],"phase":run["phase"],"requirement_revision_id":str(run["requirement_revision_id"]),
                "result_ref":str(run["result_ref"]) if run["result_ref"] else None,"result_payload":run["result_payload"],
                "messages":[{"id":str(m["id"]),"sequence":m["sequence"],"role":m["role"],"body":m["body"]} for m in messages],
                "clarifications":[{"id":str(q["id"]),"question_key":q["question_key"],"question_schema":q["question_schema"]} for q in questions]}
            # Store the original snapshot without a copied artifact body. The
            # response adds a freshly authorized public progress projection.
            row=await one(c,t["run_snapshots"].insert().values(id=uuid4(),run_id=run_id,sequence=sequence,schema_version="oria.snapshot.v1",snapshot=payload,content_hash=canonical_hash(payload)).returning(t["run_snapshots"]))
            payload={**payload,'progress':json.loads(json.dumps(progress,default=str))}
            return {**row,'snapshot':payload,'content_hash':canonical_hash(payload)}

    async def claim(self, run_id, worker_id, lease_seconds=60):
        if not isinstance(worker_id, str) or not 1 <= len(worker_id) <= 128 or type(lease_seconds) is not int or not 1 <= lease_seconds <= 60:
            raise StateError("INVALID_ARGUMENT", "worker或租约无效", http_status=422)
        if self.scheduler is not None:
            async with self.engine.connect() as c:
                row=await one(c,sa.select(tables()['runs']).where(tables()['runs'].c.id==run_id))
            if row and row.get('pool_id') is not None:
                pools=self.scheduler.t['scheduler_pools']
                async with self.engine.connect() as c:
                    pool_key=(await c.execute(sa.select(pools.c.pool_key).where(pools.c.id==row['pool_id'],
                        pools.c.environment_key==self.scheduler.environment))).scalar_one_or_none()
                if pool_key is None:raise StateError('POOL_UNCONFIGURED','执行池不可用',503)
                return await self.scheduler.atomic_claim_next(pool_key,worker_id,target_run_id=run_id)
        async with self.engine.begin() as c:
            t = tables();run = await one(c,sa.select(t["runs"]).where(t["runs"].c.id==run_id).with_for_update());now=await db_now(c)
            if run is None: raise StateError("NOT_FOUND","运行不存在",http_status=404)
            if run["state"] in TERMINAL or run["state"]=="waiting_user": return None
            if run["state"]=="running" and run["lease_expires_at"]>now:return None
            if run["deadline_at"]<=now or run["attempt"]>=3:
                await self._finish(c,run,"failed",now,error={"code":"DEADLINE_OR_ATTEMPTS_EXHAUSTED"});return None
            if run["state"]=="running":
                await c.execute(t["run_attempts"].update().where(t["run_attempts"].c.run_id==run_id,t["run_attempts"].c.attempt==run["attempt"])
                    .values(finished_at=now,outcome="lost_lease"))
            values={"state":"running","attempt":run["attempt"]+1,"fencing_token":run["fencing_token"]+1,"lease_owner":worker_id,
                "lease_expires_at":min(run["deadline_at"],now+timedelta(seconds=lease_seconds)),"started_at":run["started_at"] or now,"updated_at":now}
            run=await one(c,t["runs"].update().where(t["runs"].c.id==run_id).values(**values).returning(t["runs"]))
            attempt=await one(c,t["run_attempts"].insert().values(id=uuid4(),run_id=run_id,attempt=run["attempt"],fencing_token=run["fencing_token"],worker_id=worker_id,started_at=now).returning(t["run_attempts"]))
            await append_event(c,run,"run.attempt_started",{"attempt":run["attempt"],"fencing_token":run["fencing_token"]})
            operation=await owned(c,t["operations"],run["operation_id"],run["user_id"])
            return run|{"attempt_id":attempt["id"],"operation_type":operation["operation_type"],"base_build_version_id":operation["base_build_version_id"],
                "input_payload":operation["input_payload"],"input_schema_version":operation["input_schema_version"]}

    async def renew(self, run_id, worker_id, fence):
        async with self.engine.connect() as c:
            initial=await one(c,sa.select(tables()['runs']).where(tables()['runs'].c.id==run_id))
        if initial and initial.get('pool_id') is not None:
            from types import SimpleNamespace
            from app.infrastructure.persistence.fair_scheduler import SchedulerRuntime
            scheduler=self.scheduler or SchedulerRuntime(self.engine)
            renewed=await scheduler.renew(SimpleNamespace(user_id=initial['user_id'],run_id=run_id,
                worker_id=worker_id,fencing_token=fence,slot_epoch=initial['slot_epoch']))
            return {'lease_expires_at':renewed['lease_expires_at'],'fencing_token':fence}
        async with self.engine.begin() as c:
            run,now=await fenced(c,run_id,worker_id,fence)
            expiry=min(run["deadline_at"],now+timedelta(seconds=60))
            await c.execute(tables()["runs"].update().where(tables()["runs"].c.id==run_id).values(lease_expires_at=expiry,updated_at=now))
            return {"lease_expires_at":expiry,"fencing_token":fence}

    async def checkpoint(self, run_id, worker_id, fence, phase, payload):
        if phase not in {"understanding","retrieval","solving","checking","committing"}:raise StateError("INVALID_ARGUMENT","阶段无效",http_status=422)
        payload=safe_payload(payload)
        async with self.engine.begin() as c:
            run,now=await fenced(c,run_id,worker_id,fence)
            payload=preserve_trace(run.get('checkpoint'),payload)
            await c.execute(tables()["runs"].update().where(tables()["runs"].c.id==run_id).values(phase=phase,checkpoint=payload,updated_at=now))
            await append_event(c,run,"run.checkpoint",{"phase":phase})
            return {"phase":phase,"checkpoint":public_checkpoint(payload)}

    async def _finish(self,c,run,state,now,*,payload=None,error=None,result_ref=None):
        t=tables()
        await project_expert_activity(c,run)
        event={"state":state,"result_ref":str(result_ref) if result_ref else None}
        if error and isinstance(error.get('code'),str) and safe_agent_failure_code(error['code'])==error['code']:
            event['error_code']=error['code']
        await append_event(c,run,"run.finished",event,version_id=result_ref)
        statement=t["runs"].update().where(t["runs"].c.id==run["id"])
        if state=="succeeded" and run["state"]=="running":
            statement=statement.where(t["runs"].c.lease_expires_at>sa.func.clock_timestamp(),t["runs"].c.deadline_at>sa.func.clock_timestamp(),
                t["runs"].c.fencing_token==run["fencing_token"],t["runs"].c.cancel_requested_at.is_(None))
        changed=await c.execute(statement.values(state=state,result_payload=payload,error=error,result_ref=result_ref,
            lease_owner=None,lease_expires_at=None,finished_at=now,updated_at=now,
            scheduler_state='none',slot_expires_at=None,queue_entered_at=None,queue_deadline_at=None))
        if changed.rowcount!=1:raise StateError("LEASE_LOST","提交期限或租约已失效")
        if run["attempt"]:
            await c.execute(t["run_attempts"].update().where(t["run_attempts"].c.run_id==run["id"],t["run_attempts"].c.attempt==run["attempt"],t["run_attempts"].c.finished_at.is_(None))
                .values(finished_at=now,outcome=state if state!="waiting_user" else "waiting_user",error=error))
        await c.execute(t["operations"].update().where(t["operations"].c.id==run["operation_id"]).values(state="failed" if state=="failed" else "completed",result_ref=result_ref,updated_at=now))
        await outbox(c,"run.result_available",run["id"],{"run_id":str(run["id"]),"state":state})

    async def cancel(self,user_id,run_id):
        async with self.engine.begin() as c:
            t=tables();run=await owned(c,t['runs'],run_id,user_id,lock=True)
            operation=await owned(c,t['operations'],run['operation_id'],user_id)
            descendants=[]
            if operation['operation_type']=='agent' or 'agent_request' in operation.get('input_payload',{}):
                pending=[run_id];seen={run_id}
                while pending:
                    parent=pending.pop()
                    children=(await c.execute(sa.select(t['runs']).where(t['runs'].c.user_id==user_id,
                        t['runs'].c.parent_run_id==parent).order_by(t['runs'].c.id).with_for_update())).mappings().all()
                    for child in children:
                        if child['id'] in seen:raise StateError('DATA_INCONSISTENCY','运行接续链存在循环')
                        seen.add(child['id']);pending.append(child['id']);descendants.append(dict(child))
            active=[r for r in [run]+descendants if r['state'] not in TERMINAL]
            if not active:return run|{'cancellation_applied':False,'cancelled_run_ids':[]}
            now=await db_now(c)
            # Close descendants first, so the parent records their actual final
            # activities before its immutable terminal high-water mark.
            for current in list(reversed(active)):
                await c.execute(t['runs'].update().where(t['runs'].c.id==current['id'])
                    .values(cancel_requested_at=now,fencing_token=current['fencing_token']+1))
                await self._finish(c,current,'cancelled',now)
            return (await owned(c,t['runs'],run_id,user_id))|{
                'cancellation_applied':True,'cancelled_run_ids':[str(r['id']) for r in active]}

    async def finish(self,user_id,run_id,worker_id,fence,payload):
        payload=safe_payload(payload)
        if payload.get("kind") not in {"knowledge_answer","capability_unavailable"}:raise StateError("INVALID_ARGUMENT","业务配置必须经版本提交",http_status=422)
        async with self.engine.begin() as c:
            run,now=await fenced(c,run_id,worker_id,fence,user_id)
            await self._finish(c,run,"succeeded",now,payload=payload)
            return await owned(c,tables()["runs"],run_id,user_id)

    async def fail(self,user_id,run_id,worker_id,fence,error_code):
        error_code=safe_agent_failure_code(error_code)
        async with self.engine.begin() as c:
            run,now=await fenced(c,run_id,worker_id,fence,user_id)
            await self._finish(c,run,"failed",now,error={"code":error_code})
            return await owned(c,tables()["runs"],run_id,user_id)

    async def expire(self,user_id,run_id):
        """Close an expired owned run without restoring any worker write lease."""
        async with self.engine.begin() as c:
            run=await owned(c,tables()['runs'],run_id,user_id,lock=True)
            now=await db_now(c)
            if run['state'] in TERMINAL or now<run['deadline_at']:
                return run|{'expiration_applied':False}
            await self._finish(c,run,'failed',now,error={'code':'DEADLINE_EXCEEDED'})
            return (await owned(c,tables()['runs'],run_id,user_id))|{'expiration_applied':True}

    async def commit_version(self,user_id,run_id,worker_id,fence,build_id,expected_version_id,draft):
        from app.infrastructure.persistence.user_state import save_build_version
        async with self.engine.begin() as c:
            run,now=await fenced(c,run_id,worker_id,fence,user_id)
            version=await save_build_version(c,user_id,build_id,run["requirement_revision_id"],run["operation_id"],run_id,expected_version_id,draft)
            await append_event(c,run,"build.version_committed",{"build_version_id":str(version["id"])},version_id=version["id"])
            await self._finish(c,run,"succeeded",now,result_ref=version["id"])
            return version

    async def wait_for_user(self,user_id,run_id,worker_id,fence,question_key,reason,question_schema,expires_seconds=86400):
        from jsonschema import Draft202012Validator
        from app.domain.state_contracts import RequirementDraft
        safe_payload(question_schema)
        if (question_schema.get("control") not in {"text","single_select","multi_select","number","product_picker"}
                or question_schema.get("field") not in RequirementDraft.model_fields or question_schema.get("field")=="field_provenance"
                or not isinstance(question_schema.get("answer_schema"),dict)
                or any(key in json.dumps(question_schema) for key in ('"$ref"','"$dynamicRef"','"$recursiveRef"'))
                or type(expires_seconds) is not int or not 1<=expires_seconds<=604800
                or not isinstance(question_key,str) or not 1<=len(question_key)<=128 or not isinstance(reason,str) or not 1<=len(reason)<=2000):
            raise StateError("INVALID_ARGUMENT","澄清合同无效",http_status=422)
        Draft202012Validator.check_schema(question_schema["answer_schema"])
        async with self.engine.begin() as c:
            t=tables();run,now=await fenced(c,run_id,worker_id,fence,user_id)
            revision=await owned(c,t["requirement_revisions"],run["requirement_revision_id"],user_id)
            if revision.get('task_id') is not None:
                from app.infrastructure.persistence.multitask import validate_task_budget_on
                await validate_task_budget_on(c,user_id,revision['id'])
            requirement=await owned(c,t["requirements"],revision["requirement_id"],user_id,lock=True)
            if (requirement['current_revision_id']!=run['requirement_revision_id']
                    or requirement['state']!='active' or requirement['conversation_id']!=run['conversation_id']):
                raise StateError('VERSION_CONFLICT','需求已变化，不能提交旧澄清')
            question=await one(c,t["clarifications"].insert().values(id=uuid4(),user_id=user_id,run_id=run_id,
                requirement_revision_id=run["requirement_revision_id"],question_key=question_key,reason=reason,question_schema=question_schema,
                state="open",expires_at=now+timedelta(seconds=expires_seconds)).returning(t["clarifications"]))
            await c.execute(t["runs"].update().where(t["runs"].c.id==run_id).values(state="waiting_user",lease_owner=None,lease_expires_at=None,updated_at=now,
                scheduler_state='none',slot_expires_at=None,queue_entered_at=None,queue_deadline_at=None))
            await c.execute(t["run_attempts"].update().where(t["run_attempts"].c.run_id==run_id,t["run_attempts"].c.attempt==run["attempt"]).values(finished_at=now,outcome="waiting_user"))
            await append_event(c,run,"clarification.required",{"clarification_id":str(question["id"]),"question_key":question_key,"reason":reason,"question_schema":question_schema})
            return question

    async def answer_clarification(self,user_id,run_id,clarification_id,expected_revision_id,source_message_id,idempotency_key,answer):
        from jsonschema import Draft202012Validator, ValidationError
        from app.infrastructure.persistence.user_state import append_revision_locked
        safe_payload(answer)
        fingerprint=canonical_hash({"run_id":str(run_id),"question_id":str(clarification_id),"revision_id":str(expected_revision_id),"source_message_id":str(source_message_id),"answer":answer})
        async with self.engine.begin() as c:
            t=tables()
            existing=await one(c,sa.select(t["idempotency_records"]).where(t["idempotency_records"].c.user_id==user_id,t["idempotency_records"].c.operation_type=="continue",t["idempotency_records"].c.idempotency_key==idempotency_key))
            if existing:
                if existing["input_hash"]!=fingerprint:raise StateError("IDEMPOTENCY_CONFLICT","同一回答重试键对应不同输入")
                return existing["response_body"]
            admission_pool=await self.scheduler.check_capacity_on(c,user_id) if self.scheduler is not None else None
            run=await owned(c,t["runs"],run_id,user_id,lock=True)
            # A concurrent identical answer may have committed while waiting on run.
            existing=await one(c,sa.select(t["idempotency_records"]).where(t["idempotency_records"].c.user_id==user_id,t["idempotency_records"].c.operation_type=="continue",t["idempotency_records"].c.idempotency_key==idempotency_key))
            if existing:
                if existing["input_hash"]!=fingerprint:raise StateError("IDEMPOTENCY_CONFLICT","同一回答重试键对应不同输入")
                return existing["response_body"]
            revision=await owned(c,t["requirement_revisions"],expected_revision_id,user_id)
            if revision.get('task_id') is not None:
                from app.infrastructure.persistence.multitask import validate_task_budget_on
                await validate_task_budget_on(c,user_id,revision['id'])
            requirement=await owned(c,t["requirements"],revision["requirement_id"],user_id,lock=True)
            question=await owned(c,t["clarifications"],clarification_id,user_id,lock=True);now=await db_now(c)
            message=await owned(c,t["messages"],source_message_id,user_id)
            if (run["state"]!="waiting_user" or question["run_id"]!=run_id or question["state"]!="open"
                    or question["requirement_revision_id"]!=expected_revision_id or run["requirement_revision_id"]!=expected_revision_id
                    or requirement["current_revision_id"]!=expected_revision_id
                    or question["expires_at"] is not None and question["expires_at"]<=now
                    or message["conversation_id"]!=run["conversation_id"] or message["role"]!="user"):
                raise StateError("VERSION_CONFLICT","澄清已失效或来源消息不适用")
            try: Draft202012Validator(question["question_schema"]["answer_schema"]).validate(answer)
            except ValidationError as error:raise StateError("INVALID_ARGUMENT","答案不符合题目合同",http_status=422) from error
            if set(answer)!={"value"}:raise StateError("INVALID_ARGUMENT","答案必须只包含value",http_status=422)
            field=question["question_schema"]["field"];path="/"+field
            provenance={k:v for k,v in revision["payload"].get("field_provenance",{}).items() if k!=path and not k.startswith(path+"/")}
            provenance[path]={"source_kind":"clarification","message_id":str(source_message_id),"reason":"clarification:"+str(clarification_id)}
            draft=revision["payload"]|{field:answer["value"],"field_provenance":provenance}
            new_revision=await append_revision_locked(c,user_id,requirement["id"],expected_revision_id,draft,source_message_id)
            await c.execute(t["clarifications"].update().where(t["clarifications"].c.id==clarification_id).values(state="answered",answer=answer,answered_message_id=source_message_id,answered_at=now))
            original=await owned(c,t["operations"],run["operation_id"],user_id)
            continuation=original["input_payload"]|{"clarification":{"question_id":str(clarification_id),"parent_run_id":str(run_id),
                "answered_revision_id":str(expected_revision_id),"source_message_id":str(source_message_id),"answer":answer}}
            agent_continuation='agent_request' in continuation
            if agent_continuation:
                continuation['root_run_id']=original['input_payload'].get('root_run_id',str(run_id))
                continuation['agent_request']=dict(continuation['agent_request'])|{
                    'expected_requirement_revision_id':str(new_revision['id']),
                    'source_message_id':str(source_message_id)}
            response=await self.accept_locked(c,user_id,run["conversation_id"],new_revision["id"],"continue",idempotency_key,fingerprint,continuation,
                base_version=original["base_build_version_id"],parent_run=run_id,admission_pool=admission_pool)
            await self._finish(c,run,"succeeded",now,payload={"kind":"continued","continuation_run_id":response["run_id"]})
            return response

    async def claim_outbox(self,dispatcher,limit=50,*,topics=None):
        if not isinstance(dispatcher,str) or not dispatcher or type(limit) is not int or not 1<=limit<=100:raise StateError("INVALID_ARGUMENT","分发领取参数无效",http_status=422)
        async with self.engine.begin() as c:
            t=tables()["outbox_events"];now=await db_now(c)
            rows=(await c.execute(sa.select(t).where(t.c.available_at<=now,sa.or_(t.c.state=="pending",sa.and_(t.c.state=="publishing",t.c.lease_expires_at<now)),
                t.c.topic.in_(topics) if topics is not None else sa.true())
                .order_by(t.c.available_at,t.c.id).limit(limit).with_for_update(skip_locked=True))).mappings().all()
            claimed=[]
            for r in rows:
                claimed.append(await one(c,t.update().where(t.c.id==r["id"]).values(state="publishing",lease_owner=dispatcher,lease_expires_at=now+timedelta(seconds=30),
                    fencing_token=r["fencing_token"]+1,attempts=r["attempts"]+1).returning(t)))
            return claimed

    async def ack_outbox(self,event_id,dispatcher,fence,*,success=True):
        async with self.engine.begin() as c:
            t=tables()["outbox_events"];now=await db_now(c)
            row=await one(c,sa.select(t).where(t.c.id==event_id).with_for_update())
            if row is None or row["state"]!="publishing" or row["lease_owner"]!=dispatcher or row["fencing_token"]!=fence or row["lease_expires_at"]<=now:raise StateError("LEASE_LOST","分发租约已失效")
            state="published" if success else "dead" if row["attempts"]>=5 else "pending"
            await c.execute(t.update().where(t.c.id==event_id).values(state=state,lease_owner=None,lease_expires_at=None,
                published_at=now if success else None,available_at=now+timedelta(seconds=min(60,2**row["attempts"])),last_error=None if success else {"code":"DELIVERY_FAILED"}))
            return {"id":event_id,"state":state}

    async def start_invocation(self,user_id,run_id,attempt_id,call_id,purpose,provider,model,request_hash,worker_id,fence,attempt_index=0):
        if (purpose not in PURPOSES or not isinstance(provider,str) or not 1<=len(provider)<=128
                or not isinstance(model,str) or not 1<=len(model)<=256 or not isinstance(request_hash,str)
                or len(request_hash)!=64 or any(x not in '0123456789abcdef' for x in request_hash)
                or type(attempt_index) is not int or attempt_index<0):raise StateError("INVALID_ARGUMENT","调用身份无效",http_status=422)
        async with self.engine.begin() as c:
            t=tables();ledger=schema.knowledge_tables["model_invocations"]
            await owned(c,t["runs"],run_id,user_id)
            existing=await one(c,sa.select(ledger).where(ledger.c.call_id==call_id))
            if existing:
                if existing["run_id"]!=run_id:raise StateError("NOT_FOUND","调用不存在",http_status=404)
                if any(existing[k]!=v for k,v in {"attempt_id":attempt_id,"purpose":purpose,"provider":provider,"model":model,"request_hash":request_hash,"attempt_index":attempt_index}.items()):
                    raise StateError("IDEMPOTENCY_CONFLICT","调用ID被不同请求复用")
                return existing
            run,now=await fenced(c,run_id,worker_id,fence,user_id)
            attempt=await one(c,sa.select(t["run_attempts"]).where(t["run_attempts"].c.id==attempt_id,t["run_attempts"].c.run_id==run_id,
                t["run_attempts"].c.fencing_token==fence,t["run_attempts"].c.worker_id==worker_id,t["run_attempts"].c.finished_at.is_(None)))
            if attempt is None:raise StateError("LEASE_LOST","调用不属于当前运行尝试")
            return await one(c,ledger.insert().values(id=uuid4(),call_id=call_id,context_kind='run',run_id=run_id,attempt_id=attempt_id,purpose=purpose,provider=provider,model=model,
                requested_model=model,request_hash=request_hash,state="started",started_at=now,offline_batch_ref=None,offline_batch_sha=None,attempt_index=attempt_index,
                usage_source="unknown",usage_completeness="unknown",known_fields={},raw_usage={},usage_units={},environment="online",project_ref="oria-online",
                cost_kind="unknown").returning(ledger))

    async def settle_invocation(self,user_id,call_id,expected_version,payload):
        fields={"state","input_tokens","output_tokens","cached_input_tokens","cache_write_tokens","cost_amount","cost_currency","cost_kind",
                "usage_source","usage_completeness","known_fields","raw_usage","usage_units","provider_request_id","returned_model","pricing_version","error"}
        if type(expected_version) is not int or expected_version<0 or not isinstance(payload,dict) or set(payload)-fields:
            raise StateError("INVALID_ARGUMENT","结算合同无效",http_status=422)
        safe_payload(payload)
        if payload.get("state") not in {"succeeded","failed","cancelled","unknown"}:raise StateError("INVALID_ARGUMENT","结算状态无效",http_status=422)
        for key in ("input_tokens","output_tokens","cached_input_tokens","cache_write_tokens"):
            value=payload.get(key)
            if value is not None and (type(value) is not int or value<0 or value>2**63-1):raise StateError("INVALID_ARGUMENT","Token必须为非负整数或NULL",http_status=422)
        if payload.get("input_tokens") is not None and payload.get("cached_input_tokens") is not None and payload["cached_input_tokens"]>payload["input_tokens"]:
            raise StateError("INVALID_ARGUMENT","缓存Token不能重复超过输入",http_status=422)
        if payload.get("usage_source","unknown") not in {"reported","estimated","not_applicable","unknown"} or payload.get("usage_completeness","unknown") not in {"complete","partial","unknown","not_applicable"}:
            raise StateError("INVALID_ARGUMENT","用量可知性无效",http_status=422)
        def numeric_usage(value):
            if isinstance(value,dict):return all(isinstance(k,str) and numeric_usage(v) for k,v in value.items())
            return type(value) in (int,float) and Decimal(str(value)).is_finite() and value>=0
        if not numeric_usage(payload.get("raw_usage",{})):raise StateError("INVALID_ARGUMENT","原始usage仅存白名单数值",http_status=422)
        known=payload.get("known_fields",{})
        if not isinstance(known,dict) or any(type(v) is not bool and v not in ("not_applicable","unknown") for v in known.values()):
            raise StateError("INVALID_ARGUMENT","可知字段必须是可知性标记",http_status=422)
        if not numeric_usage(payload.get("usage_units",{})):raise StateError("INVALID_ARGUMENT","计费单位仅存数值",http_status=422)
        cost_kind=payload.get("cost_kind","unknown");currency=payload.get("cost_currency");cost=payload.get("cost_amount")
        if cost_kind=="unknown":
            if cost is not None or currency is not None:raise StateError("INVALID_ARGUMENT","未知费用不能伪装0",http_status=422)
        elif cost_kind in {"reported","estimated"}:
            try:value=Decimal(str(cost))
            except Exception as error:raise StateError("INVALID_ARGUMENT","费用无效",http_status=422) from error
            if not value.is_finite() or value<0 or not isinstance(currency,str) or len(currency)!=3 or not all('A'<=ch<='Z' for ch in currency):raise StateError("INVALID_ARGUMENT","费用币种无效",http_status=422)
        else:raise StateError("INVALID_ARGUMENT","费用性质无效",http_status=422)
        fingerprint=canonical_hash(payload)
        async with self.engine.begin() as c:
            ledger=schema.knowledge_tables["model_invocations"]
            row=await one(c,sa.select(ledger).where(ledger.c.call_id==call_id).with_for_update())
            if row is None or row["run_id"] is None:raise StateError("NOT_FOUND","在线调用不存在",http_status=404)
            await owned(c,tables()["runs"],row["run_id"],user_id)
            if row["settlement_hash"]==fingerprint:return row
            if row["settlement_version"]!=expected_version:raise StateError("VERSION_CONFLICT","结算版本已变化")
            for key in ("input_tokens","output_tokens","cached_input_tokens","cache_write_tokens"):
                if row[key] is not None and key in payload and payload[key] is None:
                    raise StateError("USAGE_CONFLICT","已知用量不能被未知值覆盖")
            if payload.get("usage_completeness")=="complete":
                required=("input_tokens","output_tokens") if row["purpose"] in {"main","summarize","judge","expert","translation"} else ("input_tokens",)
                if not payload.get("usage_units") and any(payload.get(key,row[key]) is None for key in required):
                    raise StateError("INVALID_ARGUMENT","完整用量缺少必要字段",http_status=422)
            # Late usage can settle after cancellation; it never touches run/versions.
            changes=dict(payload)
            if "cost_amount" in changes and changes["cost_amount"] is not None:changes["cost_amount"]=Decimal(str(changes["cost_amount"]))
            changes.update(finished_at=await db_now(c),settlement_version=expected_version+1,settlement_hash=fingerprint)
            return await one(c,ledger.update().where(ledger.c.id==row["id"],ledger.c.settlement_version==expected_version).values(**changes).returning(ledger))

    async def usage_summary(self,user_id,run_id):
        async with self.engine.connect() as c:
            await owned(c,tables()["runs"],run_id,user_id)
            ledger=schema.knowledge_tables["model_invocations"]
            rows=[dict(r) for r in (await c.execute(sa.select(ledger).where(ledger.c.run_id==run_id))).mappings()]
            return {"requests":len(rows),"input_tokens_known":sum(r["input_tokens"] or 0 for r in rows),
                "output_tokens_known":sum(r["output_tokens"] or 0 for r in rows),
                "known_total_tokens":sum((r["input_tokens"] or 0)+(r["output_tokens"] or 0) for r in rows),
                "unknown_calls":sum(r["usage_completeness"] in {"unknown","partial"} for r in rows)}

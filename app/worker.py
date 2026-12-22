"""Independent M7 consumer. No work depends on an open HTTP subscription."""
import asyncio
import logging
import json
from contextlib import suppress
from uuid import uuid4

import sqlalchemy as sa
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import load_settings
from app.domain.state_contracts import StateError
from app.infrastructure.persistence.run_state import db_now, tables

logger = logging.getLogger('oria.worker')


class Worker:
    def __init__(self, app, *, worker_id=None):
        self.app=app
        self.settings=load_settings()
        from app.infrastructure.retrieval.observability import configure
        configure(self.settings)
        self.worker_id=worker_id or 'm7-'+str(uuid4())
        self.agent=app.state.agent_turn_service
        self.scheduler=app.state.scheduler_runtime
        self.active={}
        self.metadata_task=None
        self.redis=Redis.from_url(self.settings.redis_url.get_secret_value(),socket_timeout=3,socket_connect_timeout=2)
        self.stream=f'oria:{self.settings.runtime_environment}:{self.settings.deployment_id}:runtime:wakeups'
        self.cursor='0-0'

    async def dispatch(self):
        store=self.agent.store.runs
        topics=('run.ready','run.result_available','run.cancel_requested','turn.routed')
        for row in await store.claim_outbox(self.worker_id,topics=topics):
            try:
                await self.redis.xadd(self.stream,{'event_id':str(row['id']),'topic':row['topic'],
                    'aggregate_id':str(row['aggregate_id']),'payload':json.dumps(row['payload'])},maxlen=10000,approximate=True)
            except RedisError:
                await store.ack_outbox(row['id'],self.worker_id,row['fencing_token'],success=False)
            else:
                await store.ack_outbox(row['id'],self.worker_id,row['fencing_token'])

    async def run_claim(self, claim):
        uid,rid=claim['user_id'],claim['id']
        if not self.settings.worker_model_calls_enabled:
            await self.agent.store.runs.fail(uid,rid,self.worker_id,claim['fencing_token'],'MODEL_CALLS_PAUSED')
            if claim['run_kind']=='expert':
                await self.scheduler.resume_ready(rid)
                return
            from app.application.services.automation_execution import finish_automation_run
            await finish_automation_run(self.app.state.personal_capabilities_service,rid)
            return
        if claim['run_kind']=='expert':
            await self.agent.runtime.run_expert_claim(claim)
        else:
            await self.agent.resume(uid,rid,initial_claim=claim,preserve_on_interrupt=True)

    async def tick(self):
        for rid, task in list(self.active.items()):
            if task.done():
                self.active.pop(rid)
                try: task.result()
                except Exception:
                    # Never log provider payloads, credentials or private text.
                    logger.error('worker execution failed; durable lease will govern takeover',exc_info=False)
        for pool in ('chat_interactive','background','data'):
            await self.scheduler.maintain(pool)
        t=tables()['runs'];o=tables()['operations'];p=self.scheduler.t['scheduler_pools'];engine=self.agent.store.engine
        async with engine.connect() as c:
            candidates=(await c.execute(sa.select(t.c.id).join(o,o.c.id==t.c.operation_id).join(p,p.c.id==t.c.pool_id)
                .where(p.c.environment_key==self.scheduler.environment,
                    sa.or_(sa.and_(t.c.run_kind=='coordinator',o.c.input_payload.has_key('agent_request')),
                           sa.and_(t.c.run_kind=='expert',o.c.operation_type=='expert.dispatch',
                                   o.c.input_payload['background'].as_boolean().is_(True))),
                t.c.state.in_(['queued','running']),t.c.scheduler_state.in_(['waiting','active']))
                .order_by(t.c.arrival_seq).limit(400))).scalars().all()
        # RunStateStore.claim calls the PG fair pool gate. Enumerating candidates
        # does not allow this worker to jump the queue or a live lease.
        for rid in candidates:
            if rid in self.active:continue
            claim=await self.agent.store.runs.claim(rid,self.worker_id)
            if claim is not None:
                self.active[rid]=asyncio.create_task(self.run_claim(claim))

    async def schedule(self):
        service=self.app.state.personal_capabilities_service
        repo=service.repository
        async with repo.engine.connect() as c:now=await db_now(c)
        for did in await repo.due_definition_ids(now):
            try:await repo.accept_due(did,now,service.run_factory)
            except StateError as exc:
                logger.info('automation intake deferred: %s',exc.code)

    async def titles(self):
        if not (self.settings.worker_model_calls_enabled and self.settings.agent_allow_model_calls):return
        if self.metadata_task is not None:
            if not self.metadata_task.done():return
            try:self.metadata_task.result()
            except Exception:logger.info('metadata operation ended without a generated title')
            self.metadata_task=None
        t=tables()['conversations']
        async with self.agent.store.engine.connect() as c:
            rows=(await c.execute(sa.select(t.c.id,t.c.user_id,t.c.first_message_id).where(
                t.c.state=='active',t.c.title_source!='user',t.c.first_message_id.is_not(None),
                t.c.title_generation_operation_id.is_(None),t.c.title_status!='ready').order_by(t.c.created_at).limit(1))).mappings().all()
        for row in rows:
            self.metadata_task=asyncio.create_task(self.app.state.identity_service.generate_title(
                row['user_id'],row['id'],row['first_message_id'],allow_model=False))

    async def serve(self):
        try:
            while True:
                try:
                    await self.schedule()
                    await self.dispatch()
                    await self.tick()
                    await self.titles()
                except (StateError, OSError, sa.exc.SQLAlchemyError):
                    logger.error('worker dependency unavailable; retrying without model dispatch')
                try:
                    batches=await self.redis.xread({self.stream:self.cursor},count=100,
                        block=max(100,int(self.settings.worker_poll_seconds*1000)))
                    if batches:self.cursor=batches[-1][1][-1][0]
                except RedisError:
                    # Redis is only a wakeup hint. PG reconciliation continues.
                    await asyncio.sleep(self.settings.worker_poll_seconds)
        finally:
            if self.metadata_task is not None:
                self.metadata_task.cancel()
                with suppress(asyncio.CancelledError,Exception):await self.metadata_task
            for task in self.active.values():task.cancel()
            for task in self.active.values():
                with suppress(asyncio.CancelledError,Exception):await task
            await self.redis.aclose()


async def main():
    from app.main import create_app
    app=create_app()
    async with app.router.lifespan_context(app):
        await Worker(app).serve()


if __name__=='__main__':
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())

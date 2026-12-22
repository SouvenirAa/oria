"""Atomic pool admission and fair claim primitives, not a worker/execution engine."""
from datetime import timedelta
from uuid import UUID,uuid4
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app.domain.state_contracts import StateError
from app.infrastructure.persistence.run_state import TERMINAL,one,db_now,append_event,outbox
from app.infrastructure.trace_context import preserve_trace


def choose_fair(candidates,owner_tickets,cursor,now,aging_after_ms):
    """One FIFO head per owner, then 3:1 class rotation and owner fairness.

    Callers remove owners at their active cap and expired/ineligible rows first.
    Aging may replace only the third service opportunity in each four-cycle.
    """
    heads={}
    for row in sorted(candidates,key=lambda r:r['arrival_seq']): heads.setdefault(row['user_id'],row)
    rows=list(heads.values())
    if not rows:return None
    order=lambda r:(owner_tickets.get(r['user_id'],0),r['arrival_seq'],str(r['user_id']))
    if cursor==2:
        aged=[r for r in rows if (now-r['first_queued_at']).total_seconds()*1000>=aging_after_ms]
        if aged:return min(aged,key=order)
    desired='heavy' if cursor==3 else 'standard'
    preferred=[r for r in rows if r['workload_class']==desired]
    return min(preferred or rows,key=order)


class SchedulerRuntime:
    def __init__(self,engine,metadata=None,environment='development'):
        if metadata is None:
            from app.infrastructure.db.schema import metadata
        self.engine,self.t,self.environment=engine,metadata.tables,environment

    async def configure_pool(self,pool_key,policy_version_id,*,max_active=None):
        if pool_key not in {'chat_interactive','background','data'}:raise StateError('POOL_INVALID','执行池无效',422)
        p=self.t['scheduler_pools'];active=max_active or (2 if pool_key=='chat_interactive' else 1)
        async with self.engine.begin() as c:
            await c.execute(insert(p).values(id=uuid4(),environment_key=self.environment,pool_key=pool_key,
                policy_version_id=policy_version_id,max_active=active,max_queue_wait_ms=30000 if pool_key=='chat_interactive' else 300000)
                .on_conflict_do_nothing(index_elements=['environment_key','pool_key']))
            return await one(c,sa.select(p).where(p.c.environment_key==self.environment,p.c.pool_key==pool_key))

    async def pool_on(self,c,pool_key):
        p=self.t['scheduler_pools']
        # Serialize scheduling without blocking run FK KEY SHARE checks. A
        # checkpoint already owns its run; UPDATE here would invert pool→run.
        row=await one(c,sa.select(p).where(p.c.pool_key==pool_key,p.c.environment_key==self.environment).with_for_update(key_share=True))
        if not row:raise StateError('POOL_UNCONFIGURED','执行池尚未发布',503)
        return row

    async def owner_on(self,c,pool,user_id):
        o=self.t['scheduler_owners']
        await c.execute(insert(o).values(id=uuid4(),pool_id=pool['id'],user_id=user_id,
            last_served_ticket=pool['service_ticket']).on_conflict_do_nothing(index_elements=['pool_id','user_id']))
        # Ticket changes need NO KEY UPDATE. Run commits can still check the owner FK.
        return await one(c,sa.select(o).where(o.c.pool_id==pool['id'],o.c.user_id==user_id).with_for_update(key_share=True))

    async def check_capacity_on(self,c,user_id,pool_key='chat_interactive',*,exclude_run_id=None):
        """Acquire pool→owner before callers lock requirements/root/plan.

        Must be composed in the SAME transaction as accepting operation, consuming
        clarification, creating run and recording the response/outbox. On overflow
        raise 429; transaction rollback leaves the original question unanswered.
        """
        pool=await self.pool_on(c,pool_key);await self.owner_on(c,pool,user_id)
        if pool['state']!='enabled':raise StateError('POOL_DRAINING','当前暂不接收新任务',503)
        runs=self.t['runs'];now=await db_now(c)
        conditions=[runs.c.pool_id==pool['id'],runs.c.scheduler_state=='waiting',
            runs.c.state.in_(['queued','running']),runs.c.deadline_at>now,runs.c.queue_deadline_at>now]
        if exclude_run_id is not None:conditions.append(runs.c.id!=exclude_run_id)
        all_count,owner_count=(await c.execute(sa.select(sa.func.count(),
            sa.func.count().filter(runs.c.user_id==user_id)).where(*conditions))).one()
        # Runnable parked parents have already been accepted: they get the next
        # available queue capacity before a later newly accepted operation.
        ready=(await c.execute(sa.select(sa.func.count()).where(runs.c.pool_id==pool['id'],
            runs.c.scheduler_state=='parked',runs.c.checkpoint['scheduler_resume_ready'].as_boolean()==True,
            runs.c.state=='running',runs.c.deadline_at>now))).scalar_one()
        if all_count+ready>=pool['max_waiting'] or owner_count>=pool['max_waiting_per_owner']:
            raise StateError('QUEUE_FULL','任务较多，请稍后重试',429,retry_after_seconds=2)
        return pool

    async def admit_on(self,c,run_id,pool_key='chat_interactive',workload_class='heavy',*,pool=None):
        if workload_class not in {'standard','heavy'}:raise StateError('WORKLOAD_INVALID','任务成本类别无效',422)
        r=self.t['runs'];initial=await one(c,sa.select(r).where(r.c.id==run_id))
        if not initial:raise StateError('NOT_FOUND','运行不存在',404)
        if initial.get('scheduler_state') in {'waiting','active','parked'}:return initial
        pool=pool or await self.check_capacity_on(c,initial['user_id'],pool_key,exclude_run_id=run_id)
        run=await one(c,sa.select(r).where(r.c.id==run_id).with_for_update());now=await db_now(c)
        if run['deadline_at']<=now:raise StateError('RUN_DEADLINE_EXCEEDED','运行期限已过')
        seq=pool['next_arrival_seq']
        await c.execute(self.t['scheduler_pools'].update().where(self.t['scheduler_pools'].c.id==pool['id'])
            .values(next_arrival_seq=seq+1,lock_version=self.t['scheduler_pools'].c.lock_version+1))
        return await one(c,r.update().where(r.c.id==run_id).values(pool_id=pool['id'],workload_class=workload_class,
            scheduler_state='waiting',arrival_seq=seq,first_queued_at=now,queue_entered_at=now,
            queue_deadline_at=min(run['deadline_at'],now+timedelta(milliseconds=pool['max_queue_wait_ms'])),
            slot_expires_at=None).returning(r))

    async def _prepare_on(self,c,pool_key):
        """Lock the entire current owner set before ANY run. Pool lock freezes
        admission; cancellations use run CAS only and cannot create new owners.
        """
        pool=await self.pool_on(c,pool_key);o=self.t['scheduler_owners'];r=self.t['runs']
        owners=[dict(x) for x in (await c.execute(sa.select(o).where(o.c.pool_id==pool['id'])
            .order_by(o.c.user_id).with_for_update(key_share=True))).mappings()]
        # Scheduler updates never change a run key. The weaker row lock lets
        # a child commit foreign keys while scheduling holds its parent row.
        rows=[dict(x) for x in (await c.execute(sa.select(r).where(r.c.pool_id==pool['id'],
            r.c.scheduler_state.in_(['waiting','active','parked'])).order_by(
                sa.case((r.c.run_kind=='expert',1),else_=0),r.c.id).with_for_update(key_share=True))).mappings()]
        return pool,owners,rows,await db_now(c)

    async def maintain(self,pool_key):
        """Separate maintenance transaction avoids acquiring another owner after
        locking a run during claim. All owner/root locks follow the same order.
        """
        async with self.engine.begin() as c:
            pool,owners,rows,now=await self._prepare_on(c,pool_key);r=self.t['runs']
            waiting=sum(x['scheduler_state']=='waiting' and x['state'] in {'queued','running'} and x['deadline_at']>now and x['queue_deadline_at']>now for x in rows)
            for run in rows:
                if run['state'] in {'succeeded','failed','cancelled','waiting_user'}:
                    # Legacy terminal rows are immutable. Effective slot counts
                    # already exclude them; never rewrite terminal history.
                    continue
                expired=run['deadline_at']<=now or run['scheduler_state']=='waiting' and run['queue_deadline_at']<=now
                if expired:
                    code='RUN_DEADLINE_EXCEEDED' if run['deadline_at']<=now else 'QUEUE_TIMEOUT'
                    await append_event(c,run,'run.failed',{'code':code})
                    await c.execute(r.update().where(r.c.id==run['id']).values(state='failed',error={'code':code},finished_at=now,
                        lease_owner=None,lease_expires_at=None,scheduler_state='none',slot_expires_at=None))
                    if run['scheduler_state']=='waiting':waiting-=1
            ready=sorted((x for x in rows if x['state']=='running' and x['scheduler_state']=='parked' and
                x['checkpoint'].get('scheduler_resume_ready') and x['deadline_at']>now),key=lambda x:x['arrival_seq'])
            for run in ready:
                owner_wait=sum(x['scheduler_state']=='waiting' and x['user_id']==run['user_id'] for x in rows)
                if waiting>=pool['max_waiting'] or owner_wait>=pool['max_waiting_per_owner']:continue
                remaining=pool['max_queue_wait_ms']-run['queue_wait_ms']
                if remaining<=0:continue
                await c.execute(r.update().where(r.c.id==run['id'],r.c.scheduler_state=='parked').values(
                    scheduler_state='waiting',queue_entered_at=now,queue_deadline_at=min(run['deadline_at'],now+timedelta(milliseconds=remaining))))
                run['scheduler_state']='waiting';waiting+=1

    async def atomic_claim_next(self,pool_key,worker_id,*,target_run_id=None):
        await self.maintain(pool_key)
        async with self.engine.begin() as c:
            pool,owners,rows,now=await self._prepare_on(c,pool_key)
            if pool['state']=='disabled':return None
            active=[r for r in rows if r['state']=='running' and r['scheduler_state']=='active' and
                r['slot_expires_at'] and r['slot_expires_at']>now and r['lease_expires_at']>now and r['deadline_at']>now]
            if len(active)>=pool['max_active']:return None
            candidates=[r for r in rows if r['scheduler_state']=='waiting' and r['state'] in {'queued','running'} and
                r['deadline_at']>now and r['queue_deadline_at']>now and
                (r['state']=='queued' or r['lease_owner']==worker_id or r['lease_expires_at']<=now) and
                sum(a['user_id']==r['user_id'] for a in active)<pool['max_active_per_owner']]
            # Active work with an expired lease is eligible for takeover only
            # through this same pool gate; never resurrect a cancelled row.
            candidates += [r for r in rows if r['state']=='running' and r['scheduler_state']=='active' and
                r['lease_expires_at']<=now and r['deadline_at']>now and r['attempt']<3 and
                sum(a['user_id']==r['user_id'] for a in active)<pool['max_active_per_owner']]
            selected=choose_fair(candidates,{o['user_id']:o['last_served_ticket'] for o in owners},
                pool['class_cursor'],now,pool['aging_after_ms'])
            if selected is None:return None
            if target_run_id is not None and selected['id']!=target_run_id:return None
            r=self.t['runs'];o=self.t['scheduler_owners'];p=self.t['scheduler_pools'];run=selected
            same_owner=run['state']=='running' and run['lease_owner']==worker_id and run['lease_expires_at']>now
            if run['state']=='running' and run['lease_expires_at']>now and not same_owner:
                # A parked parent's live control lease belongs to its coordinator.
                return None
            changes=dict(scheduler_state='active',slot_epoch=run['slot_epoch']+1,
                slot_expires_at=min(run['deadline_at'],now+timedelta(seconds=60)),queue_entered_at=None,
                queue_deadline_at=None,queue_wait_ms=run['queue_wait_ms']+max(0,int((now-run['queue_entered_at']).total_seconds()*1000)) if run['queue_entered_at'] else run['queue_wait_ms'])
            if not same_owner:
                if run['attempt']>=3:return None
                if run['attempt']:
                    await c.execute(self.t['run_attempts'].update().where(self.t['run_attempts'].c.run_id==run['id'],
                        self.t['run_attempts'].c.finished_at.is_(None)).values(finished_at=now,outcome='lost_lease'))
                changes.update(state='running',attempt=run['attempt']+1,fencing_token=run['fencing_token']+1,
                    lease_owner=worker_id,lease_expires_at=min(run['deadline_at'],now+timedelta(seconds=60)),started_at=run['started_at'] or now)
                await c.execute(self.t['run_attempts'].insert().values(id=uuid4(),run_id=run['id'],attempt=changes['attempt'],
                    fencing_token=changes['fencing_token'],worker_id=worker_id,started_at=now))
            claimed=await one(c,r.update().where(r.c.id==run['id']).values(**changes).returning(r))
            ticket=pool['service_ticket']+1
            await c.execute(p.update().where(p.c.id==pool['id']).values(service_ticket=ticket,class_cursor=(pool['class_cursor']+1)%4))
            await c.execute(o.update().where(o.c.pool_id==pool['id'],o.c.user_id==run['user_id']).values(last_served_ticket=ticket,updated_at=now))
            attempt=await one(c,sa.select(self.t['run_attempts']).where(self.t['run_attempts'].c.run_id==run['id'],
                self.t['run_attempts'].c.attempt==claimed['attempt']))
            claimed['attempt_id']=attempt['id'];return claimed

    async def park(self,ctx,checkpoint,*,wait_for_children=()):
        async with self.engine.begin() as c:
            r=self.t['runs'];initial=await one(c,sa.select(r).where(r.c.id==ctx.run_id,r.c.user_id==ctx.user_id))
            if not initial or initial['pool_id'] is None:raise StateError('POOL_REQUIRED','运行尚未分配执行池')
            pool=await one(c,sa.select(self.t['scheduler_pools']).where(self.t['scheduler_pools'].c.id==initial['pool_id']).with_for_update(key_share=True))
            await self.owner_on(c,pool,ctx.user_id)
            run=await one(c,sa.select(r).where(r.c.id==ctx.run_id).with_for_update());now=await db_now(c)
            if run['lease_owner']!=ctx.worker_id or run['fencing_token']!=ctx.fencing_token or run['lease_expires_at']<=now or run['state']!='running':
                raise StateError('LEASE_LOST','协调运行已失去租约')
            parked=(await c.execute(sa.select(sa.func.count(),sa.func.count().filter(r.c.user_id==ctx.user_id))
                .where(r.c.pool_id==pool['id'],r.c.scheduler_state=='parked',r.c.state=='running',r.c.deadline_at>now))).one()
            if parked[0]>=pool['max_parked'] or parked[1]>=pool['max_parked_per_owner']:raise StateError('PARK_CAPACITY','等待任务已达到上限',429)
            parked_checkpoint={**checkpoint,'scheduler_resume_ready':False,
                'scheduler_waiting_child_ids':sorted({str(child_id) for child_id in wait_for_children})}
            return await one(c,r.update().where(r.c.id==run['id']).values(scheduler_state='parked',slot_expires_at=None,
                checkpoint=preserve_trace(run.get('checkpoint'),parked_checkpoint)).returning(r))

    async def resume_ready(self,child_run_id):
        async with self.engine.begin() as c:
            r=self.t['runs'];child=await one(c,sa.select(r).where(r.c.id==child_run_id))
            if not child or child['state'] not in TERMINAL:return None
            parent=await one(c,sa.select(r).where(r.c.id==child['parent_run_id']).with_for_update())
            if not parent or parent['state']!='running' or parent['scheduler_state']!='parked':return parent
            checkpoint=parent['checkpoint']
            if checkpoint.get('scheduler_resume_ready'):return parent
            waiting_ids=checkpoint.get('scheduler_waiting_child_ids')
            if waiting_ids:
                if str(child_run_id) not in waiting_ids:return parent
                terminal_count=await c.scalar(sa.select(sa.func.count()).select_from(r).where(
                    r.c.parent_run_id==parent['id'],r.c.id.in_([UUID(value) for value in waiting_ids]),
                    r.c.state.in_(TERMINAL)))
                if terminal_count!=len(waiting_ids):return parent
            await c.execute(r.update().where(r.c.id==parent['id']).values(checkpoint={**checkpoint,'scheduler_resume_ready':True}))
            await outbox(c,'run.resume_ready',parent['id'],{'run_id':str(parent['id'])})
            return parent

    async def reclaim(self,ctx):
        """Reacquire a slot for the still-current parked coordinator, preserving
        attempt/fence. Queue limits and the pool's fair order remain enforced.
        """
        async with self.engine.connect() as c:
            p=self.t['scheduler_pools'];r=self.t['runs']
            pool_key=(await c.execute(sa.select(p.c.pool_key).join(r,r.c.pool_id==p.c.id).where(r.c.id==ctx.run_id))).scalar_one()
        claimed=await self.atomic_claim_next(pool_key,ctx.worker_id,target_run_id=ctx.run_id)
        return claimed

    async def renew(self,ctx):
        """Heartbeat control lease and, only if still held, physical slot.
        Neither a parked run nor a stale epoch gains a new slot from renewal.
        """
        async with self.engine.begin() as c:
            r,p=self.t['runs'],self.t['scheduler_pools']
            initial=await one(c,sa.select(r).where(r.c.id==ctx.run_id,r.c.user_id==ctx.user_id))
            if not initial or initial['pool_id'] is None:raise StateError('POOL_REQUIRED','运行缺少执行池')
            pool=await one(c,sa.select(p).where(p.c.id==initial['pool_id']).with_for_update(key_share=True))
            await self.owner_on(c,pool,ctx.user_id)
            row=await one(c,sa.select(r).where(r.c.id==ctx.run_id).with_for_update());now=await db_now(c)
            if row['state']!='running' or row['lease_owner']!=ctx.worker_id or row['fencing_token']!=ctx.fencing_token or row['lease_expires_at']<=now or row['deadline_at']<=now:
                raise StateError('LEASE_LOST','运行租约已失效')
            changes={'lease_expires_at':min(row['deadline_at'],now+timedelta(seconds=60))}
            if row['scheduler_state']=='active':
                if row['slot_expires_at']<=now or getattr(ctx,'slot_epoch',row['slot_epoch'])!=row['slot_epoch']:
                    raise StateError('SLOT_LOST','运行执行槽已失效')
                changes['slot_expires_at']=changes['lease_expires_at']
            return await one(c,r.update().where(r.c.id==ctx.run_id).values(**changes).returning(r))

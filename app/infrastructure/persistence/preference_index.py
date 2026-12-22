"""Optional private soft-preference projection and bounded outbox consumption.

This module creates no provider client. Embedding is an injected, cost-gated
operation. The public product and knowledge collections are never touched.
"""
from datetime import timedelta
import math
from uuid import UUID, uuid4, uuid5

import sqlalchemy as sa
from qdrant_client import models
from qdrant_client.http.exceptions import UnexpectedResponse, ResponseHandlingException

from app.domain.identity_contracts import applicable_preference
from app.domain.state_contracts import StateError, canonical_hash
from app.infrastructure.persistence.identity import one, table


NAMESPACE=UUID('2d85f695-22b8-4ce5-9f7a-68fb78bb91b2')
TOPICS=('preference.index.upsert','preference.index.delete')


class PrivatePreferenceIndex:
    def __init__(self,repository,client,embedding_port,*,embedding_space_sha256,dimension=1024):
        if (len(embedding_space_sha256)!=64 or any(c not in '0123456789abcdef' for c in embedding_space_sha256)
                or type(dimension) is not int or dimension<1):
            raise ValueError('A frozen embedding space and dimension are required')
        self.repository,self.client,self.embed=repository,client,embedding_port
        self.space,self.dimension=embedding_space_sha256,dimension
        self.collection='oria_user_preferences_'+embedding_space_sha256[:20]

    def point_id(self,user_id,preference_id,revision_id):
        return str(uuid5(NAMESPACE,':'.join(map(str,(user_id,preference_id,revision_id,self.space)))))

    def vector(self,values):
        if not isinstance(values,list) or len(values)!=self.dimension or any(
                type(x) not in (int,float) or not math.isfinite(x) for x in values) or not any(values):
            raise StateError('EMBEDDING_SPACE_MISMATCH','偏好向量不符合固定模型空间',503)
        return values

    async def prepare_collection(self):
        """Explicit administrative setup; never called implicitly from a normal PG fallback."""
        if await self.client.collection_exists(self.collection):
            info=await self.client.get_collection(self.collection)
            vectors=info.config.params.vectors
            if vectors.size!=self.dimension or vectors.distance!=models.Distance.COSINE:
                raise StateError('EMBEDDING_SPACE_MISMATCH','现有偏好集合空间不一致',503)
        else:
            await self.client.create_collection(self.collection,vectors_config=models.VectorParams(
                size=self.dimension,distance=models.Distance.COSINE))
        for key in ('user_id','preference_id','revision_id','embedding_space_sha256','scope_kind','domain_key','target_categories'):
            await self.client.create_payload_index(self.collection,field_name=key,field_schema=models.PayloadSchemaType.KEYWORD,wait=True)

    async def delete_revision(self,user_id,preference_id,revision_id):
        await self.client.delete(self.collection,points_selector=models.PointIdsList(
            points=[self.point_id(user_id,preference_id,revision_id)]),wait=True)

    async def project(self,topic,payload):
        if topic not in TOPICS:
            raise ValueError('Not a preference index event')
        uid,pid,rid=[UUID(str(payload[key])) for key in ('user_id','preference_id','revision_id')]
        fact=await self.repository.preference_index_payload(uid,pid,rid)
        if topic.endswith('.delete') or fact is None:
            await self.delete_revision(uid,pid,rid)
            return {'state':'applied','action':'delete_exact_revision'}
        # Required and compilable soft conditions are PG/deterministic inputs, not semantic Top-K.
        if fact['strength']!='soft' or fact.get('normalized_conditions'):
            await self.delete_revision(uid,pid,rid)
            return {'state':'applied','action':'postgres_only'}
        if self.embed is None:
            return {'state':'deferred','reason':'controlled_embedding_port_missing'}
        text=fact['statement']
        identity=canonical_hash({'user_id':str(uid),'preference_id':str(pid),'revision_id':str(rid),
            'space':self.space,'text':text})
        vector=self.vector(await self.embed(text,user_id=uid,purpose='embedding',
            request_identity=identity,embedding_space_sha256=self.space))
        current=await self.repository.preference_index_payload(uid,pid,rid)
        if current is None or current['statement']!=text:
            await self.delete_revision(uid,pid,rid)
            return {'state':'applied','action':'stale_ignored'}
        data={'index_kind':'user_preference','scope':'private','user_id':str(uid),'preference_id':str(pid),
            'revision_id':str(rid),'embedding_space_sha256':self.space,'state':'active',
            'scope_kind':fact['scope_kind'],'domain_key':fact.get('domain_key') or '',
            'all_categories':not fact.get('target_categories'),'target_categories':fact.get('target_categories') or [],
            'embedding_text_sha256':canonical_hash(text)}
        await self.client.upsert(self.collection,points=[models.PointStruct(
            id=self.point_id(uid,pid,rid),vector=vector,payload=data)],wait=True)
        # A revoke racing the network write is never readable through PG; remove a late projection too.
        if await self.repository.preference_index_payload(uid,pid,rid) is None:
            await self.delete_revision(uid,pid,rid)
        return {'state':'applied','action':'upsert_exact_revision'}

    async def search(self,*,user_id,query,domain_key,category=None,recipient='self',usage=None,limit=20):
        if self.embed is None:
            raise StateError('PREFERENCE_INDEX_UNAVAILABLE','偏好索引暂不可用，采用数据库回退',503)
        if type(limit) is not int or not 1<=limit<=200:
            raise StateError('INVALID_ARGUMENT','无效检索范围',422)
        user_id=UUID(str(user_id))
        request_identity=canonical_hash({'kind':'preference_query','user_id':str(user_id),'query':query,'space':self.space})
        vector=self.vector(await self.embed(query,user_id=user_id,purpose='embedding',
            request_identity=request_identity,embedding_space_sha256=self.space))
        def equal(key,value):return models.FieldCondition(key=key,match=models.MatchValue(value=value))
        must=[equal('index_kind','user_preference'),equal('scope','private'),equal('user_id',str(user_id)),
            equal('embedding_space_sha256',self.space),equal('state','active'),
            models.Filter(should=[equal('scope_kind','global'),equal('domain_key',domain_key)])]
        if category:
            must.append(models.Filter(should=[equal('all_categories',True),equal('target_categories',category)]))
        try:
            response=await self.client.query_points(self.collection,query=vector,query_filter=models.Filter(must=must),
                limit=min(200,limit*4),with_payload=True,with_vectors=False)
        except (UnexpectedResponse,ResponseHandlingException) as exc:
            raise StateError('PREFERENCE_INDEX_UNAVAILABLE','偏好索引暂不可用，采用数据库回退',503) from exc
        results=[]
        for point in response.points:
            p=point.payload or {}
            if (p.get('user_id')!=str(user_id) or p.get('embedding_space_sha256')!=self.space
                    or p.get('index_kind')!='user_preference' or p.get('scope')!='private'):
                continue
            try:
                pid,rid=UUID(p['preference_id']),UUID(p['revision_id'])
                current=await self.repository.preference_index_payload(user_id,pid,rid)
            except (ValueError,KeyError):
                continue
            if (current is None or current['strength']!='soft' or current.get('normalized_conditions')
                    or not applicable_preference(current,domain_key=domain_key,category=category,
                        recipient=recipient,usage=usage)):
                continue
            results.append({'user_id':str(user_id),'preference_id':str(pid),'revision_id':str(rid)})
            if len(results)==limit:break
        return results


class PreferenceIndexOutbox:
    """A single bounded drain call. A daemon/worker is intentionally left to M7."""
    def __init__(self,engine,index,owner_instance=None):
        self.engine,self.index,self.owner=engine,index,owner_instance or 'preference-index-'+str(uuid4())

    async def drain_once(self,limit=20):
        if type(limit) is not int or not 1<=limit<=100:raise ValueError('limit must be 1..100')
        report=[]
        for _ in range(limit):
            item=await self._drain_one()
            if not item:break
            report.extend(item)
        return report

    async def _drain_one(self):
        events=table('outbox_events')
        async with self.engine.begin() as c:
            now=(await c.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
            rows=(await c.execute(sa.select(events).where(events.c.topic.in_(TOPICS),events.c.available_at<=now,
                sa.or_(events.c.state=='pending',sa.and_(events.c.state=='publishing',events.c.lease_expires_at<now)))
                .order_by(events.c.available_at,events.c.id).limit(1).with_for_update(skip_locked=True))).mappings().all()
            claimed=[]
            for row in rows:
                updated=await one(c,events.update().where(events.c.id==row['id']).values(state='publishing',
                    lease_owner=self.owner,lease_expires_at=now+timedelta(seconds=60),attempts=events.c.attempts+1,
                    fencing_token=events.c.fencing_token+1).returning(events))
                claimed.append(updated)
        report=[]
        for event in claimed:
            try:
                result=await self.index.project(event['topic'],event['payload'])
                done=result['state']=='applied'
            except (StateError,OSError,TimeoutError,ValueError,UnexpectedResponse,ResponseHandlingException) as exc:
                result={'state':'deferred','reason':getattr(exc,'code','index_dependency_failed')}
                done=False
            async with self.engine.begin() as c:
                now=(await c.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
                update=dict(state='published' if done else 'pending',lease_owner=None,lease_expires_at=None,
                    published_at=now if done else None,available_at=now+timedelta(seconds=300 if not done else 0),
                    last_error=None if done else result)
                changed=await c.execute(events.update().where(events.c.id==event['id'],events.c.state=='publishing',
                    events.c.lease_owner==self.owner,events.c.fencing_token==event['fencing_token'],
                    events.c.lease_expires_at>now).values(**update))
                report.append({'event_id':str(event['id']),'state':result['state'] if changed.rowcount else 'lease_lost'})
        return report


def optional_preference_index(repository,*,client=None,embedding_port=None,embedding_space_sha256=None,dimension=1024):
    """Opt-in production construction: no URL/env/model client and no implicit collection creation."""
    if client is None or embedding_port is None or embedding_space_sha256 is None:return None
    return PrivatePreferenceIndex(repository,client,embedding_port,
        embedding_space_sha256=embedding_space_sha256,dimension=dimension)

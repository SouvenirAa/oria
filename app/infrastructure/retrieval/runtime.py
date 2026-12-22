"""Published Qdrant spaces and exact PG model caches. No automatic background work."""
import asyncio
from datetime import datetime,timezone
import gzip
import hashlib
import json
import math
import threading
import httpx
import numpy as np
import sqlalchemy as sa
from qdrant_client import QdrantClient,models
from app.domain.read_contracts import ReadError
from app.infrastructure.db import schema as s
from app.infrastructure.knowledge.k5_providers import ProviderFailure,RERANK_PATH
from app.infrastructure.knowledge.k5_retrieval import validate_rerank
from app.infrastructure.retrieval.models import M4ModelClient,ROOT


def digest(value):return hashlib.sha256(value.encode()).hexdigest()


class RetrievalRuntime:
    def __init__(self,engine,settings,*,allow_calls=False,qdrant=None,governance=None):
        self.engine=engine;self.settings=settings;self.allow_calls=allow_calls
        self.governance=governance
        self.embedding=M4ModelClient(engine,settings=settings,allow_calls=allow_calls)
        self.reranker=M4ModelClient(engine,settings=settings,service='rerank',allow_calls=allow_calls)
        self.qdrant=qdrant or QdrantClient(url=settings.qdrant_url,timeout=10,check_compatibility=False,trust_env=False)
        self._queries=None;self._query_locks={}
        self._private_queries={}
        self._query_init_lock=threading.Lock()
        from app.infrastructure.retrieval.translation import ProtectedTranslation
        self.translator=ProtectedTranslation(engine,settings,allow_calls)

    async def close(self):
        await self.embedding.close();await self.reranker.close();self.qdrant.close()
        await self.translator.close()

    def validate_identity(self,publication):
        identity=publication['embedding_identity']
        if isinstance(identity,str):identity=json.loads(identity)
        expected={'model':self.settings.embedding_model,'endpoint':self.settings.embedding_base_url.rstrip('/'),'dimension':1024,
                  'encoding_protocol':'openai-compatible/plain-text-v1'}
        if any(identity.get(k)!=v for k,v in expected.items()) or identity.get('distance')!='cosine':
            raise ReadError('DATA_INCONSISTENCY','查询模型与已发布向量空间不同')
        return identity

    def old_query_cache(self):
        with self._query_init_lock:return self._load_old_query_cache()

    def _load_old_query_cache(self):
        if self._queries is not None:return self._queries
        base=ROOT/'data/knowledge/batches/k5-retrieval-evaluation-20261028'
        folder=base/'indexes/qwen3.7-text-embedding--77dd389bfca3'
        identity=json.loads((folder/'query-identity.json').read_text('utf-8'))
        self._queries={}
        if identity['model']!=self.settings.embedding_model or identity['endpoint']!=self.settings.embedding_base_url.rstrip('/'):
            return self._queries
        path=folder/'query-vectors.npy'
        if hashlib.sha256(path.read_bytes()).hexdigest()!=identity['vectors_sha256']:
            raise ReadError('DATA_INCONSISTENCY','缓存查询向量指纹不符')
        vectors=np.load(path,mmap_mode='r',allow_pickle=False)
        with gzip.open(base/'evaluation/retrieval-results.jsonl.gz','rt',encoding='utf-8') as stream:
            rows={r['query_id']:r for r in map(json.loads,stream)}
        for i,qid in enumerate(identity['query_ids']):self._queries[rows[qid]['query']]=vectors[i].tolist()
        return self._queries

    async def vector(self,query,publication):
        identity=self.validate_identity(publication)
        cached=await asyncio.to_thread(self.old_query_cache)
        if query in cached:return cached[query]
        from app.infrastructure.retrieval.governance import CURRENT,SERVICE_USER
        current=CURRENT.get();owner=current.user_id if current is not None else SERVICE_USER
        # Published historical queries stay read-only; new user queries never
        # enter that shared corpus, and model spaces cannot share one vector.
        key=(str(owner),digest(json.dumps(identity,sort_keys=True,default=str)),query)
        lock=self._query_locks.setdefault(digest(json.dumps(key)),asyncio.Lock())
        async with lock:
            if key in self._private_queries:return self._private_queries[key]
            try:vectors,_=await self.embedding.embed([query],self.settings.embedding_model,'query')
            except (ProviderFailure,httpx.HTTPError,TimeoutError) as error:
                raise ReadError('DEPENDENCY_UNAVAILABLE','查询向量暂不可用，保留词法检索') from error
            self._private_queries[key]=vectors[0];return vectors[0]

    async def dense(self,query,publication,allowed_ids,limit):
        vector=await self.vector(query,publication)
        if len(vector)!=1024 or not all(math.isfinite(x) for x in vector):raise ValueError('Invalid query vector')
        # Bound every filter request; each partition uses the same PG-qualified set.
        partitions=[allowed_ids[i:i+1000] for i in range(0,len(allowed_ids),1000)]
        semaphore=asyncio.Semaphore(4)
        async def search(ids):
            f=models.Filter(must=[models.HasIdCondition(has_id=ids),models.FieldCondition(key='publication_id',match=models.MatchValue(value=str(publication['id'])))])
            async with semaphore:
                async def invoke():
                    return await asyncio.to_thread(self.qdrant.query_points,collection_name=publication['vector_collection'],query=vector,query_filter=f,limit=limit,with_payload=False)
                if self.governance is None:result=await invoke()
                else:result=await self.governance.invoke_read(profile=digest(self.settings.qdrant_url),operation='query_points',
                    resource=publication['vector_collection'],request={'query':digest(query),'allowed_ids':ids,'limit':limit,
                    'publication_id':str(publication['id'])},invoke=invoke)
                return [(str(p.id),float(p.score)) for p in result.points]
        try:parts=await asyncio.gather(*(search(p) for p in partitions))
        except Exception as error:
            raise ReadError('DEPENDENCY_UNAVAILABLE','向量索引暂不可用') from error
        return sorted([x for p in parts for x in p],key=lambda x:(-x[1],x[0]))[:limit]

    async def search(self,query,allowed_ids,limit,identity):
        publication=identity.get('product_publication')
        if not publication or publication['state']!='active':raise ReadError('DEPENDENCY_UNAVAILABLE','商品向量未发布')
        if publication['corpus_manifest_sha256']!=identity['corpus_sha256'] or publication['template_version']!=identity['template_version']:
            raise ReadError('DATA_INCONSISTENCY','商品索引已落后于目录')
        return await self.dense(query,publication,allowed_ids,limit)

    async def translate(self,query,publication):
        # A disabled translation model does not authorize new calls; approved exact caches can be reused.
        table=s.knowledge_tables['query_translation_cache'];release=s.knowledge_tables['dictionary_releases']
        async with self.engine.connect() as c:
            stmt=sa.select(table).join(release,release.c.id==table.c.dictionary_release_id).where(table.c.owner_scope=='public',table.c.visibility=='public',
                table.c.resolved_query_sha256==digest(query),table.c.validation_status=='validated',release.c.status=='published',
                release.c.manifest_sha256==publication['alias_release_sha256'],sa.or_(table.c.expires_at.is_(None),table.c.expires_at>datetime.now(timezone.utc)))
            rows=(await c.execute(stmt)).mappings().all()
        profile={'model':self.settings.query_translation_model,'endpoint':self.settings.query_translation_base_url,'thinking':'disabled',
            'temperature':self.settings.query_translation_temperature,'max_output_tokens':self.settings.query_translation_max_output_tokens}
        current_identity=digest(json.dumps(profile,sort_keys=True))
        valid=[]
        for row in rows:
            report=row['validation_report'];m4=report.get('m4_approval',{})
            legacy=report.get('cache_identity',{}).get('model_identity',{})
            identity_matches=(row.get('translation_identity_sha256')==current_identity and m4.get('accepted') is True and m4.get('structural',{}).get('query')==query)
            if report.get('k5_approval') and legacy:
                identity_matches=all(legacy.get(k)==v for k,v in {'model':profile['model'],'base_url':profile['endpoint'],'thinking':profile['thinking'],
                    'temperature':profile['temperature'],'max_output_tokens':profile['max_output_tokens']}.items())
            if identity_matches and digest(row['translated_query'])==row['translated_sha256']:valid.append(row)
        outputs={r['translated_query'] for r in valid}
        if outputs:return next(iter(outputs)) if len(outputs)==1 else None
        try:return await self.translator.translate(query,publication)
        except (ProviderFailure,httpx.HTTPError,TimeoutError) as error:raise ReadError('DEPENDENCY_UNAVAILABLE','查询翻译暂不可用') from error

    async def rerank(self,query,candidates,publication):
        active=self.settings.for_active_rerank()
        base=active.rerank_base_url.rstrip('/')
        if active.rerank_provider=='siliconflow':endpoint=base+'/rerank'
        else:
            if self.reranker.protocol.startswith('openai-compatible'):base=str(httpx.URL(base).copy_with(path='/api/v1/services')).rstrip('/')
            endpoint=base+RERANK_PATH
        model_identity=digest(json.dumps({'url':endpoint,'model':active.rerank_model},sort_keys=True))
        expected=[{'id':str(r['id']),'content_sha256':r['content_sha256']} for r in candidates]
        table=s.knowledge_tables['rerank_result_cache'];now=datetime.now(timezone.utc)
        async with self.engine.connect() as c:
            rows=(await c.execute(sa.select(table).where(table.c.query_sha256==digest(query),table.c.owner_scope=='public',table.c.status=='succeeded',
                table.c.rerank_identity_sha256==model_identity,sa.or_(table.c.expires_at.is_(None),table.c.expires_at>now)))).mappings().all()
        fingerprint=digest(json.dumps(publication,sort_keys=True,default=str))
        for row in rows:
            order=[{'id':str(x['id']),'content_sha256':x['content_sha256']} for x in row['ordered_candidates']]
            # Legacy public cache only belongs to its immutable original K6 publication.
            if order==expected and (row['publication_fingerprint']==fingerprint or str(publication['id'])=='bae57352-a700-5448-b255-3dcce26c0ec3'):
                p=(ROOT/row['raw_response_uri']).resolve()
                if not p.is_relative_to(ROOT/'data') or not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=row['raw_response_sha256']:continue
                return validate_rerank([r['id'] for r in candidates],row['scores'])
        # Refuse oversize; do not silently chop off conditions or table footnotes.
        if (sum(len(r['content'].encode()) for r in candidates)+len(query.encode())>120000 or
            any(len(r['content'].encode())+len(query.encode())+64>8192 for r in candidates)):
            raise ValueError('rerank_oversize')
        try:
            result,_=await self.reranker.rerank(query,[r['content'] for r in candidates])
        except (ProviderFailure,httpx.HTTPError,TimeoutError) as error:raise ReadError('DEPENDENCY_UNAVAILABLE','精排暂不可用') from error
        raw=result.get('results') or result.get('output',{}).get('results')
        ranking=validate_rerank([r['id'] for r in candidates],raw)
        if len(ranking)!=len(candidates):raise ValueError('Incomplete rerank response')
        # Anonymous traffic is not approval to publish its question. New online
        # responses remain in the account/service-partitioned model cache; only
        # the explicit offline publication path writes the public PG corpus.
        return ranking

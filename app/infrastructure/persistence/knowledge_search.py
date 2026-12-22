"""Published public knowledge snapshots; live PG admission outranks index payloads."""
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import gzip
import hashlib
import json
from collections import defaultdict
import heapq
import sqlalchemy as sa
from uuid import UUID

from app.domain.read_contracts import ReadError
from app.infrastructure.db import schema as s
from app.infrastructure.knowledge.k5_retrieval import BM25Index
from app.infrastructure.persistence.catalog_reads import PublishedDictionary

ROOT = Path(__file__).resolve().parents[3]


def sha(value): return hashlib.sha256(value).hexdigest()


def admitted(row, now=None):
    now=now or datetime.now(timezone.utc);ev=row['evidence'];doc=row['document']
    return (row['eligible_for_online'] and doc['status'] in {'verified','published'}
        and doc['body_status']=='body_present' and ev['visibility']=='public' and ev['user_id'] is None
        and ev['status']=='verified' and (not ev.get('valid_from') or ev['valid_from']<=now)
        and (not ev.get('valid_to') or ev['valid_to']>now)
        and sha(row['content'].encode())==row['content_sha256']
        and sha(row['embedding_text'].encode())==row['embedding_text_sha256'])


class PostgresKnowledgeSearch:
    def __init__(self, engine, root=ROOT):
        self.engine=engine;self.root=Path(root).resolve();self.dictionary=PublishedDictionary(self.root)
        self._indexes={}

    def artifact(self, key):
        path=(self.root/key).resolve()
        if not path.is_relative_to(self.root/'data') or not path.is_file():
            raise ReadError('DATA_INCONSISTENCY','知识发布工件不可读取')
        return path

    async def rows(self, conn, ids=None):
        chunks=s.knowledge_tables['knowledge_chunks'];docs=s.knowledge_tables['knowledge_documents'];ev=s.knowledge_tables['evidence_records']
        q=sa.select(chunks,sa.func.to_jsonb(docs.table_valued()).label('_document'),sa.func.to_jsonb(ev.table_valued()).label('_evidence')).join(docs,docs.c.id==chunks.c.document_id).join(ev,ev.c.id==docs.c.evidence_id)
        if ids is not None:q=q.where(chunks.c.id.in_(ids))
        result=[]
        for r in (await conn.execute(q)).mappings():
            row=dict(r);row['id']=str(row['id']);row['document']=row.pop('_document');row['evidence']=row.pop('_evidence')
            # JSON timestamps are converted explicitly; compare aware UTC timestamps.
            for k in ('valid_from','valid_to'):
                if row['evidence'].get(k):row['evidence'][k]=datetime.fromisoformat(row['evidence'][k])
            result.append(row)
        # Latest reviewed chunk scope is narrower than a document scope. Never
        # modify encoded text or invalidate model-input caches for this payload.
        if result:
            scopes=(await conn.execute(sa.text('''
                SELECT DISTINCT ON (chunk_id,domain_key) chunk_id,domain_key,scope_status
                FROM chunk_domain_scopes WHERE chunk_id=ANY(:ids)
                ORDER BY chunk_id,domain_key,created_at DESC,id DESC
            '''),{'ids':[UUID(r['id']) for r in result]})).mappings().all()
            by_chunk=defaultdict(list)
            for item in scopes:by_chunk[str(item['chunk_id'])].append(dict(item))
            docscopes=(await conn.execute(sa.text('''
                SELECT DISTINCT ON (document_id,domain_key) document_id,domain_key,scope_status
                FROM document_domain_scopes WHERE document_id=ANY(:ids)
                ORDER BY document_id,domain_key,created_at DESC,id DESC
            '''),{'ids':list({r['document_id'] for r in result})})).mappings().all()
            by_doc=defaultdict(list)
            for item in docscopes:by_doc[str(item['document_id'])].append(dict(item))
            for row in result:
                values=by_chunk.get(row['id'],by_doc.get(str(row['document_id'])))
                if values is not None:row['domain_scopes']=values
        return result

    async def active_publication(self,conn):
        p=s.knowledge_tables['index_publications']
        publications=(await conn.execute(sa.select(p).where(
            p.c.index_kind=='knowledge',p.c.scope=='public',p.c.state=='active'))).mappings().all()
        if len(publications)!=1:raise ReadError('DEPENDENCY_UNAVAILABLE','公开知识索引尚未就绪')
        return dict(publications[0])

    def source_valid(self,row):
        try:
            path=self.artifact(row['evidence']['content_ref'])
            return bool(row['locator']) and sha(path.read_bytes())==row['evidence']['content_sha256']
        except (OSError,ReadError):return False

    async def read_citation(self,chunk_id):
        """Recheck an exact citation without loading retrieval artifacts."""
        async with self.engine.connect() as raw:
            conn=await raw.execution_options(isolation_level='REPEATABLE READ')
            async with conn.begin():
                await conn.execute(sa.text('SET TRANSACTION READ ONLY'))
                await self.active_publication(conn)
                rows=await self.rows(conn,[chunk_id])
        if rows and admitted(rows[0]) and self.source_valid(rows[0]):
            return rows[0]
        return None

    @asynccontextmanager
    async def snapshot(self):
        async with self.engine.connect() as raw:
            conn=await raw.execution_options(isolation_level='REPEATABLE READ')
            async with conn.begin():
                await conn.execute(sa.text('SET TRANSACTION READ ONLY'))
                publication=await self.active_publication(conn);publication['id']=str(publication['id'])
                if publication['embedding_dimension']!=1024 or publication['embedding_model']!='qwen3.7-text-embedding':
                    raise ReadError('DATA_INCONSISTENCY','知识向量空间不匹配')
                policies=s.knowledge_tables['policy_versions'];policyrow=(await conn.execute(sa.select(policies).where(policies.c.version==publication['rrf_policy_version'],policies.c.state.in_(['active','validated'])))).mappings().one()
                rawpolicy=self.artifact(policyrow['content_ref']).read_bytes()
                if sha(rawpolicy)!=policyrow['content_sha256']:raise ReadError('DATA_INCONSISTENCY','知识检索策略指纹不一致')
                policy=json.loads(rawpolicy)
                release=s.knowledge_tables['dictionary_releases'];dictionary=(await conn.execute(sa.select(release).where(release.c.manifest_sha256==publication['alias_release_sha256'],release.c.status=='published'))).mappings().one()
                entries=self.dictionary.entries(dictionary);terms=[]
                termtable=s.knowledge_tables['search_terminology']
                for row in (await conn.execute(sa.select(termtable).where(termtable.c.status=='approved'))).mappings():
                    if self.dictionary.contains(entries,'search_terminology',row):terms.append(row['term_text'])
                rows=await self.rows(conn)
        indexpath=self.artifact(publication['sparse_artifact_key']);blob=indexpath.read_bytes()
        identity=sha(json.dumps(publication,sort_keys=True,default=str).encode()+rawpolicy+blob)
        if identity not in self._indexes:
            data=json.loads(gzip.decompress(blob));index=BM25Index.__new__(BM25Index)
            if data['format']!='oria-bm25-postings-v1' or data['tokenizer_identity']['version']!=publication['tokenizer_version']:
                raise ReadError('DATA_INCONSISTENCY','词法索引合同不一致')
            for key in ('k1','b','ids','canonical','lengths','postings','average_length','idf','norm'):setattr(index,key,data[key])
            index.identity=data['tokenizer_identity'];index.terms=tuple(index.identity['terms']);self._indexes={identity:index}
        index=self._indexes[identity]
        published_keys=set(index.ids)
        snapshot=KnowledgeSnapshot(self,publication,[r for r in rows if r['chunk_key'] in published_keys],index,policy,identity,terms)
        snapshot.alias_entries=entries
        yield snapshot


class KnowledgeSnapshot:
    def __init__(self,repository,publication,chunks,index,policy,identity,terms):
        self.repository=repository;self.publication=publication;self.chunks=chunks;self.index=index;self.policy=policy;self.identity=identity;self.terms=terms
        self._legacy={r['chunk_key']:r['id'] for r in chunks}

    async def query_variants(self,query):
        from app.infrastructure.retrieval.aliases import load_alias_policy
        async with self.repository.engine.connect() as c:
            policy=await load_alias_policy(c,self.repository.dictionary,self.alias_entries,query)
        return policy.expand(query,limit=8)['lexical_queries']

    def lexical(self,query,allowed_ids,limit=100):
        # Rank within qualified scope before Top-K, preserving frozen global IDF.
        from app.infrastructure.knowledge.k5_retrieval import tokenize
        index=self.index;scores=defaultdict(float)
        for token in set(tokenize(query,index.terms)):
            for pos,frequency in index.postings.get(token,()):
                key=index.ids[pos]
                if self._legacy.get(key) in allowed_ids:
                    scores[pos]+=index.idf[token]*frequency*(index.k1+1)/(frequency+index.norm[pos])
        best={}
        for pos,score in scores.items():
            key=index.ids[pos];canonical=index.canonical.get(key,key)
            value=(key,score)
            if canonical not in best or (-score,key)<(-best[canonical][1],best[canonical][0]):best[canonical]=value
        return [(self._legacy[key],score) for key,score in heapq.nsmallest(limit,best.values(),key=lambda x:(-x[1],x[0]))]

    async def recheck(self,ids):
        from uuid import UUID
        async with self.repository.engine.connect() as conn:
            p=s.knowledge_tables['index_publications']
            current=(await conn.execute(sa.select(p.c.state).where(p.c.id==UUID(self.publication['id'])))).scalar_one_or_none()
            if current!='active':raise ReadError('PUBLICATION_CHANGED','知识版本已更新，请重新检索')
            rows=await self.repository.rows(conn,[UUID(i) for i in ids])
            return {r['id']:r for r in rows if admitted(r)}

    def source_valid(self,row):
        return self.repository.source_valid(row)

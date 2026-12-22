"""Bounded public knowledge retrieval, never an approval of hardware facts."""
import asyncio
import math
from app.domain.read_contracts import ReadError
from app.infrastructure.knowledge.k5_retrieval import merge_lexical, weighted_rrf, validate_rerank
from app.infrastructure.persistence.knowledge_search import admitted


def domain_matches(row,domain_key):
    """Explicit reviewed scopes outrank the frozen legacy PC publication.

    An empty scope on an old PC chunk is never proof of applicability to a new
    domain. Generality alone does not upgrade a product-specific fact.
    """
    if domain_key not in {'pc_tower','headphones','speakers','monitor','keyboard_custom','general_digital'}:
        return False
    scopes=row.get('domain_scopes')
    if scopes is not None:
        return any(s['domain_key']==domain_key and s['scope_status']=='confirmed' for s in scopes)
    applicability=row['document'].get('applicability',{})
    declared=applicability.get('applicable_domains')
    if declared is not None:
        return applicability.get('scope_status')=='confirmed' and domain_key in declared
    return domain_key=='pc_tower'


def scope_matches(row,product_ids,document_ids,language,scope,domain_key='pc_tower'):
    if not domain_matches(row,domain_key):return False
    if document_ids and str(row['document_id']) not in {str(i) for i in document_ids}:return False
    if language and row['language_tag']!=language:return False
    applicability=row['document']['applicability']
    declared=applicability.get('product_ids') or []
    if product_ids and declared and not {str(i) for i in product_ids}&{str(i) for i in declared}:return False
    return all(applicability.get(k) is None or applicability[k]==v for k,v in scope.items())


def clean_ranking(rows,allowed):
    result=[];seen=set()
    for cid,score in rows:
        cid=str(cid)
        if cid not in allowed or cid in seen or isinstance(score,bool) or not isinstance(score,(int,float)) or not math.isfinite(score):
            raise ValueError('Invalid candidate closure')
        result.append((cid,float(score)));seen.add(cid)
    return result


class KnowledgeSearchService:
    def __init__(self,repository,dense=None,translate=None,rerank=None,hybrid=True,rerank_budget_seconds=3):
        self.repository=repository;self.dense=dense;self.translate=translate;self.rerank=rerank
        self.hybrid=hybrid;self.rerank_budget_seconds=rerank_budget_seconds

    async def search(self,query,*,limit=8,product_ids=(),document_ids=(),language=None,scope=None,domain_key='pc_tower'):
        if not isinstance(query,str) or not query.strip() or len(query)>32000 or type(limit) is not int or not 1<=limit<=20:
            raise ReadError('INVALID_ARGUMENT','检索问题或候选上限无效')
        scope=scope or {};degraded=[]
        async with self.repository.snapshot() as snapshot:
            rows={r['id']:r for r in snapshot.chunks if admitted(r) and scope_matches(r,product_ids,document_ids,language,scope,domain_key)}
            allowed=set(rows);publication=snapshot.publication;policy=snapshot.policy
            if not allowed:return {'items':[],'citations':[],'status':'not_found','degraded':[],'publication_id':publication['id']}
            dense=[];lexical=[]
            if self.dense:
                try:dense=clean_ranking(await self.dense(query,publication,sorted(allowed),100),allowed)
                except (ValueError,TimeoutError,OSError,ReadError):degraded.append('dense_unavailable')
            else:degraded.append('dense_unavailable')
            if self.hybrid or not dense:
                variants=[query]
                if hasattr(snapshot,'query_variants'):variants=await snapshot.query_variants(query)
                if self.translate:
                    try:
                        translated=await self.translate(query,publication)
                        if translated and translated!=query:variants.append(translated)
                    except (ValueError,TimeoutError,OSError,ReadError):degraded.append('translation_unavailable')
                try:lexical=merge_lexical([snapshot.lexical(v,allowed,100) for v in variants],100)
                except (ValueError,OSError,ReadError):degraded.append('lexical_unavailable')
            if not dense and not lexical and ('dense_unavailable' in degraded or 'lexical_unavailable' in degraded):
                raise ReadError('DEPENDENCY_UNAVAILABLE','知识检索暂不可用，不能据此判断没有资料')
            ranked=weighted_rrf(dense,lexical,100,k=policy['rrf_k'],dense_weight=policy['dense_weight'],lexical_weight=policy['lexical_weight']) if self.hybrid else dense or lexical
            recall_strategy='hybrid' if self.hybrid else 'dense' if dense else 'lexical_fallback'
            if self.rerank and ranked:
                candidates=[dict(id=cid,content=rows[cid]['embedding_text'],content_sha256=rows[cid]['embedding_text_sha256']) for cid,_ in ranked[:40]]
                try:
                    result=await asyncio.wait_for(self.rerank(query,candidates,publication),timeout=self.rerank_budget_seconds)
                    reranked=validate_rerank([c['id'] for c in candidates],[{'id':cid,'score':score} for cid,score in result])
                    reranked_ids={cid for cid,_ in reranked};ranked=reranked+[(cid,score) for cid,score in ranked if cid not in reranked_ids]
                except (ValueError,TimeoutError,OSError,ReadError):degraded.append('rerank_unavailable')
            elif ranked:degraded.append('rerank_unavailable')
            current=await snapshot.recheck([cid for cid,_ in ranked])
            selected=[];citations=[]
            for cid,score in ranked:
                row=current.get(cid)
                if row is None or row['content_sha256']!=rows[cid]['content_sha256'] or not scope_matches(row,product_ids,document_ids,language,scope):continue
                if not snapshot.source_valid(row):degraded.append('citation_source_unavailable');continue
                doc=row['document'];ev=row['evidence'];selected.append({'id':cid,'score':score,'content':row['content'],'language_tag':row['language_tag'],'conditions':row['conditions'],'usage_constraints':row['usage_constraints'],'scope_match':'declared' if doc['applicability'].get('product_ids') else 'unconfirmed'})
                if len(citations)<8:citations.append({'original_chunk_id':cid,'document_key':doc['document_key'],'document_version':doc['version'],'source_url':ev['source_url'],'source_title':doc['title'],'source_language':row['language_tag'],'source_regions':row['source_regions'],'locator':row['locator'],'quoted_original':row['content'],'content_ref':ev['content_ref'],'content_sha256':ev['content_sha256'],'applicability':doc['applicability'],'eligible_for_rule_use':False})
                if len(selected)>=limit:break
            return {'items':selected,'citations':citations,'status':'retrieved' if selected else 'not_found','recall_strategy':recall_strategy,'degraded':sorted(set(degraded)),'publication_id':publication['id'],'retrieval_identity':snapshot.identity,'query_policy_version':publication['query_policy_version'],'rrf_policy_version':publication['rrf_policy_version'],'rerank_policy_version':publication['rerank_policy_version'],'eligible_for_rule_use':False}

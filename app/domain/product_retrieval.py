"""M4 product relevance, kept separate from compatibility and performance."""
import hashlib
import json
import math
import httpx
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field
from app.domain.state_contracts import Input, Category, Money
from app.domain.read_contracts import ReadError
from app.infrastructure.knowledge.k5_retrieval import BM25Index, merge_lexical, weighted_rrf

TEMPLATE_VERSION = 'm4-product-stable-v1'
RETRIEVAL_POLICY = 'm4-product-rrf-60-half-v1'


class ProductFilters(Input):
    category: Category | None = None
    manufacturer_id: UUID | None = None
    max_price_minor: Money | None = None
    socket: str | None = Field(default=None, max_length=80)
    memory_type: str | None = Field(default=None, max_length=80)
    minimum_capacity_gb: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    candidate_tier: Literal['verified','policy_reference','conditional_reference'] = 'conditional_reference'


class ProductSearchRequest(Input):
    query: str = Field(default='', max_length=2000)
    query_mode: Literal['auto','exact','semantic','structured'] = 'auto'
    identity_scheme: Literal['mpn','opendb','ean','upc','gtin'] | None = None
    filters: ProductFilters = Field(default_factory=ProductFilters)
    limit: int = Field(default=20, strict=True, ge=1, le=100)


def render_product_text(product, specs, aliases=()):
    """Stable facts only: never embed dynamic price, score, image or stock."""
    lines = []
    for label, value in [('category',product.get('category')),('brand',product.get('manufacturer_name')),
                         ('name',product.get('name')),('model',product.get('model')),
                         ('series',product.get('series')),('variant',product.get('variant'))]:
        if value is not None: lines.append(f'{label}: {value}')
    for key in ('chipset','vram_gb','memory_type','ram_type','form_factor','total_capacity_gb',
                'module_count','module_capacity_gb','capacity_gb','interface','sockets','profiles',
                'wireless_networking','flow_direction','lighting','modular'):
        if specs.get(key) is not None:
            lines.append(f'{key}: {json.dumps(specs[key], ensure_ascii=False, default=str)}')
    if aliases: lines.append('approved_aliases: ' + ' | '.join(sorted(set(aliases))))
    return '\n'.join(lines)


def corpus_identity(rows):
    values = [(str(r['id']), r.get('spec_revision'), render_product_text(r,r.get('specs',{}),r.get('aliases',()))) for r in rows]
    return hashlib.sha256(json.dumps(sorted(values),ensure_ascii=False).encode()).hexdigest()


def diversify(ranked, rows, limit):
    """Reserve alternative GPU chips/platforms, retaining original route trace."""
    by_id = {str(r['id']):r for r in rows}
    first, rest, seen = [], [], set()
    for item in ranked:
        row = by_id[item[0]]; spec=row.get('specs',{})
        family = (row['category'], spec.get('chipset'), str(spec.get('vram_gb'))) if row['category']=='GPU' else (
            row['category'],spec.get('socket')) if row['category'] in {'CPU','Motherboard'} else (str(row['id']),)
        # Unknown chip identity must not merge all unknown products into a single family.
        if row['category']=='GPU' and not spec.get('chipset'): family=(str(row['id']),)
        if family not in seen: first.append(item);seen.add(family)
        else: rest.append(item)
    return (first+rest)[:limit]


class ProductSearchService:
    def __init__(self, repository, dense=None, *, hybrid_enabled=True):
        self.repository,self.dense,self.hybrid_enabled=repository,dense,hybrid_enabled
        self._indexes={}

    async def search(self, request, *, preference_snapshot=None):
        async with self.repository.snapshot() as session:
            rows = await session.scope(request.filters)
            if preference_snapshot is not None:
                from app.domain.preference_consumption import qualify_preference_rows
                rows = qualify_preference_rows(rows, preference_snapshot)
            by_id = {str(r['id']):r for r in rows}
            scope_ids=set(by_id)
            exact = await session.exact(request.query,request.identity_scheme)
            force = request.query_mode=='exact' or request.identity_scheme is not None
            try: UUID(request.query.strip());force=True
            except ValueError: pass
            if request.query_mode not in {'semantic','structured'} and (force or exact['candidates']):
                selected=[r for r in exact['candidates'] if str(r['id']) in scope_ids]
                # Ambiguity is decided before limiting, never silently choose Top1.
                return {'route':'exact','status':'ambiguous' if len(selected)>1 else 'resolved' if selected else 'not_found',
                    'candidates':[by_id[str(r['id'])] for r in selected], 'similarity_used':False,
                    'required_disambiguation': exact.get('required_disambiguation',[]) if len(selected)>1 else [],
                    'snapshot':session.identity,'policy_version':RETRIEVAL_POLICY,'degraded':[]}
            if request.query_mode=='structured' or not request.query.strip():
                return {'route':'structured','status':'ok','candidates':rows[:request.limit],
                    'snapshot':session.identity,'policy_version':RETRIEVAL_POLICY,'degraded':[]}
            corpus=await session.corpus()
            identity=corpus_identity(corpus)
            lexical=[];dense=[];degraded=[]
            index=None
            variants=await session.query_variants(request.query,request.filters.category) if hasattr(session,'query_variants') else [request.query]
            def lexical_ranking():
                return merge_lexical([[hit for hit in index.search(q,len(corpus)) if hit[0] in scope_ids][:100] for q in variants],100)
            try:
                if identity not in self._indexes:
                    self._indexes={identity:BM25Index([{'chunk_id':str(r['id']), 'embedding_text':render_product_text(r,r.get('specs',{}),r.get('aliases',()))} for r in corpus])}
                index=self._indexes[identity]
            except (ValueError,OSError):degraded.append('lexical_unavailable')
            # BM25 global corpus stats are stable. Scope filtering happens before Top100.
            if self.hybrid_enabled and index is not None:
                try:lexical=lexical_ranking()
                except (ValueError,OSError):degraded.append('lexical_unavailable');index=None
            if self.dense is not None and scope_ids:
                try:
                    raw=await self.dense.search(request.query,sorted(scope_ids),limit=100,identity={**session.identity,'corpus_sha256':identity,'template_version':TEMPLATE_VERSION})
                    seen=set()
                    for key,score in raw:
                        key=str(key)
                        if key not in scope_ids or key in seen or isinstance(score,bool) or not math.isfinite(float(score)):
                            raise ValueError('Dense candidate outside scope or invalid score')
                        seen.add(key);dense.append((key,float(score)))
                except (OSError,TimeoutError,ValueError,ReadError,httpx.HTTPError):
                    degraded.append('dense_unavailable');dense=[]
            else: degraded.append('dense_unavailable')
            if not dense and index is not None:
                # A disabled hybrid branch still has an explicit lexical failure fallback.
                try:lexical=lexical_ranking()
                except (ValueError,OSError):degraded.append('lexical_unavailable');index=None
            if self.hybrid_enabled and dense:
                ranked=weighted_rrf(dense,lexical,limit=200)
                route='hybrid'
            elif dense:ranked=dense;route='dense'
            else:ranked=lexical;route='lexical_fallback'
            if not dense and index is None:
                raise ReadError('DEPENDENCY_UNAVAILABLE','商品检索通道暂不可用；不能据此判断没有商品')
            selected=diversify(ranked,rows,request.limit)
            dense_ranks={k:i for i,(k,_) in enumerate(dense,1)};lex_ranks={k:i for i,(k,_) in enumerate(lexical,1)}
            candidates=[{**by_id[key], 'relevance':{'score':score,'dense_rank':dense_ranks.get(key),'lexical_rank':lex_ranks.get(key)}} for key,score in selected]
            return {'route':route,'status':'ok','candidates':candidates,'policy_version':RETRIEVAL_POLICY,
                    'snapshot':session.identity,'corpus_sha256':identity,'degraded':degraded,
                    'scope_count':len(scope_ids),'similarity_used':bool(dense)}

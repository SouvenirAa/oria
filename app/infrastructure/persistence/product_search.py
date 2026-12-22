"""M4 snapshot-consistent PG scope and exact identity; never writes catalog facts."""
from collections import defaultdict
import sqlalchemy as sa
from contextlib import asynccontextmanager

from app.infrastructure.db import schema as s
from app.infrastructure.persistence.catalog_reads import PostgresCatalogReads, product_statement


def scope_statement(filters):
    p=s.products;stmt=product_statement().where(p.c.status=='catalogued')
    if filters.category:stmt=stmt.where(p.c.category==filters.category)
    if filters.manufacturer_id:stmt=stmt.where(p.c.manufacturer_id==filters.manufacturer_id)
    expressions=[];joins=set()
    def known_or_unknown(expression, unknown):
        return sa.or_(expression,unknown) if filters.candidate_tier=='conditional_reference' else expression
    if filters.max_price_minor is not None:
        expressions.append(known_or_unknown(p.c.default_price_minor<=filters.max_price_minor,p.c.default_price_minor.is_(None)))
    if filters.socket is not None:
        joins|={'CPU','Motherboard'}
        column=sa.case((p.c.category=='CPU',s.cpu_specs.c.socket),(p.c.category=='Motherboard',s.motherboard_specs.c.socket))
        expressions.append(p.c.category.in_(['CPU','Motherboard']))
        expressions.append(known_or_unknown(sa.func.lower(column)==filters.socket.casefold(),column.is_(None)))
    if filters.memory_type is not None:
        joins|={'CPU','Motherboard','RAM','GPU'}
        scalar=sa.case((p.c.category=='Motherboard',s.motherboard_specs.c.ram_type),(p.c.category=='RAM',s.ram_specs.c.ram_type),(p.c.category=='GPU',s.gpu_specs.c.memory_type))
        cpu=sa.and_(p.c.category=='CPU',s.cpu_specs.c.memory_types.any(filters.memory_type.upper()))
        other=sa.and_(p.c.category.in_(['Motherboard','RAM','GPU']),sa.func.lower(scalar)==filters.memory_type.casefold())
        unknown=sa.or_(sa.and_(p.c.category=='CPU',s.cpu_specs.c.memory_types.is_(None)),sa.and_(p.c.category.in_(['Motherboard','RAM','GPU']),scalar.is_(None)))
        expressions.append(known_or_unknown(sa.or_(cpu,other),unknown))
    if filters.minimum_capacity_gb is not None:
        joins|={'RAM','GPU','Storage'}
        cap=sa.case((p.c.category=='RAM',s.ram_specs.c.total_capacity_gb),(p.c.category=='GPU',s.gpu_specs.c.vram_gb),(p.c.category=='Storage',s.storage_specs.c.capacity_gb))
        expressions.append(p.c.category.in_(['RAM','GPU','Storage']))
        expressions.append(known_or_unknown(cap>=filters.minimum_capacity_gb,cap.is_(None)))
    for category in sorted(joins):
        t=s.SPEC_TABLES[category];stmt=stmt.outerjoin(t,t.c.product_id==p.c.id)
    return stmt.where(*expressions).order_by(p.c.id)


class PostgresProductSearch:
    def __init__(self, engine, *, demo_catalog=False):self.catalog=PostgresCatalogReads(engine,demo_catalog=demo_catalog)

    @asynccontextmanager
    async def snapshot(self):
        async with self.catalog.snapshot() as session:
            view=ProductSearchSession(session)
            pub=s.knowledge_tables['index_publications']
            rows=await session._rows(sa.select(pub).where(pub.c.index_kind=='product',pub.c.scope=='public',pub.c.state=='active'))
            view.identity['product_publication']=dict(rows[0]) if rows else None
            yield view


class ProductSearchSession:
    def __init__(self,catalog):
        self.catalog=catalog
        self.identity=dict(catalog.snapshot_info)
        self._corpus=None

    async def query_variants(self,query,category=None):
        if self.catalog.demo_catalog:return [query]
        from app.infrastructure.retrieval.aliases import load_alias_policy
        release,entries=await self.catalog._published_dictionary()
        policy=await load_alias_policy(self.catalog.connection,self.catalog.dictionary,entries,query)
        return policy.expand(query,limit=8,scope_key=category)['lexical_queries']

    async def _specs(self,rows):
        by_category=defaultdict(list)
        for row in rows:by_category[row['category']].append(row['id'])
        specs={}
        for category,ids in by_category.items():
            table=s.SPEC_TABLES[category]
            specs.update({r['product_id']:dict(r) for r in await self.catalog._rows(sa.select(table).where(table.c.product_id.in_(ids)))})
        return specs

    async def corpus(self):
        if self._corpus is None:
            rows=await self.catalog._rows(product_statement().where(s.products.c.status=='catalogued').order_by(s.products.c.id))
            specs=await self._specs(rows)
            aliases=defaultdict(list)
            if not self.catalog.demo_catalog:
                release,entries=await self.catalog._published_dictionary()
                table=s.knowledge_tables['product_aliases']
                for row in await self.catalog._rows(sa.select(table).where(table.c.status=='approved')):
                    if self.catalog.dictionary.contains(entries,'product_aliases',row):aliases[row['product_id']].append(row['alias_text'])
                self.identity['dictionary_release_id']=str(release['id'])
            self._corpus=[{**r,'specs':specs.get(r['id'],{}),'aliases':sorted(aliases[r['id']])} for r in rows]
        return self._corpus

    async def scope(self,filters):
        rows=await self.catalog._rows(scope_statement(filters));specs=await self._specs(rows)
        output=[]
        for row in rows:
            spec=specs.get(row['id'],{});missing=[]
            if filters.max_price_minor is not None and row['default_price_minor'] is None:missing.append('reference_price')
            if filters.socket is not None and spec.get('socket') is None:missing.append('socket')
            if filters.memory_type is not None and spec.get('memory_types' if row['category']=='CPU' else 'ram_type' if row['category'] in {'RAM','Motherboard'} else 'memory_type') is None:missing.append('memory_type')
            if filters.minimum_capacity_gb is not None:
                field={'RAM':'total_capacity_gb','GPU':'vram_gb','Storage':'capacity_gb'}.get(row['category'])
                if spec.get(field) is None:missing.append('capacity_gb')
            output.append({**row,'specs':spec,'tier_eligibility':'conditional_reference' if missing else 'verified',
                'missing_fields':missing,'qualification_scope':'search_constraints_only'})
        return output

    async def exact(self,query,scheme=None):
        if not query.strip() or len(query)>512:return {'candidates':[]}
        return await self.catalog.resolve(query,scheme=scheme)

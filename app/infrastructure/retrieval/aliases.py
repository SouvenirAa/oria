"""Three approved alias layers share a release; lexical hints never grant identity."""
import sqlalchemy as sa
from app.infrastructure.db import schema as s
from app.infrastructure.knowledge.k5_lexical_policy import ApprovedAliasPolicy


async def load_alias_policy(connection,dictionary,entries,query):
    from app.infrastructure.persistence.catalog_reads import normalized_alias
    groups=[]
    for name,table,target in [('manufacturer_aliases',s.manufacturer_aliases,'manufacturer_id'),
        ('product_aliases',s.knowledge_tables['product_aliases'],'product_id'),
        ('search_terminology',s.knowledge_tables['search_terminology'],'concept_id')]:
        rows=[]
        column=table.c.alias_key if name=='manufacturer_aliases' else table.c.normalized_alias if name=='product_aliases' else table.c.normalized_term
        matched=(await connection.execute(sa.select(table).where(table.c.status=='approved',sa.func.strpos(normalized_alias(query),column)>0))).mappings().all()
        target_ids={r[target] for r in matched}
        related=(await connection.execute(sa.select(table).where(table.c.status=='approved',table.c[target].in_(target_ids)))).mappings() if target_ids else ()
        for raw in related:
            if dictionary.contains(entries,name,raw):
                row=dict(raw);row['id']=str(row['id']);row[target]=str(row[target])
                if name=='manufacturer_aliases':row['alias_text']=row['alias']
                rows.append(row)
        groups.append(rows)
    return ApprovedAliasPolicy(*groups)

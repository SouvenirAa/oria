"""Revision 7 task, purchase-budget and result persistence. No I/O on import."""
import hashlib
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB

TABLE_NAMES = ('capability_publications','capability_entries','conversation_tasks','routing_decisions',
    'message_task_links','task_dependencies','budget_groups','budget_group_revisions','budget_allocations',
    'recommendation_results','selection_versions','selection_candidates','group_result_versions','group_result_items',
    'document_domain_scopes','chunk_domain_scopes')
IMMUTABLE = ('budget_group_revisions','budget_allocations','recommendation_results','selection_versions',
    'selection_candidates','group_result_versions','group_result_items','document_domain_scopes','chunk_domain_scopes')

def register(metadata):
    tables={}
    def col(n,t=sa.Text,null=False,default=None):return sa.Column(n,t,nullable=null,server_default=default)
    def uid(n,null=False):return col(n,UUID(as_uuid=True),null)
    def js(n):return col(n,JSONB,default=sa.text("'{}'::jsonb"))
    def stamp(n):return col(n,sa.DateTime(timezone=True),default=sa.func.now())
    def ck(sql,name):return sa.CheckConstraint(sql,name=name)
    def fk(cols,target,refs=None):
        cols=[cols] if isinstance(cols,str) else cols
        return sa.ForeignKeyConstraint(cols,[target+'.'+c for c in (refs or ['id'])],deferrable=True,initially='DEFERRED',ondelete='RESTRICT',use_alter=True)
    def money(n,null=False):return [col(n,sa.BigInteger,null),ck(f'{n} IS NULL OR {n} BETWEEN 0 AND 9007199254740991',n+'_safe')]
    def state(values,default):return [col('state',default=default),ck('state IN ('+','.join(repr(v) for v in values.split())+')','state_valid')]
    def scope():return [uid('user_id'),uid('conversation_id'),fk(['conversation_id','user_id'],'conversations',['id','user_id'])]
    def ref(n,target,null=False):return [uid(n,null),fk(n,target)]
    def ownref(n,target,null=False):return [uid(n,null),fk([n,'user_id','conversation_id'],target,['id','user_id','conversation_id'])]
    def table(n,*fields,scoped=True):
        t=sa.Table(n,metadata,uid('id'),stamp('created_at'),*(scope() if scoped else []),*fields,sa.PrimaryKeyConstraint('id'))
        if scoped:t.append_constraint(sa.UniqueConstraint('id','user_id','conversation_id'))
        for c in t.constraints:
            if isinstance(c,(sa.UniqueConstraint,sa.ForeignKeyConstraint)):
                key='_'.join(c.columns.keys())
                prefix='uq' if isinstance(c,sa.UniqueConstraint) else 'fk'
                name=f'{prefix}_mt_{n}_{key}'
                if prefix=='fk':name+='_'+c.elements[0].target_fullname.split('.')[0]
                c.name=name if len(name)<64 else name[:49]+'_'+hashlib.sha256(name.encode()).hexdigest()[:12]
        t.c.id.server_default=sa.DefaultClause(sa.text('gen_random_uuid()'))
        tables[n]=t
        return t
    table('capability_publications',col('release_key'),col('schema_version'),col('manifest_uri'),col('sha256',sa.String(64)),stamp('published_at'),*state('staging active retired','staging'),sa.UniqueConstraint('release_key'),scoped=False)
    table('capability_entries',*ref('publication_id','capability_publications'),col('capability'),col('domain_key'),col('status'),
        col('requirement_schema_ref'),col('result_schema_ref'),col('tool_policy_ref'),col('catalog_release_ref',null=True),col('knowledge_release_ref',null=True),col('rule_policy_ref',null=True),col('evaluation_report_ref',null=True),
        ck("status IN ('planned','read_only','recommendation_enabled','temporarily_unavailable')",'status_valid'),sa.UniqueConstraint('publication_id','capability','domain_key'),scoped=False)
    table('conversation_tasks',col('task_key'),col('title'),col('capability'),col('domain_key'),col('task_kind'),
        *ownref('requirement_id','requirements',True),*state('awaiting_scope ready running waiting_user completed unavailable archived','awaiting_scope'),
        col('version_number',sa.Integer,default='1'),*ownref('current_result_id','recommendation_results',True),*ownref('source_message_id','messages',True),stamp('updated_at'),
        sa.UniqueConstraint('conversation_id','task_key'),sa.UniqueConstraint('id','requirement_id'),ck('version_number>0','version_positive'),
        ck("capability IN ('pc_diy','single_device','keyboard_custom','unsupported')",'capability_valid'))
    table('routing_decisions',*ownref('source_message_id','messages'),col('router_version'),*ref('capability_publication_id','capability_publications'),col('input_fingerprint',sa.String(64)),
        *state('proposed applied clarification_required rejected','proposed'),js('proposal'),col('proposal_schema_version'),js('uncertainties'),
        sa.UniqueConstraint('source_message_id','router_version','input_fingerprint'))
    sa.Index('uq_mt_applied_message',tables['routing_decisions'].c.source_message_id,unique=True,postgresql_where=sa.text("state='applied'"))
    table('message_task_links',*ownref('message_id','messages'),*ownref('task_id','conversation_tasks'),*ownref('routing_decision_id','routing_decisions'),col('relation'),js('source_span'),
        ck("relation IN ('creates','revises','asks','compares','cancels','replies_to')",'relation_valid'),sa.UniqueConstraint('message_id','task_id','relation'))
    table('task_dependencies',*ownref('from_task_id','conversation_tasks'),*ownref('to_task_id','conversation_tasks'),col('dependency_kind'),col('policy_ref'),
        *ownref('source_message_id','messages'),js('dependency_payload'),*state('active superseded','active'),ck('from_task_id<>to_task_id','not_self'),
        ck("dependency_kind IN ('interface_compatibility','installation','order_requirement')",'kind_valid'),sa.UniqueConstraint('from_task_id','to_task_id','dependency_kind'))
    table('budget_groups',*ownref('current_revision_id','budget_group_revisions',True),*ownref('current_result_version_id','group_result_versions',True),*state('active archived','active'),stamp('updated_at'),col('version_number',sa.Integer,default='1'))
    table('budget_group_revisions',*ownref('budget_group_id','budget_groups'),col('revision_number',sa.Integer),*ref('supersedes_id','budget_group_revisions',True),*ownref('source_message_id','messages'),
        col('currency',sa.String(3),default='CNY'),*money('total_limit_minor'),*money('unallocated_minor'),col('pricing_mode',default='reference'),col('schema_version',default='purchase-budget-v1'),js('cost_scope'),col('allocation_policy_ref'),col('input_hash',sa.String(64)),
        sa.UniqueConstraint('budget_group_id','revision_number'),sa.UniqueConstraint('id','budget_group_id'),ck('revision_number>0','revision_positive'),ck("pricing_mode IN ('reference','current_purchase')",'pricing_valid'))
    table('budget_allocations',*ownref('budget_group_revision_id','budget_group_revisions'),*ownref('task_id','conversation_tasks'),*ref('requirement_revision_id','requirement_revisions',True),
        *money('limit_minor'),col('source_kind'),*ownref('source_message_id','messages',True),*money('min_required_minor',True),col('locked_by_user',sa.Boolean,default=sa.false()),col('explanation',default=''),
        sa.UniqueConstraint('budget_group_revision_id','task_id'),ck("source_kind IN ('explicit_user','approved_policy')",'source_valid'),ck('min_required_minor IS NULL OR min_required_minor<=limit_minor','minimum_valid'))
    table('selection_versions',*ownref('task_id','conversation_tasks'),*ref('requirement_revision_id','requirement_revisions'),col('version_number',sa.Integer),*ref('parent_version_id','selection_versions',True),
        *ref('operation_id','operations'),*ref('run_id','runs'),uid('selected_candidate_id',True),js('data_versions'),col('result_schema_version'),col('input_hash',sa.String(64)),
        sa.UniqueConstraint('task_id','version_number'),sa.UniqueConstraint('id','task_id'),ck('version_number>0','version_positive'))
    table('selection_candidates',*ownref('selection_version_id','selection_versions'),*ownref('task_id','conversation_tasks'),col('position',sa.SmallInteger),*ref('product_id','products'),col('purchase_quantity',sa.Integer),col('purchase_unit'),uid('price_selection_id',True),
        *money('unit_price_minor',True),*money('purchase_total_minor',True),js('fact_snapshot'),js('evidence_refs'),
        sa.UniqueConstraint('selection_version_id','position'),sa.UniqueConstraint('selection_version_id','id'),fk(['selection_version_id','task_id'],'selection_versions',['id','task_id']),ck('position>0 AND purchase_quantity>0','quantities_positive'))
    tables['selection_versions'].append_constraint(fk(['id','selected_candidate_id'],'selection_candidates',['selection_version_id','id']))
    table('recommendation_results',*ownref('task_id','conversation_tasks'),*ref('requirement_revision_id','requirement_revisions'),*ref('operation_id','operations'),*ref('run_id','runs'),
        *ownref('budget_group_revision_id','budget_group_revisions',True),col('result_key'),col('result_type'),*ref('build_version_id','build_versions',True),*ref('selection_version_id','selection_versions',True),
        col('title'),*money('purchase_total_minor',True),col('currency',sa.String(3),default='CNY'),col('pricing_mode'),col('completeness'),col('presentation_schema_version'),
        sa.UniqueConstraint('operation_id','result_key'),sa.UniqueConstraint('id','task_id'),
        ck("(result_type='pc_build' AND build_version_id IS NOT NULL AND selection_version_id IS NULL) OR (result_type='product_selection' AND selection_version_id IS NOT NULL AND build_version_id IS NULL)",'result_shape'),
        ck("completeness IN ('complete','partial')",'completeness_valid'))
    table('group_result_versions',*ownref('budget_group_id','budget_groups'),*ownref('budget_group_revision_id','budget_group_revisions'),col('version_number',sa.Integer),*ref('parent_version_id','group_result_versions',True),*ref('operation_id','operations'),
        col('currency',sa.String(3)),col('pricing_mode'),*money('known_purchase_total_minor'),*money('purchase_total_minor',True),col('completeness'),col('input_hash',sa.String(64)),
        sa.UniqueConstraint('budget_group_id','version_number'),sa.UniqueConstraint('id','budget_group_id'),ck('version_number>0','version_positive'),
        ck("(completeness='partial' AND purchase_total_minor IS NULL) OR (completeness='complete' AND purchase_total_minor IS NOT NULL)",'total_shape'))
    table('group_result_items',*ownref('group_result_version_id','group_result_versions'),*ownref('task_id','conversation_tasks'),uid('recommendation_result_id'),col('position',sa.SmallInteger),
        fk(['recommendation_result_id','task_id'],'recommendation_results',['id','task_id']),sa.UniqueConstraint('group_result_version_id','task_id'),sa.UniqueConstraint('group_result_version_id','position'),ck('position>0','position_positive'))
    for n,target,key in [('document_domain_scopes','knowledge_documents','document_id'),('chunk_domain_scopes','knowledge_chunks','chunk_id')]:
        table(n,*ref(key,target),col('domain_key'),col('scope_status'),*ref('evidence_record_id','evidence_records'),col('taxonomy_release_id'),col('scope_version'),
            ck("scope_status IN ('confirmed','partial','unresolved')",'scope_status_valid'),sa.UniqueConstraint(key,'domain_key','scope_version'),scoped=False)
    # Task-bound access is indexed independently of conversation focus.
    for n,t in tables.items():
        if 'conversation_id' in t.c:sa.Index('ix_mt_'+n+'_conversation',t.c.conversation_id,t.c.user_id)
    for n in ('budget_group_revisions','selection_versions','group_result_versions'):
        tables[n].append_column(col('creation_transaction_id',default=sa.text('pg_current_xact_id()::text')))
    for name,columns,target,refs in [
        ('conversation_tasks',['id','current_result_id'],'recommendation_results',['task_id','id']),
        ('budget_groups',['id','current_revision_id'],'budget_group_revisions',['budget_group_id','id']),
        ('budget_groups',['id','current_result_version_id'],'group_result_versions',['budget_group_id','id']),
        ('budget_group_revisions',['supersedes_id','budget_group_id'],'budget_group_revisions',['id','budget_group_id']),
        ('selection_versions',['parent_version_id','task_id'],'selection_versions',['id','task_id']),
        ('group_result_versions',['parent_version_id','budget_group_id'],'group_result_versions',['id','budget_group_id']),
        ('group_result_versions',['budget_group_revision_id','budget_group_id'],'budget_group_revisions',['id','budget_group_id'])]:
        constraint=fk(columns,target,refs)
        full='fk_mt_graph_'+name+'_'+'_'.join(columns)
        constraint.name=full if len(full)<64 else full[:49]+'_'+hashlib.sha256(full.encode()).hexdigest()[:12]
        tables[name].append_constraint(constraint)
    return tables

def extend(metadata):
    """Add task bindings without rewriting immutable legacy revisions/runs."""
    u=lambda n:sa.Column(n,UUID(as_uuid=True),nullable=True)
    for name in ('requirements','requirement_revisions','runs','operations','clarifications','builds'):
        t=metadata.tables[name]
        t.append_column(u('task_id'))
        t.append_column(u('budget_group_revision_id'))
        if name in ('requirements','requirement_revisions'):
            t.append_column(sa.Column('domain_key',sa.Text,nullable=False,server_default='pc_tower'))
        t.append_constraint(sa.ForeignKeyConstraint(['task_id','user_id'],['conversation_tasks.id','conversation_tasks.user_id'],name='fk_mt_'+name+'_task',deferrable=True,initially='DEFERRED',use_alter=True))
        t.append_constraint(sa.ForeignKeyConstraint(['budget_group_revision_id','user_id'],['budget_group_revisions.id','budget_group_revisions.user_id'],name='fk_mt_'+name+'_budget',deferrable=True,initially='DEFERRED',use_alter=True))
    for name in ('conversation_tasks','budget_group_revisions'):
        metadata.tables[name].append_constraint(sa.UniqueConstraint('id','user_id',name='uq_mt_'+name+'_owner'))
    t=metadata.tables['conversations'];t.append_column(u('focused_task_id'))
    t.append_column(sa.Column('focus_version',sa.Integer,nullable=False,server_default='0'))
    t.append_constraint(sa.ForeignKeyConstraint(['focused_task_id','id','user_id'],['conversation_tasks.id','conversation_tasks.conversation_id','conversation_tasks.user_id'],name='fk_mt_conversation_focus',deferrable=True,initially='DEFERRED',use_alter=True))
    metadata.tables['messages'].append_constraint(sa.UniqueConstraint('id','user_id','conversation_id',name='uq_mt_messages_scope'))
    metadata.tables['requirements'].append_constraint(sa.UniqueConstraint('id','user_id','conversation_id',name='uq_mt_requirements_scope'))
    metadata.tables['requirements'].append_constraint(sa.ForeignKeyConstraint(['task_id','id'],['conversation_tasks.id','conversation_tasks.requirement_id'],name='fk_mt_requirement_task_root',deferrable=True,initially='DEFERRED',use_alter=True))
    rev=metadata.tables['requirement_revisions']
    for c in list(rev.constraints):
        if isinstance(c,sa.CheckConstraint) and 'capability IN' in str(c.sqltext):rev.constraints.remove(c)
    rev.append_constraint(sa.CheckConstraint("capability IN ('pc_diy','single_device','keyboard_custom')",name='capability_valid'))
    run=metadata.tables['runs'];run.append_column(u('parent_turn_id'))
    run.append_constraint(sa.ForeignKeyConstraint(['parent_turn_id','user_id','conversation_id'],['routing_decisions.id','routing_decisions.user_id','routing_decisions.conversation_id'],name='fk_mt_run_parent_turn',deferrable=True,initially='DEFERRED',use_alter=True))
    invocation=metadata.tables['model_invocations']
    for name in ('routing_decision_id','parent_turn_id','user_id','conversation_id'):invocation.append_column(u(name))
    for c in list(invocation.constraints):
        if c.name=='ck_model_invocations_online_offline_exclusive':invocation.constraints.remove(c)
        if c.name=='ck_model_invocations_purpose_valid':invocation.constraints.remove(c)
    invocation.append_constraint(sa.CheckConstraint(INVOCATION_CONTEXT_CHECK,name='online_offline_exclusive'))
    invocation.append_constraint(sa.CheckConstraint("purpose IN ('main','summarize','judge','expert','translation','embedding','rerank','ocr','routing')",name='purpose_valid'))
    invocation.append_constraint(sa.ForeignKeyConstraint(['routing_decision_id','user_id','conversation_id'],['routing_decisions.id','routing_decisions.user_id','routing_decisions.conversation_id'],name='fk_mt_invocation_route_scope',deferrable=True,initially='DEFERRED',use_alter=True))
    invocation.append_constraint(sa.ForeignKeyConstraint(['parent_turn_id'],['routing_decisions.id'],name='fk_mt_invocation_parent_turn',deferrable=True,initially='DEFERRED',use_alter=True))


INVOCATION_CONTEXT_CHECK = """(
 (purpose<>'routing' AND routing_decision_id IS NULL AND run_id IS NOT NULL AND attempt_id IS NOT NULL AND offline_batch_ref IS NULL AND offline_batch_sha IS NULL)
 OR (purpose<>'routing' AND routing_decision_id IS NULL AND parent_turn_id IS NULL AND user_id IS NULL AND conversation_id IS NULL AND run_id IS NULL AND attempt_id IS NULL AND offline_batch_ref IS NOT NULL AND btrim(offline_batch_ref)<>'' AND offline_batch_sha IS NOT NULL)
 OR (purpose='routing' AND routing_decision_id IS NOT NULL AND parent_turn_id IS NOT NULL AND parent_turn_id=routing_decision_id AND user_id IS NOT NULL AND conversation_id IS NOT NULL AND run_id IS NULL AND attempt_id IS NULL AND offline_batch_ref IS NULL AND offline_batch_sha IS NULL AND environment='online')
)"""

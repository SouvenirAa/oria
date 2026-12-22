"""M2 PostgreSQL state contract. Registration performs no I/O."""
import sqlalchemy as sa
import hashlib
from sqlalchemy.dialects.postgresql import UUID, JSONB

STATE_TABLE_NAMES = (
    'users','auth_identities','conversations','messages','user_preferences','requirements','requirement_revisions',
    'clarifications','builds','build_versions','build_items','build_evaluations','evaluation_evidence','build_item_components',
    'operations','idempotency_records','runs','run_attempts','tool_executions','run_events','run_snapshots','outbox_events')


def register(metadata):
    tables={}
    def col(n,t=sa.Text,null=False,default=None):return sa.Column(n,t,nullable=null,server_default=default)
    def uid(n,null=False):return col(n,UUID(as_uuid=True),null)
    def stamp(n,null=False,now=False):return col(n,sa.DateTime(timezone=True),null,sa.func.now() if now else None)
    def js(n,null=False):return col(n,JSONB(none_as_null=null),null, None if null else sa.text("'{}'::jsonb"))
    def ck(sql,name):return sa.CheckConstraint(sql,name=name)
    def enum(n,values,default=None,null=False):return [col(n,null=null,default=default),ck(n+' IN ('+','.join(repr(x) for x in values.split())+')',n+'_valid')]
    def fk(cols,target,refs=None):
        cols=[cols] if isinstance(cols,str) else cols
        refs=['id'] if refs is None else refs
        return sa.ForeignKeyConstraint(cols,[target+'.'+n for n in refs],ondelete='RESTRICT',deferrable=True,initially='DEFERRED',use_alter=True)
    def owner():return [uid('user_id'),fk('user_id','users')]
    def table(n,*fields):
        t=sa.Table(n,metadata,sa.Column('id',UUID(as_uuid=True),primary_key=True,server_default=sa.text('gen_random_uuid()')),stamp('created_at',now=True),*fields)
        # PostgreSQL UNIQUE indexes share one schema namespace. The default
        # first-column convention collides for several composite owner keys.
        for constraint in t.constraints:
            if isinstance(constraint,(sa.UniqueConstraint,sa.ForeignKeyConstraint)):
                prefix='uq' if isinstance(constraint,sa.UniqueConstraint) else 'fk'
                key='_'.join(constraint.column_keys if prefix=='fk' else constraint.columns.keys())
                name=f'{prefix}_m2_{n}_{key}'
                if prefix=='fk':name+='_'+constraint.elements[0].target_fullname.split('.')[0]
                constraint.name=name if len(name)<=63 else name[:50]+'_'+hashlib.sha256(name.encode()).hexdigest()[:12]
        tables[n]=t;return t
    def hashcol(n):return [col(n,sa.String(64)),ck(n+" ~ '^[0-9a-f]{64}$'",n+'_sha')]
    def owned_ref(n,target,null=False):return [uid(n,null),fk([n,'user_id'],target,['id','user_id'])]
    def money(n):return [col(n,sa.BigInteger,True),ck(n+' IS NULL OR '+n+' BETWEEN 0 AND 9007199254740991',n+'_safe')]
    table('users',*enum('status','active disabled deleted','active'),col('display_name',null=True),stamp('updated_at',now=True),stamp('deleted_at',True),col('chat_added_model_ids',JSONB,default=sa.text("'[]'::jsonb")))
    table('auth_identities',*owner(),col('issuer'),col('subject'),stamp('last_authenticated_at',True),stamp('disabled_at',True),sa.UniqueConstraint('issuer','subject'))
    table('user_chat_gateways',uid('user_id'),sa.ForeignKeyConstraint(['user_id'],['users.id'],ondelete='CASCADE'),
          col('label'),col('base_url'),col('encrypted_api_key'),sa.UniqueConstraint('user_id','id','base_url'))
    table('user_chat_models',uid('user_id'),sa.ForeignKeyConstraint(['user_id'],['users.id'],ondelete='CASCADE'),
          col('label'),col('model_id'),col('base_url'),col('encrypted_api_key',null=True),
          uid('gateway_id',True),sa.ForeignKeyConstraint(['user_id','gateway_id','base_url'],
              ['user_chat_gateways.user_id','user_chat_gateways.id','user_chat_gateways.base_url'],ondelete='CASCADE'),
          ck('gateway_id IS NULL OR encrypted_api_key IS NULL','shared_gateway_credential'),
          col('context_window_tokens',sa.Integer),col('output_reserve_tokens',sa.Integer),*enum('thinking','default disabled'),
          sa.UniqueConstraint('user_id','base_url','model_id'),ck('output_reserve_tokens>0 AND context_window_tokens>output_reserve_tokens+2048','context_budget_valid'))
    table('conversations',*owner(),col('title',null=True),col('chat_model_id',null=True),*enum('state','active archived deleted','active'),stamp('updated_at',now=True),sa.UniqueConstraint('id','user_id'))
    table('messages',*owner(),*owned_ref('conversation_id','conversations'),col('sequence',sa.BigInteger),*enum('role','user assistant system tool'),js('body'),col('body_schema_version'),col('client_message_id',null=True),*owned_ref('run_id','runs',True),stamp('redacted_at',True),sa.UniqueConstraint('id','user_id'),sa.UniqueConstraint('conversation_id','sequence'),sa.UniqueConstraint('id','conversation_id','user_id'),ck('sequence>0','sequence_positive'))
    table('user_preferences',*owner(),col('preference_key'),js('value'),col('schema_version'),col('version_number',sa.Integer,default='1'),*owned_ref('source_message_id','messages',True),*enum('state','active revoked','active'),stamp('updated_at',now=True),sa.UniqueConstraint('user_id','preference_key'),ck('version_number>0','version_positive'))
    table('requirements',*owner(),*owned_ref('conversation_id','conversations'),uid('current_revision_id',True),*enum('state','active archived','active'),stamp('updated_at',now=True),sa.UniqueConstraint('id','user_id'),sa.UniqueConstraint('id','conversation_id','user_id'),fk(['id','current_revision_id'],'requirement_revisions',['requirement_id','id']))
    table('requirement_revisions',*owner(),*owned_ref('requirement_id','requirements'),col('revision_number',sa.Integer),uid('supersedes_id',True),*owned_ref('source_message_id','messages',True),*enum('capability','pc_diy'),*enum('pricing_mode','reference current_purchase'),*money('budget_minor'),col('currency',sa.String(3),default='CNY'),js('payload'),col('payload_schema_version'),js('field_provenance'),*hashcol('input_hash'),sa.UniqueConstraint('requirement_id','revision_number'),sa.UniqueConstraint('id','requirement_id'),sa.UniqueConstraint('id','user_id'),fk(['supersedes_id','requirement_id'],'requirement_revisions',['id','requirement_id']),ck('revision_number>0','revision_positive'),ck("currency='CNY'",'currency_valid'))
    table('builds',*owner(),*owned_ref('conversation_id','conversations'),*owned_ref('requirement_id','requirements'),uid('current_version_id',True),col('title',null=True),*enum('state','active archived deleted','active'),stamp('updated_at',now=True),sa.UniqueConstraint('id','user_id'),fk(['id','current_version_id'],'build_versions',['build_id','id']),fk(['requirement_id','conversation_id','user_id'],'requirements',['id','conversation_id','user_id']))
    table('build_versions',*owner(),*owned_ref('build_id','builds'),col('version_number',sa.Integer),uid('parent_build_version_id',True),*owned_ref('requirement_revision_id','requirement_revisions'),*owned_ref('operation_id','operations'),*owned_ref('run_id','runs'),*enum('result_kind','verified_build reference_build needs_verification'),*enum('pricing_mode','reference current_purchase'),col('currency',sa.String(3),default='CNY'),*money('new_purchase_total_minor'),*money('reference_total_minor'),*money('current_purchase_total_minor'),js('data_versions'),js('result_summary'),col('result_schema_version'),*hashcol('input_hash'),sa.UniqueConstraint('build_id','version_number'),sa.UniqueConstraint('id','build_id'),sa.UniqueConstraint('id','user_id'),sa.UniqueConstraint('operation_id'),fk(['parent_build_version_id','build_id'],'build_versions',['id','build_id']),ck('version_number>0','version_positive'))
    table('build_items',uid('build_version_id'),fk('build_version_id','build_versions'),col('position',sa.SmallInteger),col('slot_key'),col('category'),uid('product_id'),fk('product_id','products'),col('purchase_quantity',sa.Integer),col('purchase_unit'),col('installed_quantity',sa.Integer),col('installed_unit'),col('units_per_sales_unit',sa.Integer,True),*enum('acquisition','owned new'),col('locked',sa.Boolean,default=sa.false()),*money('unit_price_minor'),*money('purchase_cost_minor'),col('price_kind',null=True),uid('reference_price_id',True),fk('reference_price_id','product_reference_prices'),uid('price_estimate_id',True),fk('price_estimate_id','product_price_estimates'),uid('price_observation_id',True),fk('price_observation_id','price_observations'),uid('benchmark_value_id',True),fk('benchmark_value_id','benchmark_values'),col('spec_revision',sa.Integer),js('fact_snapshot'),col('snapshot_schema_version'),sa.UniqueConstraint('build_version_id','position'),ck('position>0 AND purchase_quantity>=0 AND installed_quantity>=0 AND spec_revision>0 AND (units_per_sales_unit IS NULL OR units_per_sales_unit>0)','quantities_valid'),ck("acquisition<>'owned' OR (purchase_quantity=0 AND purchase_cost_minor=0)",'owned_cost'),ck('num_nonnulls(reference_price_id,price_estimate_id,price_observation_id)<=1','single_price_source'),ck("category IN ('CPU','Motherboard','GPU','RAM','Storage','PSU','CPUCooler','PCCase','CaseFan')",'category_valid'))
    table('build_evaluations',uid('build_version_id'),fk('build_version_id','build_versions'),*enum('evaluation_kind','compatibility power budget purchase performance'),col('rule_id'),col('rule_version'),col('status'),*enum('applicability','applicable not_applicable','applicable'),*enum('severity','blocking verification advisory'),js('result'),col('schema_version'),sa.UniqueConstraint('build_version_id','evaluation_kind','rule_id'))
    table('evaluation_evidence',uid('evaluation_id'),fk('evaluation_id','build_evaluations'),uid('evidence_id'),fk('evidence_id','evidence_records'),sa.UniqueConstraint('evaluation_id','evidence_id'))
    table('build_item_components',uid('parent_item_id'),fk('parent_item_id','build_items'),col('resource_key'),uid('component_product_id',True),fk('component_product_id','products'),*enum('resource_type','fan memory_module included_cooler included_psu'),*enum('resource_unit','fan module piece'),col('available_quantity',sa.Integer),col('installed_quantity',sa.Integer),uid('source_evidence_id',True),fk('source_evidence_id','evidence_records'),js('resource_snapshot'),col('snapshot_schema_version'),sa.UniqueConstraint('parent_item_id','resource_key'),ck('available_quantity>=0 AND installed_quantity>=0 AND installed_quantity<=available_quantity','quantities_valid'))
    table('operations',*owner(),col('operation_type'),*hashcol('input_hash'),*owned_ref('requirement_revision_id','requirement_revisions',True),*owned_ref('base_build_version_id','build_versions',True),*enum('state','accepted completed failed','accepted'),uid('result_ref',True),stamp('updated_at',now=True),sa.UniqueConstraint('id','user_id'))
    table('idempotency_records',*owner(),col('operation_type'),col('idempotency_key',sa.String(128)),*hashcol('input_hash'),*owned_ref('operation_id','operations'),col('response_status',sa.Integer,True),js('response_body',True),stamp('expires_at'),sa.UniqueConstraint('user_id','operation_type','idempotency_key'),ck('length(idempotency_key) BETWEEN 1 AND 128','key_length'),ck('response_status IS NULL OR response_status BETWEEN 100 AND 599','response_status_valid'))
    table('runs',*owner(),*owned_ref('conversation_id','conversations'),*owned_ref('requirement_revision_id','requirement_revisions'),*owned_ref('operation_id','operations'),*owned_ref('parent_run_id','runs',True),*enum('state','queued running waiting_user succeeded failed cancelled','queued'),col('phase',default='understanding'),col('attempt',sa.Integer,default='0'),js('checkpoint'),col('checkpoint_schema_version',default='checkpoint-v1'),col('lease_owner',null=True),stamp('lease_expires_at',True),col('fencing_token',sa.BigInteger,default='0'),stamp('cancel_requested_at',True),*owned_ref('result_ref','build_versions',True),js('result_payload',True),js('error',True),col('next_sequence',sa.BigInteger,default='1'),stamp('updated_at',now=True),stamp('started_at',True),stamp('finished_at',True),stamp('deadline_at'),sa.UniqueConstraint('id','user_id'),sa.UniqueConstraint('operation_id'),ck('attempt>=0 AND fencing_token>=0 AND next_sequence>0','counters_valid'),ck("(state='running' AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL) OR (state<>'running' AND lease_owner IS NULL AND lease_expires_at IS NULL)",'lease_state'),ck("state NOT IN ('succeeded','failed','cancelled') OR finished_at IS NOT NULL",'terminal_time'),ck("state<>'succeeded' OR result_ref IS NOT NULL OR result_payload IS NOT NULL",'success_result'),ck("state<>'failed' OR error IS NOT NULL",'failure_error'))
    table('run_attempts',uid('run_id'),fk('run_id','runs'),col('attempt',sa.Integer),col('fencing_token',sa.BigInteger),col('worker_id'),stamp('started_at'),stamp('finished_at',True),*enum('outcome','succeeded failed lost_lease cancelled waiting_user',null=True),js('error',True),sa.UniqueConstraint('run_id','attempt'),sa.UniqueConstraint('run_id','fencing_token'),sa.UniqueConstraint('id','run_id'),ck('attempt>0 AND fencing_token>0','counters_positive'))
    table('tool_executions',uid('run_id'),fk('run_id','runs'),uid('attempt_id'),fk(['attempt_id','run_id'],'run_attempts',['id','run_id']),col('tool_call_id'),col('tool_name'),col('contract_version'),*hashcol('input_hash'),js('input_projection'),*enum('state','started succeeded failed rejected'),col('output_ref',null=True),js('output_projection',True),js('assertion_results'),stamp('started_at'),stamp('finished_at',True),js('error',True),sa.UniqueConstraint('run_id','tool_call_id'))
    table('run_events',uid('run_id'),fk('run_id','runs'),col('sequence',sa.BigInteger),col('kind'),col('payload_schema_version'),uid('requirement_revision_id',True),fk('requirement_revision_id','requirement_revisions'),uid('build_version_id',True),fk('build_version_id','build_versions'),js('payload'),sa.UniqueConstraint('run_id','sequence'),ck('sequence>0','sequence_positive'))
    table('run_snapshots',uid('run_id'),fk('run_id','runs'),col('sequence',sa.BigInteger),col('schema_version'),js('snapshot'),*hashcol('content_hash'),sa.UniqueConstraint('run_id','sequence'),ck('sequence>=0','sequence_nonnegative'))
    table('clarifications',*owner(),*owned_ref('run_id','runs'),*owned_ref('requirement_revision_id','requirement_revisions'),col('question_key'),col('reason'),js('question_schema'),*enum('state','open answered superseded expired','open'),js('answer',True),*owned_ref('answered_message_id','messages',True),stamp('answered_at',True),stamp('expires_at',True),sa.UniqueConstraint('run_id','question_key','requirement_revision_id'),ck("state<>'answered' OR (answer IS NOT NULL AND answered_at IS NOT NULL)",'answer_present'))
    table('outbox_events',col('topic'),uid('aggregate_id'),col('payload_schema_version'),js('payload'),*enum('state','pending publishing published dead','pending'),stamp('available_at',now=True),col('attempts',sa.Integer,default='0'),col('lease_owner',null=True),stamp('lease_expires_at',True),col('fencing_token',sa.BigInteger,default='0'),stamp('published_at',True),js('last_error',True),ck('attempts>=0 AND fencing_token>=0','counters_valid'),ck("(state='publishing' AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL) OR (state<>'publishing' AND lease_owner IS NULL AND lease_expires_at IS NULL)",'lease_state'),ck("state<>'published' OR published_at IS NOT NULL",'published_time'))
    # Top-level xid survives savepoints; xmin can be a subtransaction xid.
    tables['build_versions'].append_column(col('creation_transaction_id',default=sa.text('pg_current_xact_id()::text')))
    tables['operations'].append_column(js('input_payload'))
    tables['operations'].append_column(col('input_schema_version',default='operation-input-v1'))
    for t in tables.values():
        for c in list(t.c):
            # The model workspace migration stores a list of model IDs.
            if isinstance(c.type,JSONB) and c.name!='chat_added_model_ids':
                t.append_constraint(ck(f"{c.name} IS NULL OR jsonb_typeof({c.name})='object'",c.name+'_object'))
    sa.Index('uq_messages_client_key',tables['messages'].c.conversation_id,tables['messages'].c.client_message_id,unique=True,postgresql_where=tables['messages'].c.client_message_id.is_not(None))
    for name,fields in [('auth_identities',['user_id']),('messages',['conversation_id','sequence']),('user_preferences',['user_id','state']),('clarifications',['user_id','state','expires_at']),('build_items',['build_version_id','slot_key']),('build_items',['product_id']),('build_evaluations',['build_version_id','status','severity']),('build_item_components',['component_product_id']),('operations',['user_id','created_at']),('idempotency_records',['expires_at']),('runs',['user_id','created_at']),('tool_executions',['run_id','started_at']),('outbox_events',['aggregate_id','topic'])]:
        sa.Index('ix_'+name+'_'+'_'.join(fields),*[tables[name].c[f] for f in fields])
    sa.Index('ix_runs_running_lease',tables['runs'].c.state,tables['runs'].c.lease_expires_at,postgresql_where=tables['runs'].c.state=='running')
    sa.Index('ix_runs_queued',tables['runs'].c.state,tables['runs'].c.created_at,postgresql_where=tables['runs'].c.state=='queued')
    sa.Index('ix_outbox_available',tables['outbox_events'].c.available_at,tables['outbox_events'].c.created_at,postgresql_where=tables['outbox_events'].c.state.in_(['pending','publishing']))
    return tables


def extend_invocations(metadata):
    t=metadata.tables['model_invocations']
    t.c.offline_batch_ref.nullable=True;t.c.offline_batch_sha.nullable=True
    for constraint in list(t.constraints):
        if getattr(constraint,'name','')=='ck_model_invocations_offline_only':t.constraints.remove(constraint)
    t.append_constraint(sa.CheckConstraint("(run_id IS NOT NULL AND attempt_id IS NOT NULL AND offline_batch_ref IS NULL AND offline_batch_sha IS NULL) OR (run_id IS NULL AND attempt_id IS NULL AND offline_batch_ref IS NOT NULL AND btrim(offline_batch_ref)<>'' AND offline_batch_sha IS NOT NULL)",name='online_offline_exclusive'))
    t.append_constraint(sa.ForeignKeyConstraint(['run_id'],['runs.id'],name='fk_model_invocations_run',ondelete='RESTRICT',use_alter=True))
    t.append_constraint(sa.ForeignKeyConstraint(['attempt_id','run_id'],['run_attempts.id','run_attempts.run_id'],name='fk_model_invocations_attempt_run',ondelete='RESTRICT',use_alter=True))
    t.append_column(sa.Column('settlement_version',sa.Integer,nullable=False,server_default='0'))
    t.append_column(sa.Column('settlement_hash',sa.String(64),nullable=True))
    t.append_constraint(sa.CheckConstraint('settlement_version>=0',name='settlement_nonnegative'))
    t.append_constraint(sa.CheckConstraint("settlement_hash IS NULL OR settlement_hash ~ '^[0-9a-f]{64}$'",name='settlement_hash_valid'))
    sa.Index('ix_model_invocations_run_started',t.c.run_id,t.c.started_at)


GUARD_DDL = [
"""CREATE FUNCTION m2_operation_input_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF (NEW.user_id,NEW.operation_type,NEW.input_hash,NEW.input_payload,NEW.input_schema_version,NEW.base_build_version_id)
 IS DISTINCT FROM (OLD.user_id,OLD.operation_type,OLD.input_hash,OLD.input_payload,OLD.input_schema_version,OLD.base_build_version_id)
 OR (OLD.requirement_revision_id IS NOT NULL AND NEW.requirement_revision_id IS DISTINCT FROM OLD.requirement_revision_id) THEN
 RAISE EXCEPTION 'Operation inputs are immutable after acceptance' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
"""CREATE FUNCTION m2_immutable_row() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'Immutable M2 record cannot be changed' USING ERRCODE='23514'; END $$""",
"""CREATE FUNCTION m2_version_child() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE version_id uuid; parent_xid text;
BEGIN
 IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'Frozen version children cannot change' USING ERRCODE='23514'; END IF;
 IF TG_TABLE_NAME IN ('build_items','build_evaluations') THEN version_id=NEW.build_version_id;
 ELSIF TG_TABLE_NAME='build_item_components' THEN SELECT build_version_id INTO version_id FROM build_items WHERE id=NEW.parent_item_id;
 ELSE SELECT build_version_id INTO version_id FROM build_evaluations WHERE id=NEW.evaluation_id; END IF;
 SELECT creation_transaction_id INTO parent_xid FROM build_versions WHERE id=version_id;
 IF parent_xid IS NULL OR parent_xid<>pg_current_xact_id()::text THEN
 RAISE EXCEPTION 'Children must be inserted in their version creation transaction' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
"""CREATE FUNCTION m2_revision_message_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.source_message_id IS NOT NULL AND NOT EXISTS (
 SELECT 1 FROM requirements q JOIN messages m ON m.id=NEW.source_message_id
 WHERE q.id=NEW.requirement_id AND m.user_id=NEW.user_id AND m.conversation_id=q.conversation_id AND m.role='user') THEN
 RAISE EXCEPTION 'Revision source must be an owned message in the same conversation' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
"""CREATE FUNCTION m2_version_input_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 NEW.creation_transaction_id=pg_current_xact_id()::text;
 IF NOT EXISTS (SELECT 1 FROM builds b JOIN requirement_revisions v ON v.id=NEW.requirement_revision_id
 JOIN runs r ON r.id=NEW.run_id WHERE b.id=NEW.build_id AND b.user_id=NEW.user_id AND v.user_id=NEW.user_id
 AND v.requirement_id=b.requirement_id AND r.user_id=NEW.user_id AND r.conversation_id=b.conversation_id
 AND r.requirement_revision_id=v.id AND r.operation_id=NEW.operation_id) THEN
 RAISE EXCEPTION 'Build input graph does not belong to one requirement and run' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
"""CREATE FUNCTION m2_run_input_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='UPDATE' AND (NEW.user_id,NEW.conversation_id,NEW.requirement_revision_id,NEW.operation_id,NEW.parent_run_id,NEW.deadline_at)
 IS DISTINCT FROM (OLD.user_id,OLD.conversation_id,OLD.requirement_revision_id,OLD.operation_id,OLD.parent_run_id,OLD.deadline_at) THEN
 RAISE EXCEPTION 'Run inputs and deadline are immutable' USING ERRCODE='23514'; END IF;
 IF TG_OP='UPDATE' AND OLD.state IN ('succeeded','failed','cancelled') AND NEW IS DISTINCT FROM OLD THEN
 RAISE EXCEPTION 'Terminal run cannot change' USING ERRCODE='23514'; END IF;
 IF NOT EXISTS(SELECT 1 FROM requirement_revisions v JOIN requirements q ON q.id=v.requirement_id
 WHERE v.id=NEW.requirement_revision_id AND v.user_id=NEW.user_id AND q.conversation_id=NEW.conversation_id) THEN
 RAISE EXCEPTION 'Run revision conversation differs' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
"""CREATE FUNCTION m2_event_owner_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE owner_id uuid;
BEGIN
 SELECT user_id INTO owner_id FROM runs WHERE id=NEW.run_id;
 IF NEW.requirement_revision_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM requirement_revisions WHERE id=NEW.requirement_revision_id AND user_id=owner_id) THEN
 RAISE EXCEPTION 'Event revision owner differs' USING ERRCODE='23514'; END IF;
 IF NEW.build_version_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM build_versions WHERE id=NEW.build_version_id AND user_id=owner_id) THEN
 RAISE EXCEPTION 'Event version owner differs' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
]
GUARD_DDL += [f'CREATE TRIGGER m2_{name}_immutable BEFORE UPDATE OR DELETE ON {name} FOR EACH ROW EXECUTE FUNCTION m2_immutable_row()'
              for name in ('requirement_revisions','build_versions','run_events','run_snapshots')]
GUARD_DDL += [f'CREATE TRIGGER m2_{name}_frozen BEFORE INSERT OR UPDATE OR DELETE ON {name} FOR EACH ROW EXECUTE FUNCTION m2_version_child()'
              for name in ('build_items','build_evaluations','build_item_components','evaluation_evidence')]
GUARD_DDL += [
 'CREATE TRIGGER m2_operation_input BEFORE UPDATE ON operations FOR EACH ROW EXECUTE FUNCTION m2_operation_input_guard()',
 'CREATE TRIGGER m2_revision_message BEFORE INSERT ON requirement_revisions FOR EACH ROW EXECUTE FUNCTION m2_revision_message_guard()',
 'CREATE TRIGGER m2_version_input BEFORE INSERT ON build_versions FOR EACH ROW EXECUTE FUNCTION m2_version_input_guard()',
 'CREATE TRIGGER m2_run_input BEFORE INSERT OR UPDATE ON runs FOR EACH ROW EXECUTE FUNCTION m2_run_input_guard()',
 'CREATE TRIGGER m2_event_owner BEFORE INSERT ON run_events FOR EACH ROW EXECUTE FUNCTION m2_event_owner_guard()',
]

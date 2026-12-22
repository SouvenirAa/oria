"""P1 runtime schema registration. Import and registration never perform I/O."""
import hashlib
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID

TABLE_NAMES = ('expert_profiles', 'expert_profile_revisions', 'execution_plans',
    'execution_plan_revisions', 'plan_step_executions', 'expert_dispatches',
    'model_cost_authorizations', 'model_call_reservations', 'dependency_circuits',
    'dependency_call_permits', 'scheduler_pools', 'scheduler_owners')


def register_runtime_governance(metadata, existing_tables=None):
    """Idempotent registration; call after state/multitask/governance registration."""
    def col(n, t=sa.Text, nullable=False, default=None):
        return sa.Column(n, t, nullable=nullable, server_default=default)
    def uid(n, nullable=False): return col(n, UUID(as_uuid=True), nullable)
    def stamp(n, nullable=False, now=False):
        return col(n, sa.DateTime(timezone=True), nullable, sa.func.now() if now else None)
    def js(n, array=False):
        return col(n, JSONB, default=sa.text("'[]'::jsonb" if array else "'{}'::jsonb"))
    def ref(n, target, nullable=False):
        return sa.Column(n, UUID(as_uuid=True), sa.ForeignKey(target, ondelete='RESTRICT',
            deferrable=True, initially='DEFERRED', use_alter=True), nullable=nullable)
    def ck(sql, n): return sa.CheckConstraint(sql, name=n)
    def state(n, values, default=None):
        return [col(n, default=default), ck(n+' IN ('+','.join(repr(v) for v in values.split())+')', n+'_valid')]
    def table(n, *fields):
        if n in metadata.tables: return metadata.tables[n]
        t = sa.Table(n, metadata, uid('id'), stamp('created_at', now=True), *fields,
            sa.PrimaryKeyConstraint('id'))
        t.c.id.server_default = sa.DefaultClause(sa.text('gen_random_uuid()'))
        for c in t.constraints:
            if isinstance(c, (sa.UniqueConstraint, sa.ForeignKeyConstraint)):
                name = ('uq' if isinstance(c, sa.UniqueConstraint) else 'fk')+'_rg_'+n+'_'+'_'.join(c.columns.keys())
                c.name = name if len(name) < 64 else name[:49]+'_'+hashlib.sha256(name.encode()).hexdigest()[:12]
        return t

    table('expert_profiles', col('profile_key'), *state('state','active paused blocked retired','paused'),
        col('lock_version', sa.Integer, default='0'), uid('published_revision_id', True),
        stamp('updated_at', now=True), sa.UniqueConstraint('profile_key'))
    table('expert_profile_revisions', ref('profile_id','expert_profiles.id'), col('revision_number',sa.Integer),
        col('schema_version',default='expert-profile-v1'), col('display_name'), col('responsibility'),
        col('system_prompt_ref'), col('system_prompt_sha256',sa.String(64)), col('model_profile_ref'),
        col('model_profile_sha256',sa.String(64)), col('domain_keys',ARRAY(sa.Text)),
        col('capability_keys',ARRAY(sa.Text)), col('tool_allowlist',ARRAY(sa.Text)),
        col('input_schema_ref'), col('output_schema_ref'), col('contract_sha256',sa.String(64)),
        js('limits'), col('context_policy_ref'), col('release_manifest_ref'), col('release_manifest_sha256',sa.String(64)),
        *state('publication_state','validated published withdrawn blocked','validated'),
        col('state_version',sa.Integer,default='0'), stamp('published_at',True), stamp('withdrawn_at',True),
        sa.UniqueConstraint('profile_id','revision_number'), sa.UniqueConstraint('profile_id','id'),
        ck('revision_number>0 AND state_version>=0','revision_positive'))
    profile = metadata.tables['expert_profiles']
    if not any(c.name == 'fk_rg_profile_current' for c in profile.constraints):
        profile.append_constraint(sa.ForeignKeyConstraint(['id','published_revision_id'],
            ['expert_profile_revisions.profile_id','expert_profile_revisions.id'],
            name='fk_rg_profile_current',deferrable=True,initially='DEFERRED',use_alter=True))
        profile.append_constraint(ck("state<>'active' OR published_revision_id IS NOT NULL",'active_profile_published'))

    table('execution_plans', ref('user_id','users.id'), ref('conversation_id','conversations.id'),
        ref('task_id','conversation_tasks.id',True), ref('coordinator_run_id','runs.id'),
        ref('requirement_revision_id','requirement_revisions.id'), uid('current_revision_id',True),
        col('lock_version',sa.Integer,default='0'),
        *state('state','active waiting_user blocked completed failed cancelled superseded','active'),
        col('reason_code',nullable=True), ref('source_plan_id','execution_plans.id',True), stamp('updated_at',now=True),
        sa.UniqueConstraint('coordinator_run_id'), sa.UniqueConstraint('id','user_id'))
    table('execution_plan_revisions', ref('plan_id','execution_plans.id'), ref('user_id','users.id'),
        col('revision_number',sa.Integer), ref('parent_revision_id','execution_plan_revisions.id',True),
        ref('source_operation_id','operations.id'), col('schema_version',default='execution-plan-v1'),
        col('goal'), col('change_reason'), ref('requirement_revision_id','requirement_revisions.id'),
        col('input_manifest_sha256',sa.String(64)),js('steps',True),js('coverage_manifest'),
        col('content_sha256',sa.String(64)),sa.UniqueConstraint('plan_id','revision_number'),
        sa.UniqueConstraint('plan_id','id'),ck('revision_number>0','revision_positive'),
        ck("jsonb_typeof(steps)='array' AND jsonb_array_length(steps) BETWEEN 1 AND 12",'steps_bounded'))
    plan = metadata.tables['execution_plans']
    if not any(c.name == 'fk_rg_plan_current' for c in plan.constraints):
        plan.append_constraint(sa.ForeignKeyConstraint(['id','current_revision_id'],
            ['execution_plan_revisions.plan_id','execution_plan_revisions.id'],
            name='fk_rg_plan_current',deferrable=True,initially='DEFERRED',use_alter=True))
    table('plan_step_executions', ref('plan_id','execution_plans.id'),
        ref('plan_revision_id','execution_plan_revisions.id'),col('step_key'),ref('user_id','users.id'),
        ref('coordinator_run_id','runs.id'),
        *state('state','pending running result_ready blocked failed cancelled skipped','pending'),
        *state('adoption_state','not_applicable pending accepted rejected stale','not_applicable'),
        col('row_version',sa.Integer,default='0'),ref('source_tool_execution_id','tool_executions.id',True),
        ref('child_run_id','runs.id',True), col('input_manifest_sha256',sa.String(64)),
        js('result_manifest'),col('result_sha256',sa.String(64),True),
        ref('reused_from_step_execution_id','plan_step_executions.id',True),js('validation_results'),
        col('reason_code',nullable=True),stamp('started_at',True),stamp('finished_at',True),stamp('updated_at',now=True),
        sa.UniqueConstraint('coordinator_run_id','plan_revision_id','step_key'))

    table('model_cost_authorizations',ref('user_id','users.id'),col('authorization_version',sa.Integer),
        ref('supersedes_id','model_cost_authorizations.id',True),uid('approval_event_id'),
        *state('state','active closed revoked expired','active'),stamp('closed_at',True),col('revocation_reason',nullable=True),
        js('authorized_payload'),col('authorized_payload_sha256',sa.String(64)),uid('automation_definition_id',True),
        stamp('valid_from'),stamp('expires_at'),col('currency',sa.String(3),default='CNY'),
        col('single_execution_limit',sa.Numeric(24,8)),col('period_limit',sa.Numeric(24,8)),
        col('lifetime_limit',sa.Numeric(24,8)),col('period_kind'),col('period_timezone'),
        col('period_policy_sha256',sa.String(64)),
        ck('single_execution_limit>=0 AND period_limit>=0 AND lifetime_limit>=0','limits_nonnegative'),
        ck("period_kind IN ('calendar_day','calendar_week','calendar_month')",'period_valid'),
        ck('valid_from<expires_at','valid_interval'))
    table('model_call_reservations',uid('call_id'),ref('authorization_id','model_cost_authorizations.id',True),
        ref('user_id','users.id'),col('context_kind'),ref('operation_id','operations.id',True),
        ref('run_id','runs.id',True),ref('attempt_id','run_attempts.id',True),uid('routing_decision_id',True),
        uid('parent_turn_id',True),uid('automation_definition_id',True),uid('automation_occurrence_id',True),
        col('request_hash',sa.String(64)),col('purpose'),col('provider_profile_sha256',sa.String(64)),
        col('reserved_amount',sa.Numeric(24,8)),col('currency',sa.String(3)),stamp('period_start_at'),stamp('period_end_at'),
        col('period_policy_sha256',sa.String(64)),
        *state('state','reserved dispatched unknown settled released_not_sent','reserved'),
        stamp('reserved_at',now=True),stamp('dispatch_started_at',True),stamp('settled_at',True),
        ref('invocation_id','model_invocations.id',True),col('settlement_version',sa.Integer,default='0'),
        col('outcome_evidence_ref',nullable=True),col('execution_scope_key'),js('context_payload'),
        sa.UniqueConstraint('call_id'),ck('reserved_amount>=0 AND settlement_version>=0','amount_nonnegative'),
        ck("context_kind IN ('run','conversation_turn','online_operation','offline_batch')",'context_valid'),
        ck("authorization_id IS NOT NULL OR (context_kind<>'offline_batch' AND automation_definition_id IS NULL AND automation_occurrence_id IS NULL)",'reservation_background_grant'))
    table('expert_dispatches',ref('user_id','users.id'),ref('coordinator_run_id','runs.id'),
        ref('plan_step_execution_id','plan_step_executions.id'),ref('profile_id','expert_profiles.id'),
        ref('profile_revision_id','expert_profile_revisions.id'),col('profile_sha256',sa.String(64)),
        ref('child_operation_id','operations.id'),ref('child_run_id','runs.id'),col('dispatch_request_key'),
        js('input_manifest'),col('input_sha256',sa.String(64)),col('accepted_parent_fence',sa.BigInteger),
        col('accepted_plan_version',sa.Integer),ref('model_cost_authorization_id','model_cost_authorizations.id',True),
        col('execution_scope_key'),stamp('accepted_at'),stamp('deadline_at'),stamp('slot_released_at',True),
        col('trace_link_ref',nullable=True),col('output_contract_version',default='expert-result-v1'),
        sa.UniqueConstraint('plan_step_execution_id'),sa.UniqueConstraint('child_operation_id'),
        sa.UniqueConstraint('child_run_id'),sa.UniqueConstraint('coordinator_run_id','dispatch_request_key'))

    table('dependency_circuits',col('scope_key'),col('environment'),col('dependency_kind'),
        col('provider_profile_ref'),col('provider_profile_sha256',sa.String(64)),col('operation_key'),col('resource_key'),
        ref('policy_version_id','policy_versions.id'),*state('state','closed open half_open','closed'),
        col('epoch',sa.BigInteger,default='0'),col('row_version',sa.BigInteger,default='0'),
        col('eligible_failure_streak',sa.Integer,default='0'),col('recovery_failure_count',sa.Integer,default='0'),
        col('cooldown_seconds',sa.Integer,default='60'),stamp('opened_at',True),stamp('retry_at',True),
        stamp('rate_limited_until',True),*state('config_state','enabled disabled_auth disabled_manual','enabled'),
        stamp('disabled_at',True),col('disabled_reason',nullable=True),uid('probe_permit_id',True),
        stamp('last_transition_at',now=True),col('last_outcome_code',nullable=True),stamp('updated_at',now=True),
        sa.UniqueConstraint('scope_key'),ck('epoch>=0 AND eligible_failure_streak>=0 AND cooldown_seconds BETWEEN 60 AND 300','counters_valid'))
    table('dependency_call_permits',ref('circuit_id','dependency_circuits.id'),uid('call_id'),
        col('circuit_epoch',sa.BigInteger),*state('permit_kind','regular probe'),
        *state('state','admitted sending completed expired cancelled not_sent','admitted'),
        col('row_version',sa.Integer,default='0'),col('context_kind'),ref('run_id','runs.id',True),
        ref('attempt_id','run_attempts.id',True),ref('online_operation_id','operations.id',True),
        uid('routing_decision_id',True),uid('parent_turn_id',True),col('offline_batch_ref',nullable=True),
        col('offline_batch_sha',sa.String(64),True),ref('tool_execution_id','tool_executions.id',True),
        ref('model_invocation_id','model_invocations.id',True),ref('reservation_id','model_call_reservations.id',True),
        col('logical_request_key'),col('physical_attempt_index',sa.Integer),col('request_hash',sa.String(64)),
        col('accepted_run_fence',sa.BigInteger,True),col('accepted_slot_epoch',sa.BigInteger,True),
        col('owner_instance'),stamp('admitted_at'),stamp('expires_at'),stamp('sending_at',True),stamp('finished_at',True),
        col('outcome_class',nullable=True),col('outcome_code',nullable=True),col('provider_request_id',nullable=True),
        col('completion_hash',sa.String(64),True),col('applied_to_circuit',sa.Boolean,default=sa.false()),
        sa.UniqueConstraint('call_id'),ck('physical_attempt_index BETWEEN 0 AND 2','attempt_bounded'))
    permits = metadata.tables['dependency_call_permits']
    if not any(i.name == 'uq_rg_single_probe' for i in permits.indexes):
        sa.Index('uq_rg_single_probe',permits.c.circuit_id,unique=True,
            postgresql_where=sa.text("permit_kind='probe' AND state IN ('admitted','sending')"))
        sa.Index('ix_rg_permit_expiry',permits.c.expires_at,postgresql_where=sa.text("state IN ('admitted','sending')"))
        sa.Index('ix_rg_permit_epoch',permits.c.circuit_id,permits.c.circuit_epoch,permits.c.admitted_at)
        permits.append_constraint(sa.UniqueConstraint('circuit_id','id',name='uq_rg_permit_circuit_id'))
        permits.append_constraint(sa.ForeignKeyConstraint(['attempt_id','run_id'],['run_attempts.id','run_attempts.run_id'],
            name='fk_rg_permit_attempt',use_alter=True,deferrable=True,initially='DEFERRED'))
        permits.append_constraint(ck("(context_kind='run' AND run_id IS NOT NULL AND attempt_id IS NOT NULL AND online_operation_id IS NULL AND offline_batch_ref IS NULL) OR (context_kind='online_operation' AND online_operation_id IS NOT NULL AND run_id IS NULL AND attempt_id IS NULL AND offline_batch_ref IS NULL) OR (context_kind='conversation_turn' AND routing_decision_id IS NOT NULL AND parent_turn_id=routing_decision_id AND run_id IS NULL AND attempt_id IS NULL AND offline_batch_ref IS NULL) OR (context_kind='offline_batch' AND run_id IS NULL AND attempt_id IS NULL AND offline_batch_ref IS NOT NULL AND offline_batch_sha IS NOT NULL)",'permit_context'))

    table('scheduler_pools',col('environment_key'),col('pool_key'),
        *state('state','enabled draining disabled','enabled'),ref('policy_version_id','policy_versions.id'),
        col('max_active',sa.Integer),col('max_waiting',sa.Integer,default='100'),
        col('max_waiting_per_owner',sa.Integer,default='10'),col('max_active_per_owner',sa.Integer,default='2'),
        col('max_parked',sa.Integer,default='100'),col('max_parked_per_owner',sa.Integer,default='10'),
        col('max_queue_wait_ms',sa.Integer,default='30000'),col('aging_after_ms',sa.Integer,default='60000'),
        col('next_arrival_seq',sa.BigInteger,default='1'),col('service_ticket',sa.BigInteger,default='0'),
        col('class_cursor',sa.Integer,default='0'),col('lock_version',sa.Integer,default='0'),stamp('updated_at',now=True),
        sa.UniqueConstraint('environment_key','pool_key'),ck('max_active>0 AND max_waiting>0 AND max_waiting_per_owner>0','capacity_positive'),
        ck('class_cursor BETWEEN 0 AND 3 AND next_arrival_seq>0 AND service_ticket>=0','counters_valid'))
    table('scheduler_owners',ref('pool_id','scheduler_pools.id'),ref('user_id','users.id'),
        col('last_served_ticket',sa.BigInteger,default='0'),stamp('updated_at',now=True),
        sa.UniqueConstraint('pool_id','user_id'))
    runs = metadata.tables['runs']
    for name, typ, nullable, default in RUN_EXTENSION_COLUMNS:
        if name not in runs.c: runs.append_column(col(name,typ,nullable,default))
    if not any(i.name == 'uq_rg_run_arrival' for i in runs.indexes):
        sa.Index('uq_rg_run_arrival',runs.c.pool_id,runs.c.arrival_seq,unique=True,
            postgresql_where=runs.c.arrival_seq.is_not(None))
        sa.Index('ix_rg_run_queue',runs.c.pool_id,runs.c.scheduler_state,runs.c.arrival_seq)
        runs.append_constraint(ck("scheduler_state IN ('none','waiting','active','parked') AND run_kind IN ('coordinator','expert') AND expert_depth BETWEEN 0 AND 1 AND expert_family_accepted_count BETWEEN 0 AND 4 AND queue_wait_ms>=0 AND slot_epoch>=0",'runtime_governance_valid'))
        runs.append_constraint(sa.ForeignKeyConstraint(['pool_id'],['scheduler_pools.id'],name='fk_rg_run_pool',use_alter=True))
    inv = metadata.tables['model_invocations']
    for name,typ in [('context_kind',sa.Text),('operation_id',UUID(as_uuid=True)),('reservation_id',UUID(as_uuid=True))]:
        if name not in inv.c: inv.append_column(sa.Column(name,typ,nullable=True))
    inv.c.context_kind.nullable=False
    # Legacy rows remain valid under their original explicit identity. New rows
    # have an exact four-way discriminator; migration backfills before NOT NULL.
    if not any(str(c.name).endswith('_rg_invocation_context') for c in inv.constraints):
        for c in list(inv.constraints):
            if isinstance(c,sa.CheckConstraint) and (str(c.name).endswith('online_offline_exclusive') or str(c.name).endswith('purpose_valid')):
                inv.constraints.remove(c)
        inv.append_constraint(ck(INVOCATION_CONTEXT_SQL,'rg_invocation_context'))
        inv.append_constraint(ck("purpose IN ('main','summarize','judge','expert','translation','embedding','rerank','ocr','routing','preference_extract','preference_conflict','conversation_title','skill_extract','automation')",'rg_purpose_valid'))
        inv.append_constraint(sa.ForeignKeyConstraint(['reservation_id'],['model_call_reservations.id'],name='fk_rg_invocation_reservation',use_alter=True,deferrable=True,initially='DEFERRED'))
        inv.append_constraint(sa.ForeignKeyConstraint(['operation_id','user_id'],['operations.id','operations.user_id'],name='fk_rg_invocation_operation',use_alter=True,deferrable=True,initially='DEFERRED'))
    grant=metadata.tables['model_cost_authorizations']
    if 'governance_audit_events' in metadata.tables and not any(c.name=='fk_rg_grant_approval' for c in grant.constraints):
        grant.append_constraint(sa.ForeignKeyConstraint(['approval_event_id'],['governance_audit_events.id'],name='fk_rg_grant_approval',use_alter=True))
    if not any(c.name=='uq_rg_revision_owner' for c in metadata.tables['execution_plan_revisions'].constraints):
        metadata.tables['execution_plan_revisions'].append_constraint(sa.UniqueConstraint('id','user_id',name='uq_rg_revision_owner'))
        grant.append_constraint(sa.UniqueConstraint('id','user_id',name='uq_rg_grant_owner'))
        def composite(name,table_name,columns,target,refs):
            metadata.tables[table_name].append_constraint(sa.ForeignKeyConstraint(columns,[target+'.'+x for x in refs],
                name=name,ondelete='RESTRICT',deferrable=True,initially='DEFERRED',use_alter=True))
        for name,table_name,columns,target,refs in [
            ('fk_rg_plan_run_owner','execution_plans',['coordinator_run_id','user_id'],'runs',['id','user_id']),
            ('fk_rg_plan_conversation_owner','execution_plans',['conversation_id','user_id'],'conversations',['id','user_id']),
            ('fk_rg_plan_task_owner','execution_plans',['task_id','user_id','conversation_id'],'conversation_tasks',['id','user_id','conversation_id']),
            ('fk_rg_plan_requirement_owner','execution_plans',['requirement_revision_id','user_id'],'requirement_revisions',['id','user_id']),
            ('fk_rg_revision_plan_owner','execution_plan_revisions',['plan_id','user_id'],'execution_plans',['id','user_id']),
            ('fk_rg_revision_parent_plan','execution_plan_revisions',['parent_revision_id','plan_id'],'execution_plan_revisions',['id','plan_id']),
            ('fk_rg_revision_operation_owner','execution_plan_revisions',['source_operation_id','user_id'],'operations',['id','user_id']),
            ('fk_rg_step_plan_owner','plan_step_executions',['plan_id','user_id'],'execution_plans',['id','user_id']),
            ('fk_rg_step_revision_plan','plan_step_executions',['plan_revision_id','plan_id'],'execution_plan_revisions',['id','plan_id']),
            ('fk_rg_step_child_owner','plan_step_executions',['child_run_id','user_id'],'runs',['id','user_id']),
            ('fk_rg_dispatch_parent_owner','expert_dispatches',['coordinator_run_id','user_id'],'runs',['id','user_id']),
            ('fk_rg_dispatch_child_owner','expert_dispatches',['child_run_id','user_id'],'runs',['id','user_id']),
            ('fk_rg_dispatch_operation_owner','expert_dispatches',['child_operation_id','user_id'],'operations',['id','user_id']),
            ('fk_rg_dispatch_profile_revision','expert_dispatches',['profile_id','profile_revision_id'],'expert_profile_revisions',['profile_id','id']),
            ('fk_rg_dispatch_cost_owner','expert_dispatches',['model_cost_authorization_id','user_id'],'model_cost_authorizations',['id','user_id']),
            ('fk_rg_reservation_run_owner','model_call_reservations',['run_id','user_id'],'runs',['id','user_id']),
            ('fk_rg_reservation_operation_owner','model_call_reservations',['operation_id','user_id'],'operations',['id','user_id']),
            ('fk_rg_reservation_attempt_run','model_call_reservations',['attempt_id','run_id'],'run_attempts',['id','run_id']),
            ('fk_rg_run_scheduler_owner','runs',['pool_id','user_id'],'scheduler_owners',['pool_id','user_id']),
            ('fk_rg_circuit_probe','dependency_circuits',['id','probe_permit_id'],'dependency_call_permits',['circuit_id','id']),
        ]:composite(name,table_name,columns,target,refs)
        for name in TABLE_NAMES:
            t=metadata.tables[name]
            for column in t.c:
                if isinstance(column.type,sa.String) and column.type.length==64:
                    t.append_constraint(ck(f"{column.name} IS NULL OR {column.name} ~ '^[0-9a-f]{{64}}$'",'rg_'+column.name+'_sha'))
        metadata.tables['dependency_circuits'].append_constraint(ck("(state='half_open')=(probe_permit_id IS NOT NULL) AND (state<>'open' OR retry_at IS NOT NULL)",'circuit_closure'))
        metadata.tables['dependency_call_permits'].append_constraint(ck("expires_at>admitted_at AND (context_kind<>'run' OR (accepted_run_fence IS NOT NULL AND accepted_slot_epoch IS NOT NULL))",'permit_lease_closure'))
        metadata.tables['model_call_reservations'].append_constraint(ck("(state IN ('reserved','released_not_sent') AND invocation_id IS NULL) OR (state IN ('dispatched','unknown','settled') AND invocation_id IS NOT NULL)",'reservation_dispatch_closure'))
        metadata.tables['plan_step_executions'].append_constraint(ck("adoption_state<>'accepted' OR state='result_ready'",'adoption_requires_result'))
        runs.append_constraint(ck("workload_class IN ('standard','heavy') AND (scheduler_state='none' OR (pool_id IS NOT NULL AND arrival_seq IS NOT NULL AND first_queued_at IS NOT NULL)) AND (scheduler_state<>'active' OR (state='running' AND slot_expires_at IS NOT NULL)) AND (scheduler_state<>'parked' OR (state='running' AND slot_expires_at IS NULL)) AND (scheduler_state<>'waiting' OR (state IN ('queued','running') AND queue_entered_at IS NOT NULL AND queue_deadline_at IS NOT NULL))",'scheduler_closure'))
    return {n:metadata.tables[n] for n in TABLE_NAMES}


RUN_EXTENSION_COLUMNS = [
    ('pool_id',UUID(as_uuid=True),True,None),('workload_class',sa.Text,False,'heavy'),
    ('scheduler_state',sa.Text,False,'none'),('arrival_seq',sa.BigInteger,True,None),
    ('first_queued_at',sa.DateTime(timezone=True),True,None),('queue_entered_at',sa.DateTime(timezone=True),True,None),
    ('queue_wait_ms',sa.BigInteger,False,'0'),('queue_deadline_at',sa.DateTime(timezone=True),True,None),
    ('slot_epoch',sa.BigInteger,False,'0'),('slot_expires_at',sa.DateTime(timezone=True),True,None),
    ('run_kind',sa.Text,False,'coordinator'),('expert_depth',sa.Integer,False,'0'),
    ('expert_family_accepted_count',sa.Integer,False,'0')]

INVOCATION_CONTEXT_SQL = """(
 (context_kind='run' AND run_id IS NOT NULL AND attempt_id IS NOT NULL AND routing_decision_id IS NULL AND operation_id IS NULL AND offline_batch_ref IS NULL AND offline_batch_sha IS NULL)
 OR (context_kind='conversation_turn' AND run_id IS NULL AND attempt_id IS NULL AND operation_id IS NULL AND routing_decision_id IS NOT NULL AND parent_turn_id=routing_decision_id AND user_id IS NOT NULL AND conversation_id IS NOT NULL AND offline_batch_ref IS NULL AND offline_batch_sha IS NULL)
 OR (context_kind='online_operation' AND run_id IS NULL AND attempt_id IS NULL AND routing_decision_id IS NULL AND operation_id IS NOT NULL AND user_id IS NOT NULL AND offline_batch_ref IS NULL AND offline_batch_sha IS NULL)
 OR (context_kind='offline_batch' AND run_id IS NULL AND attempt_id IS NULL AND routing_decision_id IS NULL AND operation_id IS NULL AND offline_batch_ref IS NOT NULL AND offline_batch_sha IS NOT NULL)
 OR (context_kind IS NULL AND ((run_id IS NOT NULL AND attempt_id IS NOT NULL AND offline_batch_ref IS NULL) OR (run_id IS NULL AND attempt_id IS NULL AND offline_batch_ref IS NOT NULL AND offline_batch_sha IS NOT NULL) OR (purpose='routing' AND routing_decision_id IS NOT NULL AND parent_turn_id=routing_decision_id AND user_id IS NOT NULL AND conversation_id IS NOT NULL)))
)"""

RUNTIME_GUARDS = [
"""CREATE OR REPLACE FUNCTION rg_immutable() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
 RAISE EXCEPTION 'Runtime revision is immutable' USING ERRCODE='23514'; END $$""",
*[f'CREATE TRIGGER rg_immutable BEFORE UPDATE OR DELETE ON {n} FOR EACH ROW EXECUTE FUNCTION rg_immutable()'
  for n in ('execution_plan_revisions',)],
"""CREATE OR REPLACE FUNCTION rg_authorization_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
 IF (to_jsonb(NEW)-ARRAY['state','closed_at','revocation_reason']) IS DISTINCT FROM
    (to_jsonb(OLD)-ARRAY['state','closed_at','revocation_reason']) OR (OLD.state<>'active' AND NEW.state='active') THEN
 RAISE EXCEPTION 'Authorization terms immutable; closed grants cannot reactivate' USING ERRCODE='23514'; END IF;
 RETURN NEW; END $$""",
"""CREATE TRIGGER rg_authorization_guard BEFORE UPDATE ON model_cost_authorizations FOR EACH ROW EXECUTE FUNCTION rg_authorization_guard()""",
"""CREATE OR REPLACE FUNCTION rg_owner_guard() RETURNS trigger LANGUAGE plpgsql AS $$ DECLARE owner_id uuid; BEGIN
 IF TG_TABLE_NAME='execution_plans' THEN
  SELECT user_id INTO owner_id FROM runs WHERE id=NEW.coordinator_run_id;
 ELSIF TG_TABLE_NAME IN ('plan_step_executions','execution_plan_revisions') THEN
  SELECT user_id INTO owner_id FROM execution_plans WHERE id=NEW.plan_id;
 ELSIF TG_TABLE_NAME='expert_dispatches' THEN
  SELECT user_id INTO owner_id FROM runs WHERE id=NEW.coordinator_run_id;
 ELSIF TG_TABLE_NAME='model_call_reservations' AND NEW.authorization_id IS NULL THEN
  IF NEW.context_kind='offline_batch' OR NEW.automation_occurrence_id IS NOT NULL OR NEW.automation_definition_id IS NOT NULL THEN
   RAISE EXCEPTION 'Background model grant required' USING ERRCODE='23514'; END IF;
  SELECT id INTO owner_id FROM users WHERE id=NEW.user_id AND status='active';
 ELSE SELECT user_id INTO owner_id FROM model_cost_authorizations WHERE id=NEW.authorization_id; END IF;
 IF owner_id IS NULL OR owner_id<>NEW.user_id THEN RAISE EXCEPTION 'Runtime owner mismatch' USING ERRCODE='23514'; END IF;
 RETURN NEW; END $$""",
*[f'CREATE TRIGGER rg_owner_guard BEFORE INSERT OR UPDATE ON {n} FOR EACH ROW EXECUTE FUNCTION rg_owner_guard()'
  for n in ('execution_plans','execution_plan_revisions','plan_step_executions','expert_dispatches','model_call_reservations')],
"""CREATE OR REPLACE FUNCTION rg_frozen_input_guard() RETURNS trigger LANGUAGE plpgsql AS $$ DECLARE allowed text[]; BEGIN
 IF TG_TABLE_NAME='expert_profile_revisions' THEN allowed=ARRAY['publication_state','state_version','published_at','withdrawn_at'];
 ELSIF TG_TABLE_NAME='expert_dispatches' THEN allowed=ARRAY['slot_released_at'];
 ELSIF TG_TABLE_NAME='model_call_reservations' THEN allowed=ARRAY['state','dispatch_started_at','settled_at','invocation_id','settlement_version','outcome_evidence_ref'];
 ELSE allowed=ARRAY['state','epoch','row_version','eligible_failure_streak','recovery_failure_count','cooldown_seconds','opened_at','retry_at','rate_limited_until','config_state','disabled_at','disabled_reason','probe_permit_id','last_transition_at','last_outcome_code','updated_at']; END IF;
 IF (to_jsonb(NEW)-allowed) IS DISTINCT FROM (to_jsonb(OLD)-allowed) THEN RAISE EXCEPTION 'Runtime input is immutable' USING ERRCODE='23514'; END IF;
 IF TG_TABLE_NAME='model_call_reservations' AND (to_jsonb(OLD)->>'state') IN ('settled','released_not_sent') AND (to_jsonb(NEW)->>'state')<>(to_jsonb(OLD)->>'state') THEN
 RAISE EXCEPTION 'Reservation is terminal' USING ERRCODE='23514'; END IF;
 RETURN NEW; END $$""",
*[f'CREATE TRIGGER rg_frozen_input BEFORE UPDATE ON {n} FOR EACH ROW EXECUTE FUNCTION rg_frozen_input_guard()'
  for n in ('expert_profile_revisions','expert_dispatches','model_call_reservations','dependency_circuits')],
"""CREATE OR REPLACE FUNCTION rg_permit_guard() RETURNS trigger LANGUAGE plpgsql AS $$ DECLARE circuit dependency_circuits; BEGIN
 SELECT * INTO circuit FROM dependency_circuits WHERE id=NEW.circuit_id;
 IF NEW.reservation_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM model_call_reservations r WHERE r.id=NEW.reservation_id AND r.call_id=NEW.call_id) THEN
 RAISE EXCEPTION 'Permit and reservation call mismatch' USING ERRCODE='23514'; END IF;
 IF NEW.model_invocation_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM model_invocations m WHERE m.id=NEW.model_invocation_id AND m.call_id=NEW.call_id) THEN
 RAISE EXCEPTION 'Permit and invocation call mismatch' USING ERRCODE='23514'; END IF;
 IF NEW.permit_kind='probe' AND NEW.state IN ('admitted','sending') AND
  (circuit.state<>'half_open' OR circuit.probe_permit_id IS DISTINCT FROM NEW.id OR circuit.epoch<>NEW.circuit_epoch) THEN
 RAISE EXCEPTION 'Probe circuit closure mismatch' USING ERRCODE='23514'; END IF;
 RETURN NEW; END $$""",
"""CREATE CONSTRAINT TRIGGER rg_permit_guard AFTER INSERT OR UPDATE ON dependency_call_permits DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION rg_permit_guard()""",
"""CREATE OR REPLACE FUNCTION rg_grant_approval_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM governance_audit_events e WHERE e.id=NEW.approval_event_id
  AND e.owner_user_id=NEW.user_id AND e.action='model_cost.authorize' AND e.outcome='applied'
  AND e.subject_id=NEW.id AND e.snapshot_sha256=NEW.authorized_payload_sha256) THEN
 RAISE EXCEPTION 'Authorization lacks exact approval' USING ERRCODE='23514'; END IF;
 RETURN NEW; END $$""",
"""CREATE CONSTRAINT TRIGGER rg_grant_approval_guard AFTER INSERT OR UPDATE ON model_cost_authorizations DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION rg_grant_approval_guard()""",
"""CREATE OR REPLACE FUNCTION rg_dispatch_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM runs child JOIN runs parent ON parent.id=NEW.coordinator_run_id
  JOIN plan_step_executions s ON s.id=NEW.plan_step_execution_id JOIN execution_plans p ON p.id=s.plan_id
  WHERE child.id=NEW.child_run_id AND child.operation_id=NEW.child_operation_id
  AND child.parent_run_id=parent.id AND child.user_id=NEW.user_id AND parent.user_id=NEW.user_id
  AND child.conversation_id=parent.conversation_id AND child.requirement_revision_id=parent.requirement_revision_id
  AND child.deadline_at=parent.deadline_at AND child.run_kind='expert' AND child.expert_depth=1
  AND s.coordinator_run_id=parent.id AND s.user_id=NEW.user_id AND p.coordinator_run_id=parent.id
  AND s.child_run_id=child.id AND s.input_manifest_sha256=NEW.input_sha256) THEN
 RAISE EXCEPTION 'Expert dispatch closure mismatch' USING ERRCODE='23514'; END IF;
 RETURN NEW; END $$""",
"""CREATE CONSTRAINT TRIGGER rg_dispatch_guard AFTER INSERT OR UPDATE ON expert_dispatches DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION rg_dispatch_guard()""",
]

# Root migration applies this after dropping the old three-context check and
# adding new columns, before making context_kind NOT NULL. No legacy call is
# rewritten into a fresh authorization/reservation.
INVOCATION_CONTEXT_BACKFILL_SQL = """UPDATE model_invocations SET context_kind=CASE
 WHEN run_id IS NOT NULL THEN 'run' WHEN routing_decision_id IS NOT NULL THEN 'conversation_turn'
 ELSE 'offline_batch' END WHERE context_kind IS NULL"""

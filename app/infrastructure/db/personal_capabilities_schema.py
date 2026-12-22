"""P1 personal method/automation/governance schema; registration has no I/O."""
import hashlib
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB, ARRAY

PERSONAL_TABLE_NAMES = ('skills','skill_revisions','skill_publications','run_skill_bindings',
    'automation_definitions','automation_revisions','automation_occurrences','automation_reports',
    'notifications','role_assignments','governance_audit_events')


def register_personal(metadata):
    if 'skills' in metadata.tables:
        return {n:metadata.tables[n] for n in PERSONAL_TABLE_NAMES}
    out = {}
    def c(n,t=sa.Text,nullable=False,default=None):
        return sa.Column(n,t,nullable=nullable,server_default=default)
    def u(n,nullable=False): return c(n,UUID(as_uuid=True),nullable)
    def dt(n,nullable=False,now=False): return c(n,sa.DateTime(timezone=True),nullable,sa.func.now() if now else None)
    def j(n,nullable=False,array=False): return c(n,JSONB,nullable,sa.text("'[]'::jsonb" if array else "'{}'::jsonb"))
    def arr(n): return c(n,ARRAY(sa.Text),default=sa.text("'{}'::text[]"))
    def fk(cols,target,refs=None):
        if isinstance(cols,str):cols=[cols]
        return sa.ForeignKeyConstraint(cols,[target+'.'+r for r in (refs or ['id'])],
            deferrable=True,initially='DEFERRED',ondelete='RESTRICT',use_alter=True)
    def ck(sql,n):return sa.CheckConstraint(sql,name=n)
    def enum(n,values,default=None):return [c(n,default=default),ck(n+' IN ('+','.join(repr(v) for v in values.split())+')',n+'_enum')]
    def owner():return [u('user_id'),fk('user_id','users')]
    def sha(n,nullable=False):return [c(n,sa.String(64),nullable),ck(f"{n} IS NULL OR {n} ~ '^[0-9a-f]{{64}}$'",n+'_sha')]
    def table(name,*cols):
        t=sa.Table(name,metadata,sa.Column('id',UUID(as_uuid=True),primary_key=True),dt('created_at',now=True),*cols)
        out[name]=t
        # Existing metadata naming convention otherwise collides on composite UNIQUE.
        for constraint in t.constraints:
            if isinstance(constraint,(sa.UniqueConstraint,sa.ForeignKeyConstraint)):
                prefix='uq' if isinstance(constraint,sa.UniqueConstraint) else 'fk'
                key='_'.join(constraint.columns.keys())
                full=prefix+'_personal_'+name+'_'+key
                if prefix=='fk': full+='_'+constraint.elements[0].target_fullname.split('.')[0]
                constraint.name=full if len(full)<=63 else full[:50]+'_'+hashlib.sha256(full.encode()).hexdigest()[:12]
        return t

    table('skills',*enum('owner_kind','user platform'),u('owner_user_id',True),fk('owner_user_id','users'),
        u('created_by_user_id'),fk('created_by_user_id','users'),*enum('state','draft active paused blocked deleted','draft'),
        u('latest_revision_id',True),u('active_revision_id',True),
        fk(['id','latest_revision_id'],'skill_revisions',['skill_id','id']),
        fk(['id','active_revision_id'],'skill_revisions',['skill_id','id']),
        c('lock_version',sa.BigInteger,default='1'),dt('updated_at',now=True),dt('deleted_at',True),
        ck("(owner_kind='user' AND owner_user_id IS NOT NULL) OR (owner_kind='platform' AND owner_user_id IS NULL)",'owner_shape'),
        ck("lock_version>0 AND (state<>'deleted' OR deleted_at IS NOT NULL)",'control_valid'))
    table('skill_revisions',u('skill_id'),fk('skill_id','skills'),c('revision_number',sa.Integer),c('schema_version'),
        c('title',nullable=True),c('summary',nullable=True),c('body_markdown',nullable=True),arr('domain_keys'),arr('capability_keys'),arr('tags'),arr('keywords'),
        j('applicability'),j('evidence_requirements'),j('stop_conditions'),c('source_kind'),j('source_refs',array=True),
        u('source_publication_id',True),fk('source_publication_id','skill_publications'),
        u('copied_from_revision_id',True),fk('copied_from_revision_id','skill_revisions'),
        *sha('content_sha256'),*sha('input_hash'),u('created_by_user_id'),fk('created_by_user_id','users'),
        u('source_operation_id'),fk('source_operation_id','operations'),dt('redacted_at',True),
        sa.UniqueConstraint('skill_id','id'),sa.UniqueConstraint('skill_id','revision_number'),
        ck('revision_number>0','revision_positive'),
        ck("redacted_at IS NOT NULL OR (title IS NOT NULL AND summary IS NOT NULL AND body_markdown IS NOT NULL AND cardinality(domain_keys)>0 AND cardinality(capability_keys)>0)",'content_present'),
        ck("source_kind IN ('manual','conversation_extract','publication_copy','platform_authored')",'source_kind_valid'))
    table('skill_publications',u('skill_id'),u('revision_id'),fk(['skill_id','revision_id'],'skill_revisions',['skill_id','id']),
        *enum('channel','platform community'),c('publication_number',sa.Integer),j('snapshot'),*sha('snapshot_sha256'),*sha('source_revision_sha256'),
        *enum('state','submitted approved published rejected withdrawn blocked','submitted'),c('is_current',sa.Boolean,default='false'),
        u('submitted_by_user_id'),fk('submitted_by_user_id','users'),dt('submitted_at',now=True),
        u('review_event_id',True),fk('review_event_id','governance_audit_events'),j('evaluation_manifest'),
        c('lock_version',sa.BigInteger,default='1'),dt('published_at',True),dt('withdrawn_at',True),dt('blocked_at',True),
        c('withdrawal_reason_code',nullable=True),c('block_reason_code',nullable=True),
        u('supersedes_publication_id',True),fk('supersedes_publication_id','skill_publications'),
        sa.UniqueConstraint('skill_id','channel','publication_number'),
        ck("NOT is_current OR state='published'",'current_published'),ck('publication_number>0 AND lock_version>0','version_positive'),
        ck("state NOT IN ('approved','published') OR review_event_id IS NOT NULL",'approval_required'))
    table('run_skill_bindings',u('run_id'),*owner(),fk(['run_id','user_id'],'runs',['id','user_id']),
        u('skill_id'),u('revision_id'),fk(['skill_id','revision_id'],'skill_revisions',['skill_id','id']),
        u('publication_id',True),fk('publication_id','skill_publications'),c('selection_origin'),*sha('content_sha256'),
        *sha('applicability_fingerprint'),c('policy_version'),c('binding_epoch',sa.Integer,default='1'),
        *enum('load_state','selected loaded skipped blocked','selected'),dt('selected_at',now=True),dt('last_checked_at',now=True),dt('loaded_at',True),
        c('reason_code'),u('source_message_id',True),fk('source_message_id','messages'),j('metadata'),
        sa.UniqueConstraint('run_id','binding_epoch','skill_id'),ck('binding_epoch>0','epoch_positive'))
    table('governance_audit_events',*enum('actor_kind','user service bootstrap'),u('actor_user_id',True),fk('actor_user_id','users'),
        c('service_principal',nullable=True),c('actor_key'),u('owner_user_id',True),fk('owner_user_id','users'),
        c('action'),c('subject_type'),u('subject_id'),*sha('snapshot_sha256',True),c('permission_registry_version'),
        c('expected_subject_version',sa.BigInteger,True),c('before_version',sa.BigInteger,True),c('after_version',sa.BigInteger,True),
        u('case_id',True),c('case_version',sa.BigInteger,True),*enum('outcome','applied denied conflict noop'),
        c('reason_code',nullable=True),c('request_id'),c('idempotency_key'),*sha('request_sha256'),j('payload'),
        sa.UniqueConstraint('actor_key','action','idempotency_key'),
        ck("(actor_kind='user' AND actor_user_id IS NOT NULL AND service_principal IS NULL) OR (actor_kind IN ('service','bootstrap') AND actor_user_id IS NULL AND service_principal IS NOT NULL)",'actor_shape'),
        ck('(case_id IS NULL AND case_version IS NULL) OR (case_id IS NOT NULL AND case_version>0)','case_shape'))
    table('role_assignments',*owner(),c('role_key'),c('permission_registry_version'),u('granted_by_user_id',True),fk('granted_by_user_id','users'),
        u('grant_event_id'),fk('grant_event_id','governance_audit_events'),dt('granted_at',now=True),dt('expires_at',True),dt('revoked_at',True),
        u('revoked_by_user_id',True),fk('revoked_by_user_id','users'),u('revoke_event_id',True),fk('revoke_event_id','governance_audit_events'),
        c('version',sa.BigInteger,default='1'),sa.UniqueConstraint('grant_event_id'),sa.UniqueConstraint('revoke_event_id'),
        ck('granted_by_user_id IS NULL OR granted_by_user_id<>user_id','no_self_grant'),
        ck('expires_at IS NULL OR expires_at>granted_at','expiry_valid'),ck('version>0','version_positive'),
        ck('(revoked_at IS NULL AND revoked_by_user_id IS NULL AND revoke_event_id IS NULL) OR (revoked_at>=granted_at AND revoked_by_user_id IS NOT NULL AND revoke_event_id IS NOT NULL)','revocation_shape'))
    table('automation_definitions',*owner(),u('conversation_id',True),fk(['conversation_id','user_id'],'conversations',['id','user_id']),
        u('task_id',True),fk('task_id','conversation_tasks'),c('name'),*enum('state','draft enabled paused needs_action completed deleted','draft'),
        c('state_reason',nullable=True),u('current_revision_id',True),
        fk(['current_revision_id','id','user_id'],'automation_revisions',['id','definition_id','user_id']),j('cost_period_policy'),
        c('control_epoch',sa.BigInteger,default='1'),c('row_version',sa.BigInteger,default='1'),dt('next_scheduled_for_at',True),dt('evaluated_through_at',True),
        u('active_occurrence_id',True),fk(['active_occurrence_id','id','user_id'],'automation_occurrences',['id','definition_id','user_id']),dt('updated_at',now=True),dt('deleted_at',True),
        sa.UniqueConstraint('id','user_id'),sa.UniqueConstraint('id','user_id','conversation_id'),
        ck('control_epoch>0 AND row_version>0','versions_positive'))
    table('automation_revisions',u('definition_id'),*owner(),fk(['definition_id','user_id'],'automation_definitions',['id','user_id']),
        c('revision_number',sa.Integer),u('parent_revision_id',True),fk('parent_revision_id','automation_revisions'),c('schema_version'),
        c('intent_kind'),c('instructions'),c('target_mode'),j('target_refs'),u('fixed_requirement_revision_id',True),fk('fixed_requirement_revision_id','requirement_revisions'),
        u('fixed_build_version_id',True),fk('fixed_build_version_id','build_versions'),u('skill_id',True),u('skill_revision_id',True),
        fk(['skill_id','skill_revision_id'],'skill_revisions',['skill_id','id']),u('skill_publication_id',True),fk('skill_publication_id','skill_publications'),
        *sha('skill_content_sha256',True),c('schedule_kind'),c('timezone'),c('tzdb_version'),dt('once_at',True),c('local_time',sa.Time,True),
        c('weekdays',ARRAY(sa.SmallInteger),default=sa.text("'{}'::smallint[]")),dt('starts_at'),dt('ends_at'),dt('effective_from_at'),
        c('dst_gap_policy'),c('dst_fold_policy'),c('misfire_policy'),c('catchup_window_seconds',sa.Integer),c('max_catchup_count',sa.SmallInteger),
        c('execution_timeout_seconds',sa.Integer),c('max_attempts',sa.SmallInteger),c('retry_policy_version'),j('notification_policy'),j('price_rule',True),
        j('permission_binding'),u('consent_event_id',True),fk('consent_event_id','governance_audit_events'),
        u('model_cost_authorization_id',True),fk('model_cost_authorization_id','model_cost_authorizations'),
        c('single_execution_cost_limit',sa.Numeric(24,8)),c('period_cost_limit',sa.Numeric(24,8)),c('lifetime_cost_limit',sa.Numeric(24,8)),c('cost_currency',sa.String(3)),
        *sha('input_sha256'),u('created_by_operation_id'),fk('created_by_operation_id','operations'),j('payload'),
        sa.UniqueConstraint('definition_id','revision_number'),sa.UniqueConstraint('id','definition_id','user_id'),
        ck('revision_number>0 AND ends_at>starts_at AND execution_timeout_seconds BETWEEN 1 AND 90 AND max_attempts BETWEEN 1 AND 3','bounds'),
        ck("dst_gap_policy='skip' AND dst_fold_policy='earlier_only' AND max_catchup_count IN (0,1) AND catchup_window_seconds BETWEEN 0 AND 86400",'schedule_policy'),
        ck("(schedule_kind='once' AND once_at IS NOT NULL AND local_time IS NULL AND cardinality(weekdays)=0 AND once_at>=starts_at AND once_at<ends_at) OR (schedule_kind='daily' AND once_at IS NULL AND local_time IS NOT NULL AND cardinality(weekdays)=0) OR (schedule_kind='weekly' AND once_at IS NULL AND local_time IS NOT NULL AND cardinality(weekdays)>0 AND weekdays <@ ARRAY[1,2,3,4,5,6,7]::smallint[])",'schedule_shape'),
        ck('single_execution_cost_limit>=0 AND period_cost_limit>=single_execution_cost_limit AND lifetime_cost_limit>=period_cost_limit','cost_bounds'))
    table('automation_occurrences',u('definition_id'),*owner(),fk(['definition_id','user_id'],'automation_definitions',['id','user_id']),
        dt('scheduled_for'),u('revision_id'),fk(['revision_id','definition_id','user_id'],'automation_revisions',['id','definition_id','user_id']),
        c('accepted_control_epoch',sa.BigInteger),u('consent_event_id'),fk('consent_event_id','governance_audit_events'),
        c('trigger_kind'),c('local_schedule_label'),c('fold',sa.SmallInteger,True),u('operation_id'),fk('operation_id','operations'),
        u('run_id',True),fk(['run_id','user_id'],'runs',['id','user_id']),
        *enum('state','queued running succeeded no_change skipped blocked failed cancelled'),c('reason_code',nullable=True),
        j('input_manifest'),*sha('input_sha256'),dt('accepted_at'),dt('deadline_at'),dt('finished_at',True),
        u('report_id',True),fk('report_id','automation_reports'),j('error_detail',True),
        sa.UniqueConstraint('definition_id','scheduled_for'),sa.UniqueConstraint('id','definition_id','user_id'),sa.UniqueConstraint('operation_id'),sa.UniqueConstraint('run_id'),
        ck("state IN ('queued','running') OR finished_at IS NOT NULL",'terminal_time'))
    table('automation_reports',u('occurrence_id'),u('definition_id'),*owner(),
        fk(['occurrence_id','definition_id','user_id'],'automation_occurrences',['id','definition_id','user_id']),
        *enum('result_kind','changed no_change reminder blocked failed skipped cancelled'),c('public_summary'),j('result_payload'),
        u('candidate_build_version_id',True),fk(['candidate_build_version_id','user_id'],'build_versions',['id','user_id']),u('baseline_report_id',True),
        fk(['baseline_report_id','definition_id','user_id'],'automation_reports',['id','definition_id','user_id']),
        j('evidence_manifest'),*sha('report_sha256'),dt('generated_at'),c('outdated_at_commit',sa.Boolean,default='false'),dt('retained_until',True),
        sa.UniqueConstraint('occurrence_id'),sa.UniqueConstraint('id','definition_id','user_id'))
    table('notifications',*owner(),u('definition_id',True),fk('definition_id','automation_definitions'),u('occurrence_id',True),fk('occurrence_id','automation_occurrences'),
        u('report_id',True),fk(['report_id','definition_id','user_id'],'automation_reports',['id','definition_id','user_id']),c('kind'),c('dedup_key'),j('payload'),
        *enum('state','pending available read suppressed','pending'),dt('delivered_at',True),dt('read_at',True),c('suppressed_reason',nullable=True),
        sa.UniqueConstraint('user_id','dedup_key'))
    sa.Index('uq_skill_publications_current',out['skill_publications'].c.skill_id,out['skill_publications'].c.channel,unique=True,
        postgresql_where=sa.text("state='published' AND is_current"))
    sa.Index('uq_live_role_assignment',out['role_assignments'].c.user_id,out['role_assignments'].c.role_key,unique=True,
        postgresql_where=sa.text('revoked_at IS NULL'))
    sa.Index('uq_governance_case_version',out['governance_audit_events'].c.case_id,out['governance_audit_events'].c.case_version,unique=True,
        postgresql_where=sa.text('case_id IS NOT NULL'))
    for name,fields in [('skills',['owner_user_id','state']),('skill_publications',['channel','state','is_current']),
        ('automation_definitions',['user_id','state']),('automation_definitions',['next_scheduled_for_at']),
        ('automation_occurrences',['user_id','state','deadline_at']),('automation_reports',['user_id','generated_at']),
        ('notifications',['user_id','created_at']),('governance_audit_events',['subject_type','subject_id','created_at'])]:
        full='ix_personal_'+name+'_'+'_'.join(fields)
        index_name=full if len(full)<=63 else full[:50]+'_'+hashlib.sha256(full.encode()).hexdigest()[:12]
        sa.Index(index_name,*[out[name].c[x] for x in fields])
    return out


PERSONAL_GUARD_DDL = (
"""CREATE OR REPLACE FUNCTION personal_approval_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_TABLE_NAME='skill_publications' THEN
 IF NEW.state IN ('approved','published') THEN
  IF NOT EXISTS(SELECT 1 FROM governance_audit_events e WHERE e.id=NEW.review_event_id
   AND e.action='skill.publication.approve' AND e.subject_type='skill_publication'
   AND e.subject_id=NEW.id AND e.snapshot_sha256=NEW.snapshot_sha256 AND e.outcome='applied')
  THEN RAISE EXCEPTION 'publication approval mismatch' USING ERRCODE='23514'; END IF;
 END IF;
 ELSIF TG_TABLE_NAME='automation_revisions' THEN
 IF NEW.consent_event_id IS NOT NULL THEN
  IF NOT EXISTS(SELECT 1 FROM governance_audit_events e WHERE e.id=NEW.consent_event_id
   AND e.action='automation.authorization.approve' AND e.subject_type='automation_revision'
   AND e.subject_id=NEW.id AND e.owner_user_id=NEW.user_id AND e.snapshot_sha256=NEW.input_sha256 AND e.outcome='applied')
  THEN RAISE EXCEPTION 'automation consent mismatch' USING ERRCODE='23514'; END IF;
 END IF;
 END IF;
 RETURN NEW;
END $$""",
"""CREATE CONSTRAINT TRIGGER personal_publication_approval AFTER INSERT OR UPDATE ON skill_publications
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION personal_approval_guard()""",
"""CREATE CONSTRAINT TRIGGER personal_automation_consent AFTER INSERT OR UPDATE ON automation_revisions
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION personal_approval_guard()""",
"""CREATE OR REPLACE FUNCTION personal_immutable_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE allowed text[];
BEGIN
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'personal revision or audit is immutable' USING ERRCODE='23514'; END IF;
 IF TG_TABLE_NAME='skill_revisions' THEN
  allowed=ARRAY['title','summary','body_markdown','domain_keys','capability_keys','tags','keywords',
    'applicability','evidence_requirements','stop_conditions','source_refs','redacted_at'];
  IF OLD.redacted_at IS NULL AND NEW.redacted_at IS NOT NULL
   AND EXISTS(SELECT 1 FROM skills WHERE id=OLD.skill_id AND state='deleted')
   AND to_jsonb(NEW)-allowed=to_jsonb(OLD)-allowed
   AND NEW.title IS NULL AND NEW.summary IS NULL AND NEW.body_markdown IS NULL
   AND cardinality(NEW.domain_keys)=0 AND cardinality(NEW.capability_keys)=0
   AND cardinality(NEW.tags)=0 AND cardinality(NEW.keywords)=0
   AND NEW.applicability='{}'::jsonb AND NEW.evidence_requirements='{}'::jsonb
   AND NEW.stop_conditions='{}'::jsonb AND NEW.source_refs='[]'::jsonb THEN RETURN NEW; END IF;
 END IF;
 RAISE EXCEPTION 'personal revision or audit is immutable' USING ERRCODE='23514';
END $$""",
*[f"CREATE TRIGGER personal_immutable_{name} BEFORE UPDATE OR DELETE ON {name} FOR EACH ROW EXECUTE FUNCTION personal_immutable_guard()"
  for name in ('skill_revisions','automation_revisions','automation_reports','governance_audit_events')],
"""CREATE OR REPLACE FUNCTION personal_publication_identity_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' OR (TG_OP='UPDATE' AND
  (to_jsonb(NEW)-ARRAY['state','is_current','review_event_id','lock_version','published_at','withdrawn_at','blocked_at','withdrawal_reason_code','block_reason_code'])
  IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['state','is_current','review_event_id','lock_version','published_at','withdrawn_at','blocked_at','withdrawal_reason_code','block_reason_code']))
 THEN RAISE EXCEPTION 'publication snapshot is immutable' USING ERRCODE='23514'; END IF;
 IF TG_OP='UPDATE' AND NEW.lock_version<>OLD.lock_version+1 THEN
  RAISE EXCEPTION 'publication requires exact CAS increment' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
"""CREATE TRIGGER personal_publication_identity BEFORE UPDATE OR DELETE ON skill_publications
 FOR EACH ROW EXECUTE FUNCTION personal_publication_identity_guard()""",
"""CREATE OR REPLACE FUNCTION personal_graph_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_TABLE_NAME='skill_revisions' THEN
  IF (NEW.source_kind='publication_copy') IS DISTINCT FROM (NEW.source_publication_id IS NOT NULL AND NEW.copied_from_revision_id IS NOT NULL)
  OR (NEW.source_kind<>'publication_copy' AND (NEW.source_publication_id IS NOT NULL OR NEW.copied_from_revision_id IS NOT NULL)) THEN
   RAISE EXCEPTION 'copy source identity missing' USING ERRCODE='23514'; END IF;
  IF NEW.source_publication_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM skill_publications p
   WHERE p.id=NEW.source_publication_id AND p.revision_id=NEW.copied_from_revision_id) THEN
   RAISE EXCEPTION 'copy source mismatch' USING ERRCODE='23514'; END IF;
 ELSIF TG_TABLE_NAME='skill_publications' THEN
  IF NOT EXISTS(SELECT 1 FROM skills s JOIN skill_revisions r ON r.skill_id=s.id
   WHERE s.id=NEW.skill_id AND r.id=NEW.revision_id AND r.content_sha256=NEW.source_revision_sha256
   AND ((s.owner_kind='platform' AND NEW.channel='platform') OR (s.owner_kind='user' AND NEW.channel='community'))) THEN
   RAISE EXCEPTION 'publication root/channel mismatch' USING ERRCODE='23514'; END IF;
 ELSIF TG_TABLE_NAME='role_assignments' THEN
  IF NOT EXISTS(SELECT 1 FROM governance_audit_events e WHERE e.id=NEW.grant_event_id AND e.subject_id=NEW.id
   AND e.action='access.role.grant' AND e.outcome='applied' AND e.owner_user_id=NEW.user_id
   AND ((NEW.granted_by_user_id IS NOT NULL AND e.actor_user_id=NEW.granted_by_user_id)
    OR (NEW.granted_by_user_id IS NULL AND e.actor_kind='bootstrap'))) THEN
   RAISE EXCEPTION 'role grant audit mismatch' USING ERRCODE='23514'; END IF;
  IF NEW.revoke_event_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM governance_audit_events e
   WHERE e.id=NEW.revoke_event_id AND e.subject_id=NEW.id AND e.action='access.role.revoke'
   AND e.outcome='applied' AND e.actor_user_id=NEW.revoked_by_user_id) THEN
   RAISE EXCEPTION 'role revoke audit mismatch' USING ERRCODE='23514'; END IF;
 ELSIF TG_TABLE_NAME='run_skill_bindings' THEN
  IF NOT EXISTS(SELECT 1 FROM skills s JOIN skill_revisions r ON r.skill_id=s.id WHERE s.id=NEW.skill_id AND r.id=NEW.revision_id
   AND ((NEW.publication_id IS NULL AND s.owner_user_id=NEW.user_id AND r.content_sha256=NEW.content_sha256)
     OR EXISTS(SELECT 1 FROM skill_publications p WHERE p.id=NEW.publication_id AND p.skill_id=s.id
       AND p.revision_id=r.id AND p.snapshot_sha256=NEW.content_sha256))) THEN
   RAISE EXCEPTION 'run method reference mismatch' USING ERRCODE='23514'; END IF;
 ELSIF TG_TABLE_NAME='automation_definitions' THEN
  IF NEW.task_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM conversation_tasks t
   WHERE t.id=NEW.task_id AND t.user_id=NEW.user_id AND t.conversation_id=NEW.conversation_id) THEN
   RAISE EXCEPTION 'automation task owner mismatch' USING ERRCODE='23514'; END IF;
  IF NEW.state='enabled' AND NOT EXISTS(SELECT 1 FROM automation_revisions r WHERE r.id=NEW.current_revision_id
   AND r.definition_id=NEW.id AND r.user_id=NEW.user_id AND r.consent_event_id IS NOT NULL) THEN
   RAISE EXCEPTION 'enabled automation requires approved exact revision' USING ERRCODE='23514'; END IF;
 END IF;
 RETURN NEW;
END $$""",
*[f"CREATE CONSTRAINT TRIGGER personal_graph_{name} AFTER INSERT OR UPDATE ON {name} DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION personal_graph_guard()"
  for name in ('skill_revisions','skill_publications','role_assignments','run_skill_bindings','automation_definitions')],
"""CREATE OR REPLACE FUNCTION personal_binding_identity_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' OR to_jsonb(NEW)-ARRAY['load_state','last_checked_at','loaded_at','reason_code']
  IS DISTINCT FROM to_jsonb(OLD)-ARRAY['load_state','last_checked_at','loaded_at','reason_code'] THEN
  RAISE EXCEPTION 'method binding identity is immutable' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
"""CREATE TRIGGER personal_binding_identity BEFORE UPDATE OR DELETE ON run_skill_bindings
 FOR EACH ROW EXECUTE FUNCTION personal_binding_identity_guard()""",
"""CREATE OR REPLACE FUNCTION personal_occurrence_identity_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' OR to_jsonb(NEW)-ARRAY['run_id','state','reason_code','finished_at','report_id','error_detail']
  IS DISTINCT FROM to_jsonb(OLD)-ARRAY['run_id','state','reason_code','finished_at','report_id','error_detail']
  OR OLD.run_id IS NOT NULL AND NEW.run_id IS DISTINCT FROM OLD.run_id THEN
  RAISE EXCEPTION 'automation occurrence inputs are immutable' USING ERRCODE='23514'; END IF;
 IF OLD.state NOT IN ('queued','running') AND NEW IS DISTINCT FROM OLD THEN
  RAISE EXCEPTION 'automation occurrence is terminal' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
"""CREATE TRIGGER personal_occurrence_identity BEFORE UPDATE OR DELETE ON automation_occurrences
 FOR EACH ROW EXECUTE FUNCTION personal_occurrence_identity_guard()""",
)

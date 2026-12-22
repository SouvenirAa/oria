"""r13 owned identity extensions. Registration is in-memory; migrations own all I/O."""
import sqlalchemy as sa
import hashlib
from sqlalchemy.dialects.postgresql import JSONB, UUID

TABLE_NAMES = ('user_preference_revisions', 'user_preference_events')


def register_identity(metadata):
    new_foreign_keys = []
    def col(name, typ=sa.Text, null=False, default=None):
        return sa.Column(name, typ, nullable=null, server_default=default)
    def uid(name, null=False):
        return col(name, UUID(as_uuid=True), null)
    def stamp(name, null=False):
        return col(name, sa.DateTime(timezone=True), null, None if null else sa.func.now())
    def js(name, null=False):
        return col(name, JSONB(none_as_null=True), null, None if null else sa.text("'{}'::jsonb"))
    def fk(cols, target, refs):
        constraint = sa.ForeignKeyConstraint(cols, [target+'.'+r for r in refs], ondelete='RESTRICT', deferrable=True, initially='DEFERRED', use_alter=True)
        new_foreign_keys.append(constraint)
        return constraint
    def add(table, *columns):
        for column in columns:
            if column.name not in table.c:
                table.append_column(column)
    if TABLE_NAMES[0] in metadata.tables:
        return {name: metadata.tables[name] for name in TABLE_NAMES}
    users = metadata.tables['users']
    add(users, col('preference_profile_revision', sa.BigInteger, default='0'))
    conv = metadata.tables['conversations']
    add(conv, uid('first_message_id', True), col('first_client_message_id', null=True),
        col('title_source', default='fallback'), col('title_status', default='fallback'),
        col('title_revision', sa.BigInteger, default='1'), uid('title_source_message_id', True),
        uid('title_generation_operation_id', True), col('title_input_hash', sa.String(64), True))
    conv.append_constraint(sa.UniqueConstraint('user_id', 'first_client_message_id', name='uq_identity_first_send'))
    conv.append_constraint(fk(['first_message_id', 'id', 'user_id'], 'messages', ['id', 'conversation_id', 'user_id']))
    conv.append_constraint(fk(['title_source_message_id', 'id', 'user_id'], 'messages', ['id', 'conversation_id', 'user_id']))
    conv.append_constraint(fk(['title_generation_operation_id', 'user_id'], 'operations', ['id', 'user_id']))
    conv.append_constraint(sa.CheckConstraint("title_source IN ('fallback','model','user') AND title_status IN ('fallback','pending','ready') AND title_revision>0", name='identity_title_state'))
    ops = metadata.tables['operations']
    add(ops, col('scope_kind', default='task'), uid('conversation_id', True), uid('source_message_id', True),
        col('actor_type', default='human'), uid('actor_ref', True), col('effect_policy', default='apply_current'))
    ops.append_constraint(fk(['conversation_id', 'user_id'], 'conversations', ['id', 'user_id']))
    ops.append_constraint(fk(['source_message_id', 'user_id'], 'messages', ['id', 'user_id']))
    ops.append_constraint(sa.CheckConstraint("scope_kind IN ('account','conversation','task') AND actor_type IN ('human','automation','system') AND effect_policy IN ('apply_current','save_only','control_only')", name='identity_operation_scope'))
    sa.Index('uq_identity_continue_message', ops.c.user_id, ops.c.task_id, ops.c.source_message_id,
        unique=True, postgresql_where=sa.text("operation_type='continue' AND source_message_id IS NOT NULL"))
    runs = metadata.tables['runs']
    add(runs, uid('root_run_id', True), uid('resume_from_run_id', True), js('resume_checkpoint_ref', True), col('continuation_reason', null=True))
    runs.append_constraint(fk(['root_run_id', 'user_id'], 'runs', ['id', 'user_id']))
    runs.append_constraint(fk(['resume_from_run_id', 'user_id'], 'runs', ['id', 'user_id']))
    runs.append_constraint(sa.CheckConstraint('resume_from_run_id IS NULL OR resume_from_run_id<>id', name='identity_resume_not_self'))
    pref = metadata.tables['user_preferences']
    pref.c.preference_key.nullable = True
    pref.c.schema_version.server_default = sa.schema.DefaultClause('preference-v2')
    for constraint in list(pref.constraints):
        if isinstance(constraint, sa.UniqueConstraint) and set(constraint.columns.keys()) == {'user_id', 'preference_key'}:
            pref.constraints.remove(constraint)
        if isinstance(constraint, sa.CheckConstraint) and "state IN" in str(constraint.sqltext):
            pref.constraints.remove(constraint)
    pref.append_constraint(sa.UniqueConstraint('id', 'user_id', name='uq_identity_preference_owner'))
    pref.append_constraint(sa.CheckConstraint("state IN ('active','paused','revoked')", name='identity_preference_state'))
    add(pref, uid('current_revision_id', True))
    sa.Index('uq_identity_legacy_preference_key', pref.c.user_id, pref.c.preference_key,
        unique=True, postgresql_where=pref.c.preference_key.is_not(None))
    revision = sa.Table('user_preference_revisions', metadata,
        uid('id'), stamp('created_at'), uid('preference_id'), uid('user_id'),
        col('revision_number', sa.Integer), col('schema_version', default='preference-fact-v1'),
        col('source_text', null=True), col('statement', null=True), col('source_kind'),
        uid('source_message_id', True), uid('source_operation_id', True), col('source_language'),
        col('scope_kind'), col('domain_key', null=True), js('target_categories', True),
        js('applicability'), col('polarity'), col('strength'), js('normalized_conditions', True),
        col('normalization_version'), js('parser_identity'), uid('exception_of_preference_id', True),
        uid('exception_of_revision_id', True), stamp('redacted_at', True),
        sa.PrimaryKeyConstraint('id'), sa.UniqueConstraint('preference_id', 'revision_number', name='uq_identity_preference_number'),
        sa.UniqueConstraint('preference_id', 'id', 'user_id', name='uq_identity_revision_owner'),
        fk(['preference_id', 'user_id'], 'user_preferences', ['id', 'user_id']),
        fk(['source_message_id', 'user_id'], 'messages', ['id', 'user_id']),
        fk(['source_operation_id', 'user_id'], 'operations', ['id', 'user_id']),
        fk(['exception_of_preference_id', 'exception_of_revision_id', 'user_id'], 'user_preference_revisions', ['preference_id', 'id', 'user_id']),
        sa.CheckConstraint("revision_number>0 AND scope_kind IN ('global','domain') AND polarity IN ('like','avoid') AND strength IN ('soft','required')", name='identity_fact_enums'),
        sa.CheckConstraint("(scope_kind='global' AND domain_key IS NULL) OR (scope_kind='domain' AND domain_key IS NOT NULL)", name='identity_fact_scope'),
        sa.CheckConstraint("source_message_id IS NOT NULL OR source_operation_id IS NOT NULL", name='identity_fact_source'),
        sa.CheckConstraint("target_categories IS NULL OR (jsonb_typeof(target_categories)='array' AND jsonb_array_length(target_categories)>0)", name='identity_target_categories'),
        sa.CheckConstraint("(redacted_at IS NULL AND source_text IS NOT NULL AND statement IS NOT NULL) OR (redacted_at IS NOT NULL AND source_text IS NULL AND statement IS NULL AND normalized_conditions IS NULL)", name='identity_redaction'))
    pref.append_constraint(fk(['id', 'current_revision_id', 'user_id'], 'user_preference_revisions', ['preference_id', 'id', 'user_id']))
    sa.Index('ix_identity_fact_scope', revision.c.user_id, revision.c.scope_kind, revision.c.domain_key)
    events = sa.Table('user_preference_events', metadata,
        uid('id'), stamp('created_at'), uid('user_id'), uid('preference_id'), col('event_type'),
        uid('previous_revision_id', True), uid('new_revision_id', True), uid('operation_id', True),
        uid('source_message_id', True), col('source_hash', sa.String(64)), stamp('occurred_at'),
        sa.PrimaryKeyConstraint('id'),
        fk(['preference_id', 'user_id'], 'user_preferences', ['id', 'user_id']),
        fk(['preference_id', 'previous_revision_id', 'user_id'], 'user_preference_revisions', ['preference_id', 'id', 'user_id']),
        fk(['preference_id', 'new_revision_id', 'user_id'], 'user_preference_revisions', ['preference_id', 'id', 'user_id']),
        fk(['operation_id', 'user_id'], 'operations', ['id', 'user_id']),
        fk(['source_message_id', 'user_id'], 'messages', ['id', 'user_id']),
        sa.CheckConstraint("event_type IN ('create','update','pause','resume','revoke','delete','resolve_conflict')", name='identity_preference_event_kind'))
    for constraint in new_foreign_keys:
        identity = constraint.table.name + '|' + '|'.join(constraint.columns.keys()) + '|' + '|'.join(e.target_fullname for e in constraint.elements)
        label = 'fk_identity_' + constraint.table.name + '_' + '_'.join(constraint.columns.keys())
        constraint.name = label[:48] + '_' + hashlib.sha256(identity.encode()).hexdigest()[:12]
    return {revision.name: revision, events.name: events}


IDENTITY_GUARD_DDL = [
"""CREATE OR REPLACE FUNCTION identity_first_message_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE current_row conversations%ROWTYPE;
BEGIN
 SELECT * INTO current_row FROM conversations WHERE id=NEW.id;
 IF current_row.first_client_message_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM messages m
  WHERE m.id=current_row.first_message_id AND m.conversation_id=current_row.id AND m.user_id=current_row.user_id
  AND m.role='user' AND m.client_message_id=current_row.first_client_message_id) THEN
  RAISE EXCEPTION 'First message ownership must close' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
"""CREATE CONSTRAINT TRIGGER identity_first_message AFTER INSERT OR UPDATE ON conversations
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION identity_first_message_guard()""",
"""CREATE OR REPLACE FUNCTION identity_revision_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Preference identity history is retained' USING ERRCODE='23514'; END IF;
 IF TG_OP='UPDATE' AND (OLD.redacted_at IS NOT NULL OR NEW.redacted_at IS NULL OR
  (to_jsonb(NEW)-ARRAY['source_text','statement','normalized_conditions','parser_identity','redacted_at'])
  IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['source_text','statement','normalized_conditions','parser_identity','redacted_at'])) THEN
  RAISE EXCEPTION 'Preference revisions only allow explicit content redaction' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
"""CREATE TRIGGER identity_revision_immutable BEFORE UPDATE OR DELETE ON user_preference_revisions
FOR EACH ROW EXECUTE FUNCTION identity_revision_guard()""",
"""CREATE OR REPLACE FUNCTION identity_continuation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='UPDATE' AND (NEW.root_run_id,NEW.resume_from_run_id,NEW.resume_checkpoint_ref,NEW.continuation_reason)
 IS DISTINCT FROM (OLD.root_run_id,OLD.resume_from_run_id,OLD.resume_checkpoint_ref,OLD.continuation_reason) THEN
 RAISE EXCEPTION 'Continuation identity is immutable' USING ERRCODE='23514'; END IF;
 IF NEW.resume_from_run_id IS NOT NULL AND (NEW.parent_run_id IS NOT NULL OR NEW.root_run_id IS DISTINCT FROM NEW.id OR
 NOT EXISTS(SELECT 1 FROM runs r WHERE r.id=NEW.resume_from_run_id AND r.user_id=NEW.user_id
 AND r.conversation_id=NEW.conversation_id AND r.task_id=NEW.task_id AND r.state IN ('cancelled','failed'))) THEN
 RAISE EXCEPTION 'Explicit continuation must have a new cancellation root and owned source' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
"""CREATE TRIGGER identity_continue_scope BEFORE INSERT OR UPDATE ON runs FOR EACH ROW EXECUTE FUNCTION identity_continuation_guard()""",
"""CREATE OR REPLACE FUNCTION m2_operation_input_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.input_payload IS DISTINCT FROM OLD.input_payload AND NEW.input_payload='{"redacted":true}'::jsonb
 AND (to_jsonb(NEW)-ARRAY['input_payload','updated_at']) IS NOT DISTINCT FROM (to_jsonb(OLD)-ARRAY['input_payload','updated_at'])
 AND EXISTS(SELECT 1 FROM user_preference_revisions r WHERE r.source_operation_id=OLD.id AND r.user_id=OLD.user_id AND r.redacted_at IS NOT NULL)
 THEN RETURN NEW; END IF;
 IF (NEW.user_id,NEW.operation_type,NEW.input_hash,NEW.input_payload,NEW.input_schema_version,NEW.base_build_version_id,
     NEW.scope_kind,NEW.conversation_id,NEW.task_id,NEW.source_message_id,NEW.actor_type,NEW.actor_ref,NEW.effect_policy)
 IS DISTINCT FROM (OLD.user_id,OLD.operation_type,OLD.input_hash,OLD.input_payload,OLD.input_schema_version,OLD.base_build_version_id,
     OLD.scope_kind,OLD.conversation_id,OLD.task_id,OLD.source_message_id,OLD.actor_type,OLD.actor_ref,OLD.effect_policy)
 OR (OLD.requirement_revision_id IS NOT NULL AND NEW.requirement_revision_id IS DISTINCT FROM OLD.requirement_revision_id) THEN
 RAISE EXCEPTION 'Operation inputs are immutable after acceptance' USING ERRCODE='23514'; END IF;
 RETURN NEW;
END $$""",
]

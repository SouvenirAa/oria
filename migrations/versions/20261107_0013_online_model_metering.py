"""Online interactive calls are metered without expiring trial grants."""
from alembic import op
import sqlalchemy as sa

revision = '20261107_0013'
down_revision = '20261105_0012'
branch_labels = None
depends_on = None

ONLINE_OWNER_GUARD = "CREATE OR REPLACE FUNCTION rg_owner_guard() RETURNS trigger LANGUAGE plpgsql AS $$ DECLARE owner_id uuid; BEGIN\n IF TG_TABLE_NAME='execution_plans' THEN\n  SELECT user_id INTO owner_id FROM runs WHERE id=NEW.coordinator_run_id;\n ELSIF TG_TABLE_NAME IN ('plan_step_executions','execution_plan_revisions') THEN\n  SELECT user_id INTO owner_id FROM execution_plans WHERE id=NEW.plan_id;\n ELSIF TG_TABLE_NAME='expert_dispatches' THEN\n  SELECT user_id INTO owner_id FROM runs WHERE id=NEW.coordinator_run_id;\n ELSIF TG_TABLE_NAME='model_call_reservations' AND NEW.authorization_id IS NULL THEN\n  IF NEW.context_kind='offline_batch' OR NEW.automation_occurrence_id IS NOT NULL OR NEW.automation_definition_id IS NOT NULL THEN\n   RAISE EXCEPTION 'Background model grant required' USING ERRCODE='23514'; END IF;\n  SELECT id INTO owner_id FROM users WHERE id=NEW.user_id AND status='active';\n ELSE SELECT user_id INTO owner_id FROM model_cost_authorizations WHERE id=NEW.authorization_id; END IF;\n IF owner_id IS NULL OR owner_id<>NEW.user_id THEN RAISE EXCEPTION 'Runtime owner mismatch' USING ERRCODE='23514'; END IF;\n RETURN NEW; END $$"
PREVIOUS_OWNER_GUARD = "CREATE OR REPLACE FUNCTION rg_owner_guard() RETURNS trigger LANGUAGE plpgsql AS $$ DECLARE owner_id uuid; BEGIN\n IF TG_TABLE_NAME='execution_plans' THEN\n  SELECT user_id INTO owner_id FROM runs WHERE id=NEW.coordinator_run_id;\n ELSIF TG_TABLE_NAME IN ('plan_step_executions','execution_plan_revisions') THEN\n  SELECT user_id INTO owner_id FROM execution_plans WHERE id=NEW.plan_id;\n ELSIF TG_TABLE_NAME='expert_dispatches' THEN\n  SELECT user_id INTO owner_id FROM runs WHERE id=NEW.coordinator_run_id;\n ELSE SELECT user_id INTO owner_id FROM model_cost_authorizations WHERE id=NEW.authorization_id; END IF;\n IF owner_id IS NULL OR owner_id<>NEW.user_id THEN RAISE EXCEPTION 'Runtime owner mismatch' USING ERRCODE='23514'; END IF;\n RETURN NEW; END $$"

def upgrade():
    op.alter_column('model_call_reservations','authorization_id',nullable=True)
    op.create_check_constraint('reservation_background_grant','model_call_reservations',
        "authorization_id IS NOT NULL OR (context_kind<>'offline_batch' AND automation_definition_id IS NULL AND automation_occurrence_id IS NULL)")
    op.execute(ONLINE_OWNER_GUARD)

def downgrade():
    if op.get_bind().execute(sa.text('SELECT EXISTS(SELECT 1 FROM model_call_reservations WHERE authorization_id IS NULL)')).scalar():
        raise RuntimeError('正常在线调用历史存在，禁止降级丢失计量；请采用前向修复或已验证备份')
    op.execute(PREVIOUS_OWNER_GUARD)
    op.drop_constraint('reservation_background_grant','model_call_reservations',type_='check')
    op.alter_column('model_call_reservations','authorization_id',nullable=False)

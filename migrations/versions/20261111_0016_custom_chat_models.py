"""Persist account-owned, verified custom model configurations."""
from alembic import op
import sqlalchemy as sa

revision = '20261111_0016'
down_revision = '20261111_0015'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('user_chat_models',
        sa.Column('id', sa.Uuid, primary_key=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('user_id', sa.Uuid, nullable=False),
        sa.Column('label', sa.Text, nullable=False),
        sa.Column('model_id', sa.Text, nullable=False),
        sa.Column('base_url', sa.Text, nullable=False),
        sa.Column('encrypted_api_key', sa.Text),
        sa.Column('context_window_tokens', sa.Integer, nullable=False),
        sa.Column('output_reserve_tokens', sa.Integer, nullable=False),
        sa.Column('thinking', sa.Text, nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE',
            name='fk_m2_user_chat_models_user_id_users'),
        sa.CheckConstraint("thinking IN ('default','disabled')", name=op.f('ck_user_chat_models_thinking_valid')),
        sa.UniqueConstraint('user_id', 'base_url', 'model_id', name='uq_m2_user_chat_models_user_id_base_url_model_id'),
        sa.CheckConstraint('output_reserve_tokens>0 AND context_window_tokens>output_reserve_tokens+2048',
            name=op.f('ck_user_chat_models_context_budget_valid')),
    )


def downgrade():
    op.execute("UPDATE conversations SET chat_model_id = NULL WHERE chat_model_id LIKE 'custom:%'")
    op.drop_table('user_chat_models')

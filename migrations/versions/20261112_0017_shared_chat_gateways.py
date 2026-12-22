"""Store account-owned model gateways with shared credentials."""
from alembic import op
import sqlalchemy as sa

revision = '20261112_0017'
down_revision = '20261111_0016'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('user_chat_gateways',
        sa.Column('id', sa.Uuid, primary_key=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('user_id', sa.Uuid, nullable=False),
        sa.Column('label', sa.Text, nullable=False),
        sa.Column('base_url', sa.Text, nullable=False),
        sa.Column('encrypted_api_key', sa.Text, nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE',
            name='fk_m2_user_chat_gateways_user_id_users'),
        sa.UniqueConstraint('user_id', 'id', 'base_url', name='uq_m2_user_chat_gateways_user_id_id_base_url'),
    )
    op.add_column('user_chat_models', sa.Column('gateway_id', sa.Uuid))
    op.create_foreign_key('fk_m2_user_chat_models_user_id_gateway_id_base_url_7a2fd71e9363',
        'user_chat_models', 'user_chat_gateways', ['user_id', 'gateway_id', 'base_url'],
        ['user_id', 'id', 'base_url'], ondelete='CASCADE')
    op.create_check_constraint(op.f('ck_user_chat_models_shared_gateway_credential'), 'user_chat_models',
        'gateway_id IS NULL OR encrypted_api_key IS NULL')


def downgrade():
    op.execute("""
        UPDATE conversations AS c SET chat_model_id = NULL
        FROM user_chat_models AS m
        WHERE m.gateway_id IS NOT NULL AND c.user_id = m.user_id AND c.chat_model_id = 'custom:' || m.id::text
    """)
    op.execute('DELETE FROM user_chat_models WHERE gateway_id IS NOT NULL')
    op.drop_constraint(op.f('ck_user_chat_models_shared_gateway_credential'), 'user_chat_models', type_='check')
    op.drop_constraint('fk_m2_user_chat_models_user_id_gateway_id_base_url_7a2fd71e9363', 'user_chat_models',
        type_='foreignkey')
    op.drop_column('user_chat_models', 'gateway_id')
    op.drop_table('user_chat_gateways')

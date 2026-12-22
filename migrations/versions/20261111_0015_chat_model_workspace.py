"""Store added model identifiers and conversation model selection."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '20261111_0015'
down_revision = '20261108_0014'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('chat_added_model_ids', JSONB,
        nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column('conversations', sa.Column('chat_model_id', sa.Text))


def downgrade():
    op.drop_column('conversations', 'chat_model_id')
    op.drop_column('users', 'chat_added_model_ids')

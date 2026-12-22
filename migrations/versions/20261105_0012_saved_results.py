"""M7 explicit, exact-result bookmarks; no modification of existing records."""
from alembic import op
import sqlalchemy as sa

revision = '20261105_0012'
down_revision = '20261104_0011'
branch_labels = None
depends_on = None


def upgrade():
    op.create_unique_constraint('uq_recommendation_results_id_user','recommendation_results',['id','user_id'])
    op.execute('''CREATE TABLE saved_results (
      id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
      user_id UUID NOT NULL CONSTRAINT fk_saved_results_user REFERENCES users(id) ON DELETE RESTRICT,
      result_id UUID NOT NULL,
      created_at TIMESTAMPTZ NOT NULL DEFAULT now(), removed_at TIMESTAMPTZ,
      CONSTRAINT fk_saved_results_result FOREIGN KEY(result_id,user_id) REFERENCES recommendation_results(id,user_id) ON DELETE RESTRICT,
      CONSTRAINT uq_saved_results_user_result UNIQUE(user_id,result_id))''')
    op.execute('CREATE INDEX ix_saved_results_owner_created ON saved_results(user_id,created_at)')


def downgrade():
    if op.get_bind().execute(sa.text('SELECT EXISTS(SELECT 1 FROM saved_results)')).scalar():
        raise RuntimeError('收藏历史存在，禁止降级丢弃；请采用已验证备份或前向修复')
    op.drop_table('saved_results')
    op.drop_constraint('uq_recommendation_results_id_user','recommendation_results',type_='unique')

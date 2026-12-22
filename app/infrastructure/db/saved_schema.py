"""Explicit user bookmarks reference immutable recommendation versions."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID


def register(metadata):
    metadata.tables['recommendation_results'].append_constraint(sa.UniqueConstraint('id','user_id',name='uq_recommendation_results_id_user'))
    return sa.Table('saved_results', metadata,
        sa.Column('id', UUID(as_uuid=True), primary_key=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('user_id', UUID(as_uuid=True), nullable=False),
        sa.Column('result_id', UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('removed_at', sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='RESTRICT', name='fk_saved_results_user'),
        sa.ForeignKeyConstraint(['result_id','user_id'], ['recommendation_results.id','recommendation_results.user_id'], ondelete='RESTRICT', name='fk_saved_results_result'),
        sa.UniqueConstraint('user_id', 'result_id', name='uq_saved_results_user_result'),
        sa.Index('ix_saved_results_owner_created', 'user_id', 'created_at'))

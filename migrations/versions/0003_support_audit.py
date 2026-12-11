"""Support audit. Revision 0003, based on workspace revision 0002."""
from alembic import op
import sqlalchemy as sa

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('support_audit',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('actor_id', sa.Uuid(), sa.ForeignKey('accounts.id'), nullable=False),
        sa.Column('action', sa.String(24), nullable=False),
        sa.Column('job_id', sa.Uuid(), sa.ForeignKey('jobs.id'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False))
    op.create_index('ix_support_audit_actor_id', 'support_audit', ['actor_id'])


def downgrade():
    op.drop_index('ix_support_audit_actor_id', table_name='support_audit')
    op.drop_table('support_audit')

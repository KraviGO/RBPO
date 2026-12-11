"""Initial TranscribAI tables and tariff data.

Revision ID: 0001
"""

from alembic import op
import sqlalchemy as sa


revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'accounts',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('email', sa.String(length=254), nullable=False),
        sa.Column('password_hash', sa.String(), nullable=True),
        sa.Column('is_support', sa.Boolean(), nullable=False),
        sa.Column('pro_until', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('email'),
    )
    op.create_table(
        'plans',
        sa.Column('code', sa.String(length=12), nullable=False),
        sa.Column('monthly_minutes', sa.Integer(), nullable=False),
        sa.Column('max_duration_seconds', sa.Integer(), nullable=False),
        sa.Column('video', sa.Boolean(), nullable=False),
        sa.Column('srt', sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint('code'),
    )
    op.create_table(
        'login_sessions',
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('account_id', sa.Uuid(), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('token_hash'),
    )
    op.create_table(
        'workspaces',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('personal', sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(['owner_id'], ['accounts.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_workspaces_owner_id'), 'workspaces', ['owner_id'], unique=False)
    op.create_index('uq_workspace_personal_owner', 'workspaces', ['owner_id'], unique=True, postgresql_where=sa.text('personal IS true'))
    op.create_table(
        'memberships',
        sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('account_id', sa.Uuid(), nullable=False),
        sa.Column('role', sa.String(length=12), nullable=False),
        sa.CheckConstraint("role IN ('editor', 'viewer')", name='ck_membership_role'),
        sa.ForeignKeyConstraint(['account_id'], ['accounts.id']),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id']),
        sa.PrimaryKeyConstraint('workspace_id', 'account_id'),
    )
    op.create_table(
        'uploads',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('media_type', sa.String(length=8), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('duration_seconds', sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_uploads_workspace_id'), 'uploads', ['workspace_id'], unique=False)
    op.create_table(
        'jobs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('upload_id', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(length=12), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('attempt_id', sa.Uuid(), nullable=True),
        sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('error_code', sa.String(length=32), nullable=True),
        sa.CheckConstraint("(status = 'processing' AND attempt_id IS NOT NULL AND lease_until IS NOT NULL) OR (status <> 'processing' AND attempt_id IS NULL AND lease_until IS NULL)", name='ck_job_lease'),
        sa.CheckConstraint("status IN ('queued', 'processing', 'ready', 'error')", name='ck_job_status'),
        sa.ForeignKeyConstraint(['upload_id'], ['uploads.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('upload_id'),
    )
    op.create_index('ix_job_lease', 'jobs', ['status', 'lease_until'], unique=False)
    op.create_index('ix_job_queue', 'jobs', ['status', 'created_at'], unique=False)
    op.create_table(
        'transcript_versions',
        sa.Column('job_id', sa.Uuid(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('author_id', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('segments', sa.JSON(), nullable=False),
        sa.CheckConstraint('version > 0', name='ck_transcript_version'),
        sa.ForeignKeyConstraint(['author_id'], ['accounts.id']),
        sa.ForeignKeyConstraint(['job_id'], ['jobs.id']),
        sa.PrimaryKeyConstraint('job_id', 'version'),
    )

    plans = sa.table(
        "plans",
        sa.column("code", sa.String),
        sa.column("monthly_minutes", sa.Integer),
        sa.column("max_duration_seconds", sa.Integer),
        sa.column("video", sa.Boolean),
        sa.column("srt", sa.Boolean),
    )
    op.bulk_insert(plans, [
        dict(code="free", monthly_minutes=30, max_duration_seconds=600, video=False, srt=False),
        dict(code="pro", monthly_minutes=600, max_duration_seconds=7200, video=True, srt=True),
    ])


def downgrade():
    op.drop_table('transcript_versions')
    op.drop_index('ix_job_queue', table_name='jobs')
    op.drop_index('ix_job_lease', table_name='jobs')
    op.drop_table('jobs')
    op.drop_index(op.f('ix_uploads_workspace_id'), table_name='uploads')
    op.drop_table('uploads')
    op.drop_table('memberships')
    op.drop_index('uq_workspace_personal_owner', table_name='workspaces', postgresql_where=sa.text('personal IS true'))
    op.drop_index(op.f('ix_workspaces_owner_id'), table_name='workspaces')
    op.drop_table('workspaces')
    op.drop_table('login_sessions')
    op.drop_table('plans')
    op.drop_table('accounts')

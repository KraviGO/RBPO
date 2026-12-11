"""Name existing workspaces and add one-use invitations."""

from alembic import op
import sqlalchemy as sa


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("workspaces", sa.Column("name", sa.String(120), nullable=True))
    workspaces = sa.table("workspaces", sa.column("personal", sa.Boolean), sa.column("name", sa.String))
    op.execute(
        workspaces.update().values(
            name=sa.case((workspaces.c.personal.is_(True), "Личное пространство"), else_="Рабочее пространство"),
        )
    )
    op.alter_column("workspaces", "name", nullable=False)

    op.create_table(
        "workspace_invites",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("role", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
        sa.CheckConstraint("role IN ('editor', 'viewer')", name="ck_invite_role"),
        sa.CheckConstraint("status IN ('active', 'used', 'revoked')", name="ck_invite_status"),
    )
    op.create_index("ix_workspace_invites_workspace_id", "workspace_invites", ["workspace_id"])


def downgrade():
    op.drop_table("workspace_invites")
    op.drop_column("workspaces", "name")

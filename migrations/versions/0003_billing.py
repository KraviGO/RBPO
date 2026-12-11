"""Orders, payment events and minute accounting."""

from alembic import op
import sqlalchemy as sa


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "billing_orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("plan", sa.String(12), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("period_days", sa.Integer(), nullable=False),
        sa.Column("provider_session_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider_session_id"),
        sa.CheckConstraint("status IN ('created', 'paid')", name="ck_order_status"),
    )
    op.create_index("ix_billing_orders_account_id", "billing_orders", ["account_id"])
    op.create_table(
        "billing_payment_events",
        sa.Column("event_id", sa.String(64), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("result", sa.String(12), nullable=False),
        sa.Column("reason", sa.String(32), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["order_id"], ["billing_orders.id"]),
        sa.PrimaryKeyConstraint("event_id"),
        sa.CheckConstraint("result IN ('accepted', 'rejected')", name="ck_event_result"),
    )
    op.create_table(
        "minute_accounts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("period", sa.String(7), nullable=False),
        sa.Column("reserved", sa.Integer(), nullable=False),
        sa.Column("spent", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["accounts.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "period", name="uq_minute_account_period"),
        sa.CheckConstraint("reserved >= 0 AND spent >= 0", name="ck_minutes_non_negative"),
    )
    op.create_table(
        "minute_reservations",
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("period", sa.String(7), nullable=False),
        sa.Column("minutes", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"]),
        sa.ForeignKeyConstraint(["owner_id"], ["accounts.id"]),
        sa.PrimaryKeyConstraint("job_id"),
        sa.CheckConstraint("state IN ('open', 'spent', 'returned')", name="ck_reservation_state"),
    )


def downgrade():
    op.drop_table("minute_reservations")
    op.drop_table("minute_accounts")
    op.drop_table("billing_payment_events")
    op.drop_index("ix_billing_orders_account_id", table_name="billing_orders")
    op.drop_table("billing_orders")

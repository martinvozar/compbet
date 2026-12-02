"""alert_eval table

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "alert_eval",
        sa.Column("alert_id", sa.Integer(), sa.ForeignKey("alert.id"), primary_key=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("sk_outcome", sa.String(30), nullable=True),
        sa.Column("pin_fair_close", sa.Numeric(8, 3), nullable=True),
        sa.Column("sk_close", sa.Numeric(8, 3), nullable=True),
        sa.Column("clv", sa.Float(), nullable=True),
        sa.Column("sk_move", sa.Float(), nullable=True),
        sa.Column("pin_move", sa.Float(), nullable=True),
        sa.Column("gap_close", sa.Float(), nullable=True),
        sa.Column("verdict", sa.String(20), nullable=True),
        sa.Column("sk_first_move_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result", sa.String(10), nullable=True),
        sa.Column("profit", sa.Float(), nullable=True),
        sa.Column("result_tries", sa.Integer(), server_default="0", nullable=False),
        sa.Column("result_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_alert_eval_result", "alert_eval", ["result", "status"])


def downgrade() -> None:
    op.drop_index("ix_alert_eval_result", table_name="alert_eval")
    op.drop_table("alert_eval")

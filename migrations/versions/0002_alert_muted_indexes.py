"""alert muted/pin_overround columns and query indexes

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("alert", sa.Column("muted", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("alert", sa.Column("pin_overround", sa.Float(), nullable=True))
    op.create_index("ix_alert_created_at", "alert", ["created_at"])
    op.create_index("ix_alert_key", "alert", ["bookmaker_event_id", "market_type", "outcome"])
    op.create_index("ix_collector_run_bm_started", "collector_run", ["bookmaker_id", "started_at"])
    op.create_index("ix_bookmaker_event_status_start", "bookmaker_event", ["match_status", "start_time"])


def downgrade() -> None:
    op.drop_index("ix_bookmaker_event_status_start", table_name="bookmaker_event")
    op.drop_index("ix_collector_run_bm_started", table_name="collector_run")
    op.drop_index("ix_alert_key", table_name="alert")
    op.drop_index("ix_alert_created_at", table_name="alert")
    op.drop_column("alert", "pin_overround")
    op.drop_column("alert", "muted")

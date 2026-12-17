"""Add invoice_source_mode column to distributors

Revision ID: 20261217_dist_inv_src_mode
Revises: 20261217_cleanup_vnm_unupdated
Create Date: 2026-12-17 23:40:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = "20261217_dist_inv_src_mode"
down_revision = "20261217_cleanup_vnm_unupdated"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "distributors" not in inspector.get_table_names():
        return
    existing_cols = {col["name"] for col in inspector.get_columns("distributors")}
    if "invoice_source_mode" not in existing_cols:
        op.add_column(
            "distributors",
            sa.Column(
                "invoice_source_mode",
                sa.String(length=30),
                nullable=False,
                server_default="DMS_ORDER",
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "distributors" not in inspector.get_table_names():
        return
    existing_cols = {col["name"] for col in inspector.get_columns("distributors")}
    if "invoice_source_mode" in existing_cols:
        op.drop_column("distributors", "invoice_source_mode")

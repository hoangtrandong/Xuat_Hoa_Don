"""Add issued_invoice_order_links table with partial unique index to prevent duplicate e-invoicing.

Revision ID: 20261224_einvoice_dedup
Revises: 20261224_doc_seq_tenant
Create Date: 2026-12-24
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261224_einvoice_dedup"
down_revision = "20261224_doc_seq_tenant"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "issued_invoice_order_links" not in existing_tables:
        op.create_table(
            "issued_invoice_order_links",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "distributor_id",
                sa.Integer(),
                sa.ForeignKey("distributors.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "invoice_id",
                sa.Integer(),
                sa.ForeignKey("issued_invoices.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("order_number", sa.String(120), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_issued_inv_order_links_dist", "issued_invoice_order_links", ["distributor_id"])
        op.create_index("ix_issued_inv_order_links_inv", "issued_invoice_order_links", ["invoice_id"])
        op.create_index("ix_issued_inv_order_links_order", "issued_invoice_order_links", ["order_number"])

    if bind.dialect.name == "postgresql":
        op.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_issued_inv_order_active "
            "ON issued_invoice_order_links (distributor_id, order_number) "
            "WHERE is_active IS TRUE"
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "issued_invoice_order_links" not in inspector.get_table_names():
        return
    if bind.dialect.name == "postgresql":
        op.execute("DROP INDEX IF EXISTS uq_issued_inv_order_active")
    op.drop_table("issued_invoice_order_links")

"""Add manual_invoice_requests and manual_invoice_request_items tables.

Revision ID: 20261226_manual_inv_req
Revises: 20261226_do_dist_backfill
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261226_manual_inv_req"
down_revision = "20261226_do_dist_backfill"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    if "manual_invoice_requests" not in existing_tables:
        op.create_table(
            "manual_invoice_requests",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "distributor_id",
                sa.Integer(),
                sa.ForeignKey("distributors.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("request_code", sa.String(60), nullable=False, unique=True),
            sa.Column("invoice_date", sa.Date(), nullable=False),
            sa.Column(
                "company_id",
                sa.Integer(),
                sa.ForeignKey("companies.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column("seller_tax_code", sa.String(40), nullable=False),
            sa.Column("seller_company_name", sa.String(255), nullable=False, server_default=""),
            sa.Column("buyer_customer_code", sa.String(60), nullable=True),
            sa.Column("buyer_name", sa.String(255), nullable=False),
            sa.Column("buyer_tax_code", sa.String(40), nullable=True),
            sa.Column("buyer_cccd", sa.String(40), nullable=True),
            sa.Column("buyer_address", sa.String(500), nullable=True),
            sa.Column("buyer_email", sa.String(160), nullable=True),
            sa.Column("payment_method", sa.String(40), nullable=False, server_default="TM/CK"),
            sa.Column("is_retail_no_invoice", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("amount_before_tax", sa.Numeric(16, 2), nullable=False, server_default="0"),
            sa.Column("vat_amount", sa.Numeric(16, 2), nullable=False, server_default="0"),
            sa.Column("total_amount", sa.Numeric(16, 2), nullable=False, server_default="0"),
            sa.Column("status", sa.String(30), nullable=False, server_default="PENDING"),
            sa.Column(
                "issued_invoice_id",
                sa.Integer(),
                sa.ForeignKey("issued_invoices.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("note", sa.String(500), nullable=True),
            sa.Column("created_by", sa.String(120), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_manual_inv_req_dist", "manual_invoice_requests", ["distributor_id"])
        op.create_index("ix_manual_inv_req_date", "manual_invoice_requests", ["invoice_date"])
        op.create_index("ix_manual_inv_req_status", "manual_invoice_requests", ["status"])

    if "manual_invoice_request_items" not in existing_tables:
        op.create_table(
            "manual_invoice_request_items",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "request_id",
                sa.Integer(),
                sa.ForeignKey("manual_invoice_requests.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("line_number", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("item_type", sa.String(20), nullable=False, server_default="NORMAL"),
            sa.Column("product_code", sa.String(100), nullable=False, server_default=""),
            sa.Column("product_name", sa.String(500), nullable=False),
            sa.Column("unit_name", sa.String(60), nullable=False, server_default=""),
            sa.Column("quantity", sa.Float(), nullable=False, server_default="0"),
            sa.Column("unit_price", sa.Numeric(16, 2), nullable=False, server_default="0"),
            sa.Column("discount_amount", sa.Numeric(16, 2), nullable=False, server_default="0"),
            sa.Column("amount_before_tax", sa.Numeric(16, 2), nullable=False, server_default="0"),
            sa.Column("vat_rate", sa.Float(), nullable=False, server_default="8"),
            sa.Column("vat_amount", sa.Numeric(16, 2), nullable=False, server_default="0"),
            sa.Column("total_amount", sa.Numeric(16, 2), nullable=False, server_default="0"),
        )
        op.create_index("ix_manual_inv_req_items_req", "manual_invoice_request_items", ["request_id"])


def downgrade() -> None:
    op.drop_table("manual_invoice_request_items")
    op.drop_table("manual_invoice_requests")

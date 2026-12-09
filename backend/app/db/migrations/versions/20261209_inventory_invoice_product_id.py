"""Add direct invoice_product_id to inventory_lots, inventory_transactions, and delivery_request_items

Revision ID: 20261209_inv_ip_id
Revises: 20261206_do_variance
Create Date: 2026-12-09 23:35:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = "20261209_inv_ip_id"
down_revision = "20261206_do_variance"
branch_labels = None
depends_on = None

TARGET_TABLES = (
    "inventory_lots",
    "inventory_transactions",
    "delivery_request_items",
)


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    for tbl in TARGET_TABLES:
        if tbl not in existing_tables:
            continue
        existing_cols = {c["name"] for c in insp.get_columns(tbl)}
        if "invoice_product_id" not in existing_cols:
            op.add_column(
                tbl,
                sa.Column(
                    "invoice_product_id",
                    sa.Integer(),
                    sa.ForeignKey("invoice_products.id", ondelete="SET NULL"),
                    nullable=True,
                ),
            )
            op.create_index(f"ix_{tbl}_invoice_product_id", tbl, ["invoice_product_id"])

        if "products" in existing_tables:
            bind.execute(
                sa.text(
                    f"""
                    UPDATE {tbl} AS t
                    SET invoice_product_id = p.invoice_product_id
                    FROM products AS p
                    WHERE t.product_id = p.id
                      AND t.invoice_product_id IS NULL
                      AND p.invoice_product_id IS NOT NULL
                    """
                )
            )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    for tbl in TARGET_TABLES:
        if tbl not in existing_tables:
            continue
        existing_cols = {c["name"] for c in insp.get_columns(tbl)}
        if "invoice_product_id" in existing_cols:
            op.drop_index(f"ix_{tbl}_invoice_product_id", table_name=tbl)
            op.drop_column(tbl, "invoice_product_id")

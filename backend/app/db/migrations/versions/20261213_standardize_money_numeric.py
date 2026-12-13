"""Standardize monetary columns from Float/DOUBLE PRECISION to NUMERIC(14, 2)

Revision ID: 20261213_money_numeric
Revises: 20261209_inv_ip_id
Create Date: 2026-12-13 21:50:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = "20261213_money_numeric"
down_revision = "20261209_inv_ip_id"
branch_labels = None
depends_on = None

MONEY_COLUMNS = (
    ("customers", "credit_limit"),
    ("customers", "current_debt"),
    ("stores", "credit_limit"),
    ("inventory_lots", "unit_cost"),
    ("inventory_transactions", "unit_cost"),
    ("products", "base_price"),
    ("products", "cost_price"),
    ("price_list_items", "price"),
    ("distributor_products", "unit_price"),
    ("promotions", "discount_amount"),
    ("promotions", "min_amount"),
    ("promotions", "max_amount"),
    ("promotions", "reward_value"),
    ("vinamilk_order_snapshots", "credit_excess_amount"),
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())
    for table_name, col_name in MONEY_COLUMNS:
        if table_name not in existing_tables:
            continue
        cols = {c["name"] for c in insp.get_columns(table_name)}
        if col_name not in cols:
            continue
        op.execute(
            sa.text(
                f"ALTER TABLE {table_name} "
                f"ALTER COLUMN {col_name} TYPE NUMERIC(14, 2) "
                f"USING ROUND(COALESCE({col_name}, 0)::numeric, 2)"
            )
            if col_name in ("credit_limit", "current_debt", "base_price", "cost_price", "price", "unit_price", "discount_amount", "reward_value")
            and table_name != "stores"
            else sa.text(
                f"ALTER TABLE {table_name} "
                f"ALTER COLUMN {col_name} TYPE NUMERIC(14, 2) "
                f"USING ROUND({col_name}::numeric, 2)"
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())
    for table_name, col_name in MONEY_COLUMNS:
        if table_name not in existing_tables:
            continue
        cols = {c["name"] for c in insp.get_columns(table_name)}
        if col_name not in cols:
            continue
        op.execute(
            sa.text(
                f"ALTER TABLE {table_name} "
                f"ALTER COLUMN {col_name} TYPE DOUBLE PRECISION"
            )
        )

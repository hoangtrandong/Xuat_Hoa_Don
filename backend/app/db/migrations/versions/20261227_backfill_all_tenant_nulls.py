"""Backfill remaining NULL distributor_id records across tenant-scoped tables.

Revision ID: 20261227_all_tenant_nulls
Revises: 20261227_prod_dist_backfill
Create Date: 2026-12-27
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261227_all_tenant_nulls"
down_revision = "20261227_prod_dist_backfill"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    default_dist_id = bind.execute(
        sa.text("SELECT id FROM distributors ORDER BY id ASC LIMIT 1")
    ).scalar()
    if default_dist_id is None:
        return

    tables_to_backfill = (
        "dms_non_invoice_products",
        "tax_inventory_opening_balances",
        "companies",
        "customers",
        "variance_debt_settlements",
    )
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    for tbl in tables_to_backfill:
        if tbl not in existing_tables:
            continue
        cols = {c["name"] for c in inspector.get_columns(tbl)}
        if "distributor_id" not in cols:
            continue
        try:
            bind.execute(
                sa.text(f"UPDATE {tbl} SET distributor_id = :dist_id WHERE distributor_id IS NULL"),
                {"dist_id": default_dist_id},
            )
        except Exception:
            pass


def downgrade() -> None:
    pass

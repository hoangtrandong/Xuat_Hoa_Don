"""Backfill NULL distributor_id on invoice_products and distributor_products to default distributor.

Revision ID: 20261227_prod_dist_backfill
Revises: 20261227_var_debt_settle
Create Date: 2026-12-27
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261227_prod_dist_backfill"
down_revision = "20261227_var_debt_settle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    default_dist_id = bind.execute(
        sa.text("SELECT id FROM distributors ORDER BY id ASC LIMIT 1")
    ).scalar()
    if default_dist_id is None:
        return

    # 1. Gán distributor_id từ default_company nếu có, còn lại gán về NPP mặc định (id nhỏ nhất)
    try:
        bind.execute(
            sa.text(
                """
                UPDATE invoice_products
                SET distributor_id = COALESCE(
                    (SELECT c.distributor_id FROM companies c WHERE c.id = invoice_products.default_company_id),
                    :default_dist_id
                )
                WHERE distributor_id IS NULL
                """
            ),
            {"default_dist_id": default_dist_id},
        )
    except Exception:
        pass

    try:
        bind.execute(
            sa.text(
                """
                UPDATE distributor_products
                SET distributor_id = COALESCE(
                    (SELECT c.distributor_id FROM companies c WHERE c.id = distributor_products.company_id),
                    :default_dist_id
                )
                WHERE distributor_id IS NULL
                """
            ),
            {"default_dist_id": default_dist_id},
        )
    except Exception:
        pass


def downgrade() -> None:
    pass

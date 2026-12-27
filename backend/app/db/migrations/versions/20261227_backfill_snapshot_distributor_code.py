"""Backfill distributor_code on vinamilk_order_snapshots where NULL or empty

Revision ID: 20261227_snap_dist_code
Revises: 20261227_all_tenant_nulls
Create Date: 2026-12-27 11:10:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "20261227_snap_dist_code"
down_revision = "20261227_all_tenant_nulls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name

    # 1. Lấy từ raw_payload->>'Mã NPP' nếu có
    if dialect == "postgresql":
        bind.execute(
            sa.text(
                """
                UPDATE vinamilk_order_snapshots
                SET distributor_code = UPPER(TRIM(raw_payload->>'Mã NPP'))
                WHERE (distributor_code IS NULL OR TRIM(distributor_code) = '')
                  AND raw_payload IS NOT NULL
                  AND COALESCE(TRIM(raw_payload->>'Mã NPP'), '') <> ''
                """
            )
        )
        # 2. Kế thừa từ đơn gốc (original_order_number) cho các đơn tách / đơn Âm_Dương / đơn trả bù
        bind.execute(
            sa.text(
                """
                UPDATE vinamilk_order_snapshots AS child
                SET distributor_code = parent.distributor_code
                FROM (
                    SELECT DISTINCT ON (order_number) order_number, distributor_code
                    FROM vinamilk_order_snapshots
                    WHERE distributor_code IS NOT NULL AND TRIM(distributor_code) <> ''
                    ORDER BY order_number, id ASC
                ) AS parent
                WHERE (child.distributor_code IS NULL OR TRIM(child.distributor_code) = '')
                  AND child.original_order_number IS NOT NULL
                  AND TRIM(child.original_order_number) <> ''
                  AND child.original_order_number = parent.order_number
                """
            )
        )

    # 3. Fallback các bản ghi legacy còn lại về NPP mặc định (id nhỏ nhất)
    default_code = bind.execute(
        sa.text("SELECT UPPER(TRIM(code)) FROM distributors WHERE code IS NOT NULL AND TRIM(code) <> '' ORDER BY id ASC LIMIT 1")
    ).scalar()
    if default_code:
        bind.execute(
            sa.text(
                """
                UPDATE vinamilk_order_snapshots
                SET distributor_code = :default_code
                WHERE distributor_code IS NULL OR TRIM(distributor_code) = ''
                """
            ),
            {"default_code": default_code},
        )


def downgrade() -> None:
    pass

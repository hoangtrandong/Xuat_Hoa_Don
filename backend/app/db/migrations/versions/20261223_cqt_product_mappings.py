"""Create `cqt_product_mappings` table and backfill from legacy `products` + `product_companies`.

Phase 3A foundation: decouple Tax Inventory & E-Invoice mapping from legacy `products` table
without dropping legacy data yet (zero-downtime Strangler Fig migration).

Revision ID: 20261223_cqt_mappings
Revises: 20261223_ensure_dp_fks
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261223_cqt_mappings"
down_revision = "20261223_ensure_dp_fks"
branch_labels = None
depends_on = None


def ensure_cqt_product_mappings_schema(bind) -> None:
    """Idempotently create `cqt_product_mappings` and backfill from `products` + `product_companies`."""
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    if "cqt_product_mappings" not in existing_tables:
        op.create_table(
            "cqt_product_mappings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("distributor_id", sa.Integer(), sa.ForeignKey("distributors.id", ondelete="CASCADE"), nullable=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=True),
            sa.Column("cqt_sku", sa.String(60), nullable=False),
            sa.Column("cqt_name", sa.String(255), nullable=False, server_default=""),
            sa.Column("cqt_unit", sa.String(50), nullable=True),
            sa.Column("supplier", sa.String(120), nullable=True),
            sa.Column("vat_rate", sa.Float(), nullable=True),
            sa.Column("cost_price", sa.Numeric(14, 2), nullable=False, server_default="0"),
            sa.Column("invoice_product_id", sa.Integer(), sa.ForeignKey("invoice_products.id", ondelete="SET NULL"), nullable=True),
            sa.Column("conversion_num", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("conversion_den", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("invoice_name_override", sa.String(255), nullable=True),
            sa.Column("invoice_unit_name", sa.String(50), nullable=True),
            sa.Column("is_primary", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("last_purchased_at", sa.DateTime(), nullable=True),
            sa.Column("total_purchased_qty", sa.Float(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(20), nullable=False, server_default="active"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("company_id", "cqt_sku", name="uq_cqt_product_mappings_company_sku"),
        )
        op.create_index("ix_cqt_product_mappings_distributor_id", "cqt_product_mappings", ["distributor_id"])
        op.create_index("ix_cqt_product_mappings_company_id", "cqt_product_mappings", ["company_id"])
        op.create_index("ix_cqt_product_mappings_cqt_sku", "cqt_product_mappings", ["cqt_sku"])
        op.create_index("ix_cqt_product_mappings_invoice_product_id", "cqt_product_mappings", ["invoice_product_id"])
        op.create_index("ix_cqt_product_mappings_status", "cqt_product_mappings", ["status"])

    if bind.dialect.name == "postgresql":
        bind.execute(
            sa.text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_cqt_mappings_null_company_sku "
                "ON cqt_product_mappings (UPPER(TRIM(cqt_sku))) WHERE company_id IS NULL"
            )
        )
        bind.execute(
            sa.text(
                "CREATE INDEX IF NOT EXISTS ix_cqt_mappings_sku_upper "
                "ON cqt_product_mappings (UPPER(TRIM(cqt_sku)))"
            )
        )

        if "products" in existing_tables and "product_companies" in existing_tables:
            # 1. Backfill từng cặp (company_id, cqt_sku) từ product_companies JOIN products
            bind.execute(
                sa.text(
                    """
                    INSERT INTO cqt_product_mappings (
                        distributor_id, company_id, cqt_sku, cqt_name, cqt_unit, supplier,
                        vat_rate, cost_price, invoice_product_id, conversion_num, conversion_den,
                        invoice_name_override, invoice_unit_name, is_primary, last_purchased_at,
                        total_purchased_qty, status, created_at, updated_at
                    )
                    SELECT DISTINCT ON (pc.company_id, UPPER(TRIM(p.sku)))
                        c.distributor_id,
                        pc.company_id,
                        UPPER(TRIM(p.sku)),
                        COALESCE(p.name, p.sku),
                        u.name,
                        p.supplier,
                        p.vat_rate,
                        COALESCE(p.cost_price, 0),
                        COALESCE(pc.invoice_product_id, p.invoice_product_id),
                        GREATEST(COALESCE(pc.conversion_num, 1), 1),
                        GREATEST(COALESCE(pc.conversion_den, 1), 1),
                        pc.invoice_name_override,
                        pc.invoice_unit_name,
                        COALESCE(pc.is_primary, FALSE),
                        pc.last_purchased_at,
                        COALESCE(pc.total_purchased_qty, 0),
                        COALESCE(pc.status, p.status, 'active'),
                        COALESCE(pc.created_at, p.created_at, NOW()),
                        NOW()
                    FROM product_companies pc
                    JOIN products p ON p.id = pc.product_id
                    LEFT JOIN companies c ON c.id = pc.company_id
                    LEFT JOIN product_units u ON u.id = p.unit_id
                    WHERE p.sku IS NOT NULL AND TRIM(p.sku) <> ''
                    ORDER BY pc.company_id, UPPER(TRIM(p.sku)), pc.is_primary DESC, pc.id ASC
                    ON CONFLICT DO NOTHING
                    """
                )
            )
            # 2. Backfill các Product chưa có dòng product_companies nào (company_id IS NULL)
            bind.execute(
                sa.text(
                    """
                    INSERT INTO cqt_product_mappings (
                        distributor_id, company_id, cqt_sku, cqt_name, cqt_unit, supplier,
                        vat_rate, cost_price, invoice_product_id, conversion_num, conversion_den,
                        is_primary, total_purchased_qty, status, created_at, updated_at
                    )
                    SELECT DISTINCT ON (UPPER(TRIM(p.sku)))
                        NULL,
                        NULL,
                        UPPER(TRIM(p.sku)),
                        COALESCE(p.name, p.sku),
                        u.name,
                        p.supplier,
                        p.vat_rate,
                        COALESCE(p.cost_price, 0),
                        p.invoice_product_id,
                        1,
                        1,
                        FALSE,
                        0,
                        COALESCE(p.status, 'active'),
                        COALESCE(p.created_at, NOW()),
                        NOW()
                    FROM products p
                    LEFT JOIN product_units u ON u.id = p.unit_id
                    WHERE p.sku IS NOT NULL AND TRIM(p.sku) <> ''
                      AND NOT EXISTS (
                          SELECT 1 FROM product_companies pc WHERE pc.product_id = p.id
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM cqt_product_mappings m
                          WHERE m.company_id IS NULL AND UPPER(TRIM(m.cqt_sku)) = UPPER(TRIM(p.sku))
                      )
                    ORDER BY UPPER(TRIM(p.sku)), p.id ASC
                    ON CONFLICT DO NOTHING
                    """
                )
            )


def upgrade() -> None:
    ensure_cqt_product_mappings_schema(op.get_bind())


def downgrade() -> None:
    op.drop_table("cqt_product_mappings")

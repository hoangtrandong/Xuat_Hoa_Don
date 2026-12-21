"""Migrate 13 business foreign keys from legacy `products.id` to `distributor_products.id`.

Revision ID: 20261221_migrate_product_fks_to_dp
Revises: 20261217_dist_inv_src_mode
Create Date: 2026-12-21
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261221_prod_fks_to_dp"
down_revision = "20261217_dist_inv_src_mode"
branch_labels = None
depends_on = None


# (table_name, column_name, ondelete)
BUSINESS_PRODUCT_FKS: list[tuple[str, str, str | None]] = [
    ("inventory_lots", "product_id", None),
    ("inventory_transactions", "product_id", None),
    ("inventory_transfer_items", "product_id", None),
    ("supplier_goods_discrepancies", "product_id", None),
    ("employee_borrow_entries", "product_id", None),
    ("delivery_request_items", "product_id", None),
    ("delivery_request_order_items", "product_id", None),
    ("delivery_order_items", "product_id", None),
    ("delivery_return_items", "product_id", None),
    ("sales_order_items", "product_id", None),
    ("promotion_items", "product_id", None),
    ("promotion_rules", "reward_product_id", None),
    ("promotion_rule_reward_products", "product_id", "CASCADE"),
]


def _add_column_if_missing(table: str, col: sa.Column) -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing = {c["name"] for c in insp.get_columns(table)}
    if col.name not in existing:
        op.add_column(table, col)


def _drop_fks_referencing_table(table: str, column: str, ref_table: str) -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    for fk in insp.get_foreign_keys(table):
        if fk.get("referred_table") == ref_table and column in (fk.get("constrained_columns") or []):
            name = fk.get("name")
            if name:
                op.drop_constraint(name, table, type_="foreignkey")


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    # 1. Add compatibility inventory columns to distributor_products
    _add_column_if_missing("distributor_products", sa.Column("cost_price", sa.Numeric(14, 2), nullable=False, server_default="0"))
    _add_column_if_missing("distributor_products", sa.Column("barcode", sa.String(60), nullable=True))
    _add_column_if_missing("distributor_products", sa.Column("reorder_level", sa.Integer(), nullable=False, server_default="20"))

    if "products" not in existing_tables:
        return

    # 2. Backfill any legacy `products` rows that do not yet exist in `distributor_products`
    #    Match by normalized npp_code or sku.
    if dialect == "postgresql":
        op.execute(
            sa.text(
                """
                INSERT INTO distributor_products (
                    distributor_id,
                    distributor_name,
                    distributor_sku,
                    distributor_product_name,
                    invoice_product_id,
                    conversion_num,
                    conversion_den,
                    supplier,
                    unit,
                    unit_price,
                    cost_price,
                    barcode,
                    reorder_level,
                    boxes_per_carton,
                    company_id,
                    status,
                    created_at,
                    updated_at
                )
                SELECT DISTINCT ON (UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku))))
                    NULL,
                    '',
                    UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku))),
                    COALESCE(NULLIF(p.internal_name, ''), p.name, p.sku),
                    p.invoice_product_id,
                    1,
                    1,
                    COALESCE(p.supplier, ''),
                    COALESCE(NULLIF(p.internal_unit, ''), u.code, 'HOP'),
                    COALESCE(p.base_price, 0),
                    COALESCE(p.cost_price, 0),
                    p.barcode,
                    COALESCE(p.reorder_level, 20),
                    GREATEST(COALESCE(p.boxes_per_carton, 1), 1),
                    NULL,
                    COALESCE(p.status, 'active'),
                    COALESCE(p.created_at, NOW()),
                    NOW()
                FROM products p
                LEFT JOIN product_units u ON u.id = p.unit_id
                WHERE NOT EXISTS (
                    SELECT 1 FROM distributor_products dp
                    WHERE UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku)))
                       OR UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(p.sku))
                )
                ORDER BY UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku))), p.id ASC
                ON CONFLICT DO NOTHING
                """
            )
        )

        # 3. Build temporary mapping old products.id -> canonical distributor_products.id (MIN(id) per SKU)
        op.execute(sa.text("DROP TABLE IF EXISTS _tmp_legacy_product_map"))
        op.execute(
            sa.text(
                """
                CREATE TEMP TABLE _tmp_legacy_product_map AS
                SELECT
                    p.id AS old_id,
                    COALESCE(
                        (
                            SELECT MIN(dp.id)
                            FROM distributor_products dp
                            WHERE UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku)))
                        ),
                        (
                            SELECT MIN(dp.id)
                            FROM distributor_products dp
                            WHERE UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(p.sku))
                        )
                    ) AS new_id
                FROM products p
                """
            )
        )

        # 4. Repoint all 13 business tables to distributor_products.id
        for table_name, col_name, ondelete in BUSINESS_PRODUCT_FKS:
            if table_name not in existing_tables:
                continue
            _drop_fks_referencing_table(table_name, col_name, "products")
            op.execute(
                sa.text(
                    f"""
                    UPDATE {table_name} t
                    SET {col_name} = m.new_id
                    FROM _tmp_legacy_product_map m
                    WHERE t.{col_name} = m.old_id
                      AND m.new_id IS NOT NULL
                    """
                )
            )
            fk_name = f"fk_{table_name}_{col_name}_dp"
            op.create_foreign_key(
                fk_name,
                table_name,
                "distributor_products",
                [col_name],
                ["id"],
                ondelete=ondelete,
            )

        op.execute(sa.text("DROP TABLE IF EXISTS _tmp_legacy_product_map"))


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    if dialect == "postgresql" and "products" in existing_tables:
        for table_name, col_name, ondelete in BUSINESS_PRODUCT_FKS:
            if table_name not in existing_tables:
                continue
            _drop_fks_referencing_table(table_name, col_name, "distributor_products")
            op.create_foreign_key(
                f"fk_{table_name}_{col_name}_products",
                table_name,
                "products",
                [col_name],
                ["id"],
                ondelete=ondelete,
            )

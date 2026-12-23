"""Migrate 13 business foreign keys from legacy `products.id` to `distributor_products.id`.

Revision ID: 20261221_prod_fks_to_dp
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


def _get_fks_for_column(table: str, column: str) -> list[dict]:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    return [
        fk
        for fk in insp.get_foreign_keys(table)
        if column in (fk.get("constrained_columns") or [])
    ]


def _drop_fks_referencing_table(table: str, column: str, ref_table: str) -> None:
    for fk in _get_fks_for_column(table, column):
        if fk.get("referred_table") == ref_table:
            name = fk.get("name")
            if name:
                op.drop_constraint(name, table, type_="foreignkey")


def _ensure_dp_fk_postgres(table_name: str, col_name: str, ondelete: str | None) -> None:
    """Create FK -> distributor_products(id) safely using NOT VALID + conditional VALIDATE."""
    bind = op.get_bind()
    insp = sa.inspect(bind)
    col_info = next((c for c in insp.get_columns(table_name) if c["name"] == col_name), None)
    if col_info and col_info.get("nullable", False):
        op.execute(
            sa.text(
                f"""
                UPDATE {table_name} t
                SET {col_name} = NULL
                WHERE t.{col_name} IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM distributor_products dp WHERE dp.id = t.{col_name}
                  )
                """
            )
        )

    existing_dp_fks = [
        fk for fk in _get_fks_for_column(table_name, col_name)
        if fk.get("referred_table") == "distributor_products"
    ]
    if not existing_dp_fks:
        fk_name = f"fk_{table_name}_{col_name}_dp"
        on_del_sql = f" ON DELETE {ondelete}" if ondelete else ""
        op.execute(
            sa.text(
                f'ALTER TABLE "{table_name}" ADD CONSTRAINT "{fk_name}" '
                f'FOREIGN KEY ("{col_name}") REFERENCES "distributor_products" ("id"){on_del_sql} NOT VALID'
            )
        )
        orphan_count = bind.execute(
            sa.text(
                f"""
                SELECT COUNT(*) FROM "{table_name}" t
                WHERE t."{col_name}" IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM "distributor_products" dp WHERE dp.id = t."{col_name}"
                  )
                """
            )
        ).scalar()
        if not orphan_count:
            op.execute(
                sa.text(f'ALTER TABLE "{table_name}" VALIDATE CONSTRAINT "{fk_name}"')
            )


def migrate_business_fks_to_dp() -> None:
    """Idempotently migrate all 13 business product FKs from `products` to `distributor_products`."""
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())
    if "distributor_products" not in existing_tables:
        return

    has_legacy_products = "products" in existing_tables

    if has_legacy_products:
        # 1. Backfill any legacy `products` rows that do not yet exist in `distributor_products`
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
                    GREATEST(COALESCE(p.boxes_per_carton, 1), 1),
                    NULL,
                    COALESCE(p.status, 'active'),
                    COALESCE(p.created_at, NOW()),
                    NOW()
                FROM products p
                LEFT JOIN product_units u ON u.id = p.unit_id
                WHERE COALESCE(NULLIF(TRIM(p.npp_code), ''), NULLIF(TRIM(p.sku), '')) IS NOT NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM distributor_products dp
                    WHERE UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku)))
                       OR UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(p.sku))
                )
                ORDER BY UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku))), p.id ASC
                ON CONFLICT DO NOTHING
                """
            )
        )

        # 2. Build temporary mapping old products.id -> canonical distributor_products.id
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

    # 3. Repoint all 13 business tables to distributor_products.id safely
    for table_name, col_name, ondelete in BUSINESS_PRODUCT_FKS:
        if table_name not in existing_tables:
            continue

        fks = _get_fks_for_column(table_name, col_name)
        has_products_fk = any(fk.get("referred_table") == "products" for fk in fks)
        has_dp_fk = any(fk.get("referred_table") == "distributor_products" for fk in fks)

        # Nếu đã chuyển hoàn tất sang distributor_products và không còn FK trỏ sang products -> bỏ qua
        if has_dp_fk and not has_products_fk:
            continue

        _drop_fks_referencing_table(table_name, col_name, "products")

        # Chỉ remap old_id -> new_id nếu bảng vẫn đang có FK trỏ sang products (tránh remap nhầm lần 2)
        if has_legacy_products and has_products_fk:
            if table_name == "promotion_rule_reward_products":
                # Tránh UniqueViolation trên composite PK (promotion_rule_id, product_id) khi nhiều old_id gộp về 1 new_id
                op.execute(
                    sa.text(
                        """
                        DELETE FROM promotion_rule_reward_products t
                        USING _tmp_legacy_product_map m
                        WHERE t.product_id = m.old_id
                          AND m.new_id IS NOT NULL
                          AND EXISTS (
                              SELECT 1
                              FROM promotion_rule_reward_products t2
                              LEFT JOIN _tmp_legacy_product_map m2 ON m2.old_id = t2.product_id
                              WHERE t2.promotion_rule_id = t.promotion_rule_id
                                AND COALESCE(m2.new_id, t2.product_id) = m.new_id
                                AND t2.product_id < t.product_id
                          )
                        """
                    )
                )
            op.execute(
                sa.text(
                    f"""
                    UPDATE "{table_name}" t
                    SET "{col_name}" = m.new_id
                    FROM _tmp_legacy_product_map m
                    WHERE t."{col_name}" = m.old_id
                      AND m.new_id IS NOT NULL
                    """
                )
            )

        _ensure_dp_fk_postgres(table_name, col_name, ondelete)

    if has_legacy_products:
        op.execute(sa.text("DROP TABLE IF EXISTS _tmp_legacy_product_map"))


def upgrade() -> None:
    migrate_business_fks_to_dp()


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

"""Migrate price_list_items.product_id FK to distributor_products, add price_lists.distributor_id,
and align monetary column types (NUMERIC(14, 2)).

Revision ID: 20261224_pricelist_dp_fk
Revises: 20261224_einvoice_dedup
Create Date: 2026-12-24
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261224_pricelist_dp_fk"
down_revision = "20261224_einvoice_dedup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    is_pg = bind.dialect.name == "postgresql"

    # 1. Add distributor_id to price_lists
    if "price_lists" in existing_tables:
        cols = {c["name"] for c in inspector.get_columns("price_lists")}
        if "distributor_id" not in cols:
            op.add_column("price_lists", sa.Column("distributor_id", sa.Integer(), nullable=True))
            if is_pg:
                op.create_foreign_key(
                    "fk_price_lists_distributor_id",
                    "price_lists",
                    "distributors",
                    ["distributor_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
        idxs = {i["name"] for i in inspector.get_indexes("price_lists")}
        if "ix_price_lists_distributor_id" not in idxs:
            op.create_index("ix_price_lists_distributor_id", "price_lists", ["distributor_id"])

    # 2. Repoint price_list_items.product_id -> distributor_products(id) on PostgreSQL
    if is_pg and "price_list_items" in existing_tables and "distributor_products" in existing_tables:
        fk_rows = bind.execute(
            sa.text(
                """
                SELECT c.conname, rt.relname AS ref_table
                FROM pg_constraint c
                JOIN pg_class t ON t.oid = c.conrelid
                JOIN pg_class rt ON rt.oid = c.confrelid
                JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(c.conkey)
                WHERE c.contype = 'f'
                  AND t.relname = 'price_list_items'
                  AND a.attname = 'product_id'
                """
            )
        ).all()

        has_legacy = any(ref == "products" for _, ref in fk_rows)
        has_dp = any(ref == "distributor_products" for _, ref in fk_rows)

        if has_legacy:
            for conname, ref in fk_rows:
                if ref == "products":
                    op.execute(sa.text(f'ALTER TABLE price_list_items DROP CONSTRAINT IF EXISTS "{conname}"'))
            if "products" in existing_tables:
                bind.execute(
                    sa.text(
                        """
                        UPDATE price_list_items pli
                        SET product_id = sub.new_id
                        FROM (
                            SELECT
                                p.id AS old_id,
                                COALESCE(
                                    (SELECT MIN(dp.id) FROM distributor_products dp
                                     WHERE UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku)))),
                                    (SELECT MIN(dp.id) FROM distributor_products dp
                                     WHERE UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(p.sku)))
                                ) AS new_id
                            FROM products p
                        ) sub
                        WHERE pli.product_id = sub.old_id AND sub.new_id IS NOT NULL
                        """
                    )
                )
        if not has_dp:
            op.execute(
                sa.text(
                    'ALTER TABLE price_list_items ADD CONSTRAINT fk_price_list_items_product_id_dp '
                    'FOREIGN KEY (product_id) REFERENCES distributor_products(id) NOT VALID'
                )
            )

    # 3. Align DOUBLE PRECISION -> NUMERIC(14, 2) for monetary columns on PostgreSQL
    if is_pg:
        if "stores" in existing_tables:
            op.execute(
                sa.text(
                    "ALTER TABLE stores ALTER COLUMN credit_limit TYPE NUMERIC(14, 2) "
                    "USING ROUND(COALESCE(credit_limit, 0)::numeric, 2)"
                )
            )
        if "distributor_products" in existing_tables:
            op.execute(
                sa.text(
                    "ALTER TABLE distributor_products ALTER COLUMN unit_price TYPE NUMERIC(14, 2) "
                    "USING ROUND(COALESCE(unit_price, 0)::numeric, 2)"
                )
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    is_pg = bind.dialect.name == "postgresql"

    if "price_lists" in existing_tables:
        idxs = {i["name"] for i in inspector.get_indexes("price_lists")}
        if "ix_price_lists_distributor_id" in idxs:
            op.drop_index("ix_price_lists_distributor_id", table_name="price_lists")
        cols = {c["name"] for c in inspector.get_columns("price_lists")}
        if "distributor_id" in cols:
            if is_pg:
                try:
                    op.drop_constraint("fk_price_lists_distributor_id", "price_lists", type_="foreignkey")
                except Exception:
                    pass
            op.drop_column("price_lists", "distributor_id")

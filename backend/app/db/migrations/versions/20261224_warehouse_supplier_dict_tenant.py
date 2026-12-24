"""Scope warehouses and supplier_dictionaries per distributor (multi-tenant isolation).

Revision ID: 20261224_wh_sup_tenant
Revises: 20261224_pricelist_dp_fk
Create Date: 2026-12-24
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261224_wh_sup_tenant"
down_revision = "20261224_pricelist_dp_fk"
branch_labels = None
depends_on = None


def _has_column(inspector: sa.Inspector, table_name: str, col_name: str) -> bool:
    return any(c["name"] == col_name for c in inspector.get_columns(table_name))


def _has_index(inspector: sa.Inspector, table_name: str, idx_name: str) -> bool:
    return any(i["name"] == idx_name for i in inspector.get_indexes(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    is_pg = bind.dialect.name == "postgresql"

    # 1. warehouses: ensure distributor_id + per-distributor unique code
    if "warehouses" in existing_tables:
        if not _has_column(inspector, "warehouses", "distributor_id"):
            op.add_column("warehouses", sa.Column("distributor_id", sa.Integer(), nullable=True))
            if is_pg:
                op.create_foreign_key(
                    "fk_warehouses_distributor_id",
                    "warehouses",
                    "distributors",
                    ["distributor_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
        if not _has_index(inspector, "warehouses", "ix_warehouses_distributor_id"):
            op.create_index("ix_warehouses_distributor_id", "warehouses", ["distributor_id"])
        if is_pg:
            # Drop legacy global unique constraint/index on warehouses.code if present
            uq_rows = bind.execute(
                sa.text(
                    """
                    SELECT c.conname
                    FROM pg_constraint c
                    JOIN pg_class t ON t.oid = c.conrelid
                    WHERE t.relname = 'warehouses'
                      AND c.contype = 'u'
                      AND pg_get_constraintdef(c.oid) = 'UNIQUE (code)'
                    """
                )
            ).all()
            for (conname,) in uq_rows:
                op.execute(sa.text(f'ALTER TABLE warehouses DROP CONSTRAINT IF EXISTS "{conname}"'))
            op.execute(
                sa.text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_warehouses_dist_code "
                    "ON warehouses (distributor_id, code)"
                )
            )

    # 2. supplier_dictionaries: add distributor_id + per-distributor unique standard_name
    if "supplier_dictionaries" in existing_tables:
        if not _has_column(inspector, "supplier_dictionaries", "distributor_id"):
            op.add_column(
                "supplier_dictionaries",
                sa.Column("distributor_id", sa.Integer(), nullable=True),
            )
            if is_pg:
                op.create_foreign_key(
                    "fk_supplier_dictionaries_distributor_id",
                    "supplier_dictionaries",
                    "distributors",
                    ["distributor_id"],
                    ["id"],
                    ondelete="CASCADE",
                )
        if not _has_index(inspector, "supplier_dictionaries", "ix_supplier_dictionaries_distributor_id"):
            op.create_index(
                "ix_supplier_dictionaries_distributor_id",
                "supplier_dictionaries",
                ["distributor_id"],
            )
        if is_pg:
            uq_rows = bind.execute(
                sa.text(
                    """
                    SELECT c.conname
                    FROM pg_constraint c
                    JOIN pg_class t ON t.oid = c.conrelid
                    WHERE t.relname = 'supplier_dictionaries'
                      AND c.contype = 'u'
                      AND pg_get_constraintdef(c.oid) = 'UNIQUE (standard_name)'
                    """
                )
            ).all()
            for (conname,) in uq_rows:
                op.execute(
                    sa.text(f'ALTER TABLE supplier_dictionaries DROP CONSTRAINT IF EXISTS "{conname}"')
                )
            # Also drop standalone unique index on standard_name if created by SQLAlchemy unique=True
            idx_rows = bind.execute(
                sa.text(
                    """
                    SELECT indexname
                    FROM pg_indexes
                    WHERE tablename = 'supplier_dictionaries'
                      AND indexdef ILIKE 'CREATE UNIQUE INDEX% (standard_name)%'
                    """
                )
            ).all()
            for (idxname,) in idx_rows:
                op.execute(sa.text(f'DROP INDEX IF EXISTS "{idxname}"'))
            op.execute(
                sa.text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_supplier_dict_dist_name "
                    "ON supplier_dictionaries (distributor_id, standard_name)"
                )
            )

    # 3. Backfill legacy NULL distributor_id records to NPP Trung Dong (or earliest distributor)
    if "distributors" in existing_tables:
        default_dist_id = bind.execute(
            sa.text(
                """
                SELECT id FROM distributors
                WHERE UPPER(COALESCE(code, '')) LIKE '%TRUNG%DONG%'
                   OR UPPER(COALESCE(name, '')) LIKE '%TRUNG ĐÔNG%'
                   OR UPPER(COALESCE(name, '')) LIKE '%TRUNG DONG%'
                ORDER BY id ASC
                LIMIT 1
                """
            )
        ).scalar()
        if default_dist_id is None:
            default_dist_id = bind.execute(
                sa.text("SELECT id FROM distributors ORDER BY id ASC LIMIT 1")
            ).scalar()

        if default_dist_id is not None:
            if "warehouses" in existing_tables:
                if "inventory_lots" in existing_tables and "distributor_products" in existing_tables:
                    bind.execute(
                        sa.text(
                            """
                            UPDATE warehouses
                            SET distributor_id = (
                                SELECT dp.distributor_id
                                FROM inventory_lots il
                                JOIN distributor_products dp ON dp.id = il.product_id
                                WHERE il.warehouse_id = warehouses.id
                                  AND dp.distributor_id IS NOT NULL
                                GROUP BY dp.distributor_id
                                ORDER BY COUNT(*) DESC
                                LIMIT 1
                            )
                            WHERE distributor_id IS NULL
                            """
                        )
                    )
                bind.execute(
                    sa.text(
                        "UPDATE warehouses SET distributor_id = :did WHERE distributor_id IS NULL"
                    ),
                    {"did": default_dist_id},
                )
            if "supplier_dictionaries" in existing_tables:
                bind.execute(
                    sa.text(
                        "UPDATE supplier_dictionaries SET distributor_id = :did WHERE distributor_id IS NULL"
                    ),
                    {"did": default_dist_id},
                )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("DROP INDEX IF EXISTS uq_supplier_dict_dist_name"))
        op.execute(sa.text("DROP INDEX IF EXISTS uq_warehouses_dist_code"))

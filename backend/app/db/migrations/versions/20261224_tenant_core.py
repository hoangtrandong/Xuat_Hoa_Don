"""Add distributor_id to core operational, finance, delivery, and audit tables for multi-tenant isolation.

Revision ID: 20261224_tenant_core
Revises: 20261223_cqt_mappings
Create Date: 2026-12-24
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261224_tenant_core"
down_revision = "20261223_cqt_mappings"
branch_labels = None
depends_on = None

_TABLES = [
    "employees",
    "warehouses",
    "vehicles",
    "delivery_requests",
    "delivery_orders",
    "sales_orders",
    "payments",
    "receivables",
    "debt_ledger_entries",
    "debt_transfers",
    "cash_receipts",
    "delivery_returns",
    "bank_receipts",
    "promotions",
    "audit_logs",
    "background_jobs",
]


def _has_column(inspector: sa.Inspector, table_name: str, column_name: str) -> bool:
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def _has_index(inspector: sa.Inspector, table_name: str, index_name: str) -> bool:
    return any(idx["name"] == index_name for idx in inspector.get_indexes(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    is_pg = bind.dialect.name == "postgresql"

    for table in _TABLES:
        if table not in existing_tables:
            continue
        if not _has_column(inspector, table, "distributor_id"):
            op.add_column(
                table,
                sa.Column("distributor_id", sa.Integer(), nullable=True),
            )
            if is_pg:
                op.create_foreign_key(
                    f"fk_{table}_distributor_id",
                    table,
                    "distributors",
                    ["distributor_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
        idx_name = f"ix_{table}_distributor_id"
        if not _has_index(inspector, table, idx_name):
            op.create_index(idx_name, table, ["distributor_id"])

    # Safe backfill from related entities (PostgreSQL & SQLite compatible)
    if "sales_orders" in existing_tables and "customers" in existing_tables:
        bind.execute(
            sa.text(
                """
                UPDATE sales_orders
                SET distributor_id = (
                    SELECT c.distributor_id FROM customers c WHERE c.id = sales_orders.customer_id
                )
                WHERE distributor_id IS NULL
                """
            )
        )
    if "payments" in existing_tables and "customers" in existing_tables:
        bind.execute(
            sa.text(
                """
                UPDATE payments
                SET distributor_id = (
                    SELECT c.distributor_id FROM customers c WHERE c.id = payments.customer_id
                )
                WHERE distributor_id IS NULL
                """
            )
        )
    if "receivables" in existing_tables and "customers" in existing_tables:
        bind.execute(
            sa.text(
                """
                UPDATE receivables
                SET distributor_id = (
                    SELECT c.distributor_id FROM customers c WHERE c.id = receivables.customer_id
                )
                WHERE distributor_id IS NULL
                """
            )
        )
    if "delivery_orders" in existing_tables and "stores" in existing_tables:
        bind.execute(
            sa.text(
                """
                UPDATE delivery_orders
                SET distributor_id = (
                    SELECT s.distributor_id FROM stores s WHERE s.id = delivery_orders.store_id
                )
                WHERE distributor_id IS NULL AND store_id IS NOT NULL
                """
            )
        )
    if "bank_receipts" in existing_tables and "stores" in existing_tables:
        bind.execute(
            sa.text(
                """
                UPDATE bank_receipts
                SET distributor_id = COALESCE(
                    (SELECT s.distributor_id FROM stores s WHERE s.id = bank_receipts.store_id),
                    (SELECT c.distributor_id FROM customers c WHERE c.id = bank_receipts.customer_id)
                )
                WHERE distributor_id IS NULL
                """
            )
        )
    if "employees" in existing_tables and "users" in existing_tables:
        bind.execute(
            sa.text(
                """
                UPDATE employees
                SET distributor_id = (
                    SELECT u.distributor_id FROM users u
                    WHERE u.employee_id = employees.id AND u.distributor_id IS NOT NULL
                    LIMIT 1
                )
                WHERE distributor_id IS NULL
                """
            )
        )
    if "audit_logs" in existing_tables and "users" in existing_tables:
        bind.execute(
            sa.text(
                """
                UPDATE audit_logs
                SET distributor_id = (
                    SELECT u.distributor_id FROM users u WHERE u.id = audit_logs.actor_user_id
                )
                WHERE distributor_id IS NULL AND actor_user_id IS NOT NULL
                """
            )
        )

    # Nếu hệ thống chỉ có đúng 1 NPP đang hoạt động, gán mặc định các bản ghi cũ còn NULL về NPP đó
    if "distributors" in existing_tables:
        dist_ids = [
            row[0]
            for row in bind.execute(sa.text("SELECT id FROM distributors ORDER BY id ASC")).all()
        ]
        if len(dist_ids) == 1:
            sole_dist_id = dist_ids[0]
            for table in _TABLES:
                if table in existing_tables:
                    bind.execute(
                        sa.text(f"UPDATE {table} SET distributor_id = :did WHERE distributor_id IS NULL"),
                        {"did": sole_dist_id},
                    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    is_pg = bind.dialect.name == "postgresql"

    for table in reversed(_TABLES):
        if table not in existing_tables:
            continue
        idx_name = f"ix_{table}_distributor_id"
        if _has_index(inspector, table, idx_name):
            op.drop_index(idx_name, table_name=table)
        if _has_column(inspector, table, "distributor_id"):
            if is_pg:
                try:
                    op.drop_constraint(f"fk_{table}_distributor_id", table, type_="foreignkey")
                except Exception:
                    pass
            op.drop_column(table, "distributor_id")

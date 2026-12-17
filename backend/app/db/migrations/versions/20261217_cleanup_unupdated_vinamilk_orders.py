"""Clean up legacy Vinamilk snapshots not in warehouse-updated status

Revision ID: 20261217_cleanup_vnm_unupdated
Revises: 20261216_intrust_einvoice
Create Date: 2026-12-17 22:15:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = "20261217_cleanup_vnm_unupdated"
down_revision = "20261216_intrust_einvoice"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "vinamilk_order_snapshots" not in tables:
        return

    has_alloc = "vinamilk_order_allocations" in tables
    has_dr = "delivery_request_orders" in tables and "delivery_requests" in tables
    has_do = "delivery_order_sources" in tables and "delivery_orders" in tables

    protected_clauses: list[str] = []
    if has_dr:
        protected_clauses.append(
            """
            UPPER(COALESCE(s.order_number, '')) NOT IN (
                SELECT UPPER(dro.order_number)
                FROM delivery_request_orders dro
                JOIN delivery_requests dr ON dr.id = dro.delivery_request_id
                WHERE UPPER(COALESCE(dr.status, '')) <> 'CANCELLED'
                  AND dro.order_number IS NOT NULL
            )
            """
        )
    if has_do:
        protected_clauses.append(
            """
            UPPER(COALESCE(s.order_number, '')) NOT IN (
                SELECT UPPER(dos.order_number)
                FROM delivery_order_sources dos
                JOIN delivery_orders d ON d.id = dos.delivery_order_id
                WHERE UPPER(COALESCE(d.status, '')) NOT IN ('DRAFT', 'CANCELLED')
                  AND dos.order_number IS NOT NULL
            )
            """
        )

    where_sql = """
        s.is_synthetic = FALSE
        AND s.warehouse_updated = FALSE
        AND (
            UPPER(COALESCE(s.sync_source, '')) = 'VINAMILK'
            OR (
                s.sync_source IS NULL
                AND (
                    s.processing_status IS NULL
                    OR UPPER(s.processing_status) = 'NCC:VINAMILK'
                )
            )
        )
        AND UPPER(COALESCE(s.order_number, '')) NOT LIKE 'TC-%'
        AND UPPER(COALESCE(s.order_number, '')) NOT LIKE 'TD-%'
        AND UPPER(COALESCE(s.order_number, '')) NOT LIKE 'GD-%'
    """
    if protected_clauses:
        where_sql += " AND " + " AND ".join(protected_clauses)

    target_ids = [
        row[0]
        for row in bind.execute(
            sa.text(f"SELECT s.id FROM vinamilk_order_snapshots s WHERE {where_sql}")
        ).fetchall()
    ]
    if not target_ids:
        return

    chunk_size = 500
    for start in range(0, len(target_ids), chunk_size):
        chunk = target_ids[start : start + chunk_size]
        if has_alloc:
            bind.execute(
                sa.text(
                    "DELETE FROM vinamilk_order_allocations WHERE snapshot_id IN :ids"
                ).bindparams(sa.bindparam("ids", expanding=True)),
                {"ids": chunk},
            )
        bind.execute(
            sa.text(
                "DELETE FROM vinamilk_order_snapshots WHERE id IN :ids"
            ).bindparams(sa.bindparam("ids", expanding=True)),
            {"ids": chunk},
        )


def downgrade() -> None:
    # Data cleanup is irreversible.
    pass

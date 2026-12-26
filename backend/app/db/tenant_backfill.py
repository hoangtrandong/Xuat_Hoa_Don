"""Fast, idempotent backfill for NULL distributor_id on delivery_orders, delivery_requests, and employees.

Used both by Alembic migration `20261226_do_dist_backfill` and as a startup safety-net
in `app.main` so that even if `timeout 60 alembic upgrade head || true` skipped or timed out,
legacy/unassigned records are still repaired quickly (<1s) without full-table scans.
"""
from __future__ import annotations

import logging
import sqlalchemy as sa
from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)


def _resolve_default_distributor_id(conn: Connection) -> int | None:
    """Ưu tiên NPP Trung Đông (NPP gốc trước khi tách multi-tenant), fallback NPP đầu tiên theo id."""
    default_id = conn.execute(
        sa.text(
            """
            SELECT id FROM distributors
            WHERE UPPER(name) LIKE '%TRUNG%' OR UPPER(code) LIKE '%TRUNG%'
            ORDER BY id ASC
            LIMIT 1
            """
        )
    ).scalar()
    if default_id is None:
        default_id = conn.execute(
            sa.text("SELECT id FROM distributors ORDER BY id ASC LIMIT 1")
        ).scalar()
    return int(default_id) if default_id is not None else None


def backfill_do_and_employee_distributors(conn: Connection) -> dict[str, int]:
    """Điền distributor_id cho các bản ghi đang NULL ở employees, delivery_requests, delivery_orders.

    Tối ưu tốc độ:
    - Thoát sớm ngay lập tức nếu không còn bản ghi NULL nào.
    - Tránh correlated subquery với UPPER/TRIM trên toàn bảng vinamilk_order_snapshots.
    """
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())
    is_pg = conn.dialect.name == "postgresql"

    def _has_dist_col(table: str) -> bool:
        if table not in existing_tables:
            return False
        return any(c["name"] == "distributor_id" for c in inspector.get_columns(table))

    has_emp = _has_dist_col("employees")
    has_dr = _has_dist_col("delivery_requests")
    has_do = _has_dist_col("delivery_orders")

    if not (has_emp or has_dr or has_do):
        return {"employees": 0, "delivery_requests": 0, "delivery_orders": 0}

    emp_nulls = (
        int(conn.execute(sa.text("SELECT COUNT(*) FROM employees WHERE distributor_id IS NULL")).scalar() or 0)
        if has_emp
        else 0
    )
    dr_nulls = (
        int(conn.execute(sa.text("SELECT COUNT(*) FROM delivery_requests WHERE distributor_id IS NULL")).scalar() or 0)
        if has_dr
        else 0
    )
    do_nulls = (
        int(conn.execute(sa.text("SELECT COUNT(*) FROM delivery_orders WHERE distributor_id IS NULL")).scalar() or 0)
        if has_do
        else 0
    )

    if emp_nulls == 0 and dr_nulls == 0 and do_nulls == 0:
        return {"employees": 0, "delivery_requests": 0, "delivery_orders": 0}

    default_dist_id = _resolve_default_distributor_id(conn) if "distributors" in existing_tables else None

    # 1. Backfill employees.distributor_id
    if has_emp and emp_nulls > 0:
        if "users" in existing_tables:
            if is_pg:
                conn.execute(
                    sa.text(
                        """
                        UPDATE employees e
                        SET distributor_id = u.distributor_id
                        FROM users u
                        WHERE u.employee_id = e.id
                          AND u.distributor_id IS NOT NULL
                          AND e.distributor_id IS NULL
                        """
                    )
                )
            else:
                conn.execute(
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

        if "customers" in existing_tables:
            if is_pg:
                conn.execute(
                    sa.text(
                        """
                        UPDATE employees e
                        SET distributor_id = c.distributor_id
                        FROM customers c
                        WHERE c.staff_code = e.code
                          AND c.distributor_id IS NOT NULL
                          AND e.distributor_id IS NULL
                        """
                    )
                )
            else:
                conn.execute(
                    sa.text(
                        """
                        UPDATE employees
                        SET distributor_id = (
                            SELECT c.distributor_id FROM customers c
                            WHERE c.staff_code = employees.code AND c.distributor_id IS NOT NULL
                            LIMIT 1
                        )
                        WHERE distributor_id IS NULL
                        """
                    )
                )

        if default_dist_id is not None:
            conn.execute(
                sa.text("UPDATE employees SET distributor_id = :did WHERE distributor_id IS NULL"),
                {"did": default_dist_id},
            )

    # 2. Backfill delivery_requests.distributor_id
    if has_dr and dr_nulls > 0:
        if "warehouses" in existing_tables and _has_dist_col("warehouses"):
            if is_pg:
                conn.execute(
                    sa.text(
                        """
                        UPDATE delivery_requests dr
                        SET distributor_id = w.distributor_id
                        FROM warehouses w
                        WHERE w.id = dr.warehouse_id
                          AND w.distributor_id IS NOT NULL
                          AND dr.distributor_id IS NULL
                        """
                    )
                )
            else:
                conn.execute(
                    sa.text(
                        """
                        UPDATE delivery_requests
                        SET distributor_id = (
                            SELECT w.distributor_id FROM warehouses w
                            WHERE w.id = delivery_requests.warehouse_id AND w.distributor_id IS NOT NULL
                        )
                        WHERE distributor_id IS NULL AND warehouse_id IS NOT NULL
                        """
                    )
                )

        if default_dist_id is not None:
            conn.execute(
                sa.text("UPDATE delivery_requests SET distributor_id = :did WHERE distributor_id IS NULL"),
                {"did": default_dist_id},
            )

    # 3. Backfill delivery_orders.distributor_id
    if has_do and do_nulls > 0:
        if "stores" in existing_tables and _has_dist_col("stores"):
            if is_pg:
                conn.execute(
                    sa.text(
                        """
                        UPDATE delivery_orders d
                        SET distributor_id = s.distributor_id
                        FROM stores s
                        WHERE s.id = d.store_id
                          AND s.distributor_id IS NOT NULL
                          AND d.distributor_id IS NULL
                        """
                    )
                )
            else:
                conn.execute(
                    sa.text(
                        """
                        UPDATE delivery_orders
                        SET distributor_id = (
                            SELECT s.distributor_id FROM stores s
                            WHERE s.id = delivery_orders.store_id AND s.distributor_id IS NOT NULL
                        )
                        WHERE distributor_id IS NULL AND store_id IS NOT NULL
                        """
                    )
                )

        if has_dr:
            if is_pg:
                conn.execute(
                    sa.text(
                        """
                        UPDATE delivery_orders d
                        SET distributor_id = dr.distributor_id
                        FROM delivery_requests dr
                        WHERE dr.id = d.delivery_request_id
                          AND dr.distributor_id IS NOT NULL
                          AND d.distributor_id IS NULL
                        """
                    )
                )
            else:
                conn.execute(
                    sa.text(
                        """
                        UPDATE delivery_orders
                        SET distributor_id = (
                            SELECT dr.distributor_id FROM delivery_requests dr
                            WHERE dr.id = delivery_orders.delivery_request_id AND dr.distributor_id IS NOT NULL
                        )
                        WHERE distributor_id IS NULL AND delivery_request_id IS NOT NULL
                        """
                    )
                )

        if "customers" in existing_tables and _has_dist_col("customers"):
            if is_pg:
                conn.execute(
                    sa.text(
                        """
                        UPDATE delivery_orders d
                        SET distributor_id = c.distributor_id
                        FROM customers c
                        WHERE c.code = d.customer_code
                          AND c.distributor_id IS NOT NULL
                          AND d.distributor_id IS NULL
                        """
                    )
                )
            else:
                conn.execute(
                    sa.text(
                        """
                        UPDATE delivery_orders
                        SET distributor_id = (
                            SELECT c.distributor_id FROM customers c
                            WHERE c.code = delivery_orders.customer_code AND c.distributor_id IS NOT NULL
                            LIMIT 1
                        )
                        WHERE distributor_id IS NULL AND customer_code IS NOT NULL
                        """
                    )
                )

        if has_emp:
            if is_pg:
                conn.execute(
                    sa.text(
                        """
                        UPDATE delivery_orders d
                        SET distributor_id = e.distributor_id
                        FROM employees e
                        WHERE e.id = d.employee_id
                          AND e.distributor_id IS NOT NULL
                          AND d.distributor_id IS NULL
                        """
                    )
                )
            else:
                conn.execute(
                    sa.text(
                        """
                        UPDATE delivery_orders
                        SET distributor_id = (
                            SELECT e.distributor_id FROM employees e
                            WHERE e.id = delivery_orders.employee_id AND e.distributor_id IS NOT NULL
                        )
                        WHERE distributor_id IS NULL AND employee_id IS NOT NULL
                        """
                    )
                )

        # Fallback cuối cùng cho các DO vẫn còn NULL (VD: DO nháp chưa gắn CH/NV)
        if default_dist_id is not None:
            conn.execute(
                sa.text("UPDATE delivery_orders SET distributor_id = :did WHERE distributor_id IS NULL"),
                {"did": default_dist_id},
            )

    emp_after = (
        int(conn.execute(sa.text("SELECT COUNT(*) FROM employees WHERE distributor_id IS NULL")).scalar() or 0)
        if has_emp
        else 0
    )
    dr_after = (
        int(conn.execute(sa.text("SELECT COUNT(*) FROM delivery_requests WHERE distributor_id IS NULL")).scalar() or 0)
        if has_dr
        else 0
    )
    do_after = (
        int(conn.execute(sa.text("SELECT COUNT(*) FROM delivery_orders WHERE distributor_id IS NULL")).scalar() or 0)
        if has_do
        else 0
    )

    fixed = {
        "employees": max(0, emp_nulls - emp_after),
        "delivery_requests": max(0, dr_nulls - dr_after),
        "delivery_orders": max(0, do_nulls - do_after),
    }
    if any(fixed.values()):
        logger.info("Backfilled NULL distributor_id: %s", fixed)
    return fixed

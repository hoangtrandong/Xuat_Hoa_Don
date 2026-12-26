"""Backfill NULL distributor_id on delivery_orders created after 2026-12-24 tenant migration.

Revision ID: 20261226_do_dist_backfill
Revises: 20261224_wh_sup_tenant
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261226_do_dist_backfill"
down_revision = "20261224_wh_sup_tenant"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    if "delivery_orders" not in existing_tables:
        return

    cols = {c["name"] for c in inspector.get_columns("delivery_orders")}
    if "distributor_id" not in cols:
        return

    if "stores" in existing_tables:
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

    if "customers" in existing_tables:
        bind.execute(
            sa.text(
                """
                UPDATE delivery_orders
                SET distributor_id = (
                    SELECT c.distributor_id
                    FROM customers c
                    WHERE UPPER(TRIM(c.code)) = UPPER(TRIM(delivery_orders.customer_code))
                      AND c.distributor_id IS NOT NULL
                    LIMIT 1
                )
                WHERE distributor_id IS NULL
                  AND customer_code IS NOT NULL
                  AND TRIM(customer_code) <> ''
                """
            )
        )

    if "delivery_requests" in existing_tables:
        bind.execute(
            sa.text(
                """
                UPDATE delivery_orders
                SET distributor_id = (
                    SELECT dr.distributor_id
                    FROM delivery_requests dr
                    WHERE dr.id = delivery_orders.delivery_request_id
                )
                WHERE distributor_id IS NULL AND delivery_request_id IS NOT NULL
                """
            )
        )

    if (
        "delivery_order_sources" in existing_tables
        and "vinamilk_order_snapshots" in existing_tables
        and "distributors" in existing_tables
    ):
        bind.execute(
            sa.text(
                """
                UPDATE delivery_orders
                SET distributor_id = (
                    SELECT d.id
                    FROM delivery_order_sources dos
                    JOIN vinamilk_order_snapshots vos
                      ON UPPER(TRIM(vos.order_number)) = UPPER(TRIM(dos.order_number))
                    JOIN distributors d
                      ON UPPER(TRIM(d.code)) = UPPER(TRIM(vos.distributor_code))
                    WHERE dos.delivery_order_id = delivery_orders.id
                      AND vos.distributor_code IS NOT NULL
                      AND TRIM(vos.distributor_code) <> ''
                    LIMIT 1
                )
                WHERE distributor_id IS NULL
                """
            )
        )

    if "employees" in existing_tables:
        bind.execute(
            sa.text(
                """
                UPDATE delivery_orders
                SET distributor_id = (
                    SELECT e.distributor_id
                    FROM employees e
                    WHERE e.id = delivery_orders.employee_id
                )
                WHERE distributor_id IS NULL AND employee_id IS NOT NULL
                """
            )
        )

        emp_cols = {c["name"] for c in inspector.get_columns("employees")}
        if "distributor_id" in emp_cols:
            if "users" in existing_tables:
                bind.execute(
                    sa.text(
                        """
                        UPDATE employees
                        SET distributor_id = (
                            SELECT u.distributor_id
                            FROM users u
                            WHERE u.employee_id = employees.id
                              AND u.distributor_id IS NOT NULL
                            LIMIT 1
                        )
                        WHERE distributor_id IS NULL
                        """
                    )
                )

            bind.execute(
                sa.text(
                    """
                    UPDATE employees
                    SET distributor_id = (
                        SELECT d.distributor_id
                        FROM delivery_orders d
                        WHERE (d.employee_id = employees.id OR d.sales_employee_id = employees.id)
                          AND d.distributor_id IS NOT NULL
                        ORDER BY d.id DESC
                        LIMIT 1
                    )
                    WHERE distributor_id IS NULL
                    """
                )
            )

            if "delivery_request_orders" in existing_tables and "delivery_requests" in existing_tables:
                bind.execute(
                    sa.text(
                        """
                        UPDATE employees
                        SET distributor_id = (
                            SELECT dr.distributor_id
                            FROM delivery_request_orders dro
                            JOIN delivery_requests dr ON dr.id = dro.delivery_request_id
                            WHERE dro.employee_id = employees.id
                              AND dr.distributor_id IS NOT NULL
                            ORDER BY dro.id DESC
                            LIMIT 1
                        )
                        WHERE distributor_id IS NULL
                        """
                    )
                )

            if "customers" in existing_tables:
                bind.execute(
                    sa.text(
                        """
                        UPDATE employees
                        SET distributor_id = (
                            SELECT c.distributor_id
                            FROM customers c
                            WHERE UPPER(TRIM(c.staff_code)) = UPPER(TRIM(employees.code))
                              AND c.distributor_id IS NOT NULL
                            LIMIT 1
                        )
                        WHERE distributor_id IS NULL
                          AND code IS NOT NULL
                          AND TRIM(code) <> ''
                        """
                    )
                )

            # Fallback cho các nhân viên legacy (tạo trước khi tách multi-tenant) vẫn còn NULL:
            # ưu tiên gán về NPP Trung Đông (hoặc NPP gốc đầu tiên trong bảng distributors).
            if "distributors" in existing_tables:
                default_dist_id = bind.execute(
                    sa.text(
                        """
                        SELECT id FROM distributors
                        WHERE UPPER(name) LIKE '%TRUNG%' OR UPPER(code) LIKE '%TRUNG%'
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
                    bind.execute(
                        sa.text(
                            "UPDATE employees SET distributor_id = :did WHERE distributor_id IS NULL"
                        ),
                        {"did": default_dist_id},
                    )
                    # Đồng thời bổ sung lại delivery_orders nếu trước đó chưa có distributor_id do employee bị NULL
                    bind.execute(
                        sa.text(
                            """
                            UPDATE delivery_orders
                            SET distributor_id = (
                                SELECT e.distributor_id
                                FROM employees e
                                WHERE e.id = delivery_orders.employee_id
                            )
                            WHERE distributor_id IS NULL AND employee_id IS NOT NULL
                            """
                        )
                    )


def downgrade() -> None:
    pass

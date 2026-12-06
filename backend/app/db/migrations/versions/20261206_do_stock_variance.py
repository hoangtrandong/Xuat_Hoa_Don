"""Add stock variance fields (Âm kho / Dương kho) to delivery_orders

Revision ID: 20261206_do_variance
Revises: 20261202_dms_non_inv
Create Date: 2026-12-06 14:35:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = "20261206_do_variance"
down_revision = "20261202_dms_non_inv"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "delivery_orders" not in set(insp.get_table_names()):
        return

    existing_cols = {c["name"] for c in insp.get_columns("delivery_orders")}

    if "variance_type" not in existing_cols:
        op.add_column(
            "delivery_orders",
            sa.Column("variance_type", sa.String(30), nullable=False, server_default="NORMAL"),
        )
        op.create_index("ix_delivery_orders_variance_type", "delivery_orders", ["variance_type"])

    if "approval_status" not in existing_cols:
        op.add_column(
            "delivery_orders",
            sa.Column("approval_status", sa.String(30), nullable=False, server_default="APPROVED"),
        )
        op.create_index("ix_delivery_orders_approval_status", "delivery_orders", ["approval_status"])

    if "offset_target_do_id" not in existing_cols:
        op.add_column(
            "delivery_orders",
            sa.Column(
                "offset_target_do_id",
                sa.Integer(),
                sa.ForeignKey("delivery_orders.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
        op.create_index("ix_delivery_orders_offset_target_do_id", "delivery_orders", ["offset_target_do_id"])

    if "sales_employee_id" not in existing_cols:
        op.add_column(
            "delivery_orders",
            sa.Column(
                "sales_employee_id",
                sa.Integer(),
                sa.ForeignKey("employees.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
        op.create_index("ix_delivery_orders_sales_employee_id", "delivery_orders", ["sales_employee_id"])

    if "sales_employee_code" not in existing_cols:
        op.add_column(
            "delivery_orders",
            sa.Column("sales_employee_code", sa.String(30), nullable=True),
        )
        op.create_index("ix_delivery_orders_sales_employee_code", "delivery_orders", ["sales_employee_code"])

    if "sales_employee_name" not in existing_cols:
        op.add_column(
            "delivery_orders",
            sa.Column("sales_employee_name", sa.String(120), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "delivery_orders" not in set(insp.get_table_names()):
        return

    existing_cols = {c["name"] for c in insp.get_columns("delivery_orders")}
    if "sales_employee_name" in existing_cols:
        op.drop_column("delivery_orders", "sales_employee_name")
    if "sales_employee_code" in existing_cols:
        op.drop_index("ix_delivery_orders_sales_employee_code", table_name="delivery_orders")
        op.drop_column("delivery_orders", "sales_employee_code")
    if "sales_employee_id" in existing_cols:
        op.drop_index("ix_delivery_orders_sales_employee_id", table_name="delivery_orders")
        op.drop_column("delivery_orders", "sales_employee_id")
    if "offset_target_do_id" in existing_cols:
        op.drop_index("ix_delivery_orders_offset_target_do_id", table_name="delivery_orders")
        op.drop_column("delivery_orders", "offset_target_do_id")
    if "approval_status" in existing_cols:
        op.drop_index("ix_delivery_orders_approval_status", table_name="delivery_orders")
        op.drop_column("delivery_orders", "approval_status")
    if "variance_type" in existing_cols:
        op.drop_index("ix_delivery_orders_variance_type", table_name="delivery_orders")
        op.drop_column("delivery_orders", "variance_type")

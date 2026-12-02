"""Add dms_non_invoice_products table for DMS products excluded from invoicing

Revision ID: 20261202_dms_non_inv
Revises: 20261130_o2c_p1_p2
Create Date: 2026-12-02 22:35:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = "20261202_dms_non_inv"
down_revision = "20261130_o2c_p1_p2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    if "dms_non_invoice_products" not in existing_tables:
        op.create_table(
            "dms_non_invoice_products",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "distributor_id",
                sa.Integer(),
                sa.ForeignKey("distributors.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("product_code", sa.String(60), nullable=False),
            sa.Column("product_name", sa.String(255), nullable=False, server_default=""),
            sa.Column("supplier", sa.String(120), nullable=False, server_default=""),
            sa.Column("reason", sa.String(300), nullable=True),
            sa.Column("status", sa.String(20), nullable=False, server_default="active"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint(
                "distributor_id",
                "product_code",
                name="uq_dms_non_invoice_products_dist_code",
            ),
        )
        op.create_index(
            "ix_dms_non_invoice_products_distributor_id",
            "dms_non_invoice_products",
            ["distributor_id"],
        )
        op.create_index(
            "ix_dms_non_invoice_products_product_code",
            "dms_non_invoice_products",
            ["product_code"],
        )
        op.create_index(
            "ix_dms_non_invoice_products_status",
            "dms_non_invoice_products",
            ["status"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())
    if "dms_non_invoice_products" in existing_tables:
        op.drop_table("dms_non_invoice_products")

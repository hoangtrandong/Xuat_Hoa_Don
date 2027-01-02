"""Link delivery-order lines to source order snapshot lines.

Revision ID: 20270102_do_source_line
Revises: 20261227_role_rbac_dist
Create Date: 2027-01-02
"""
from alembic import op
import sqlalchemy as sa


revision = "20270102_do_source_line"
down_revision = "20261227_role_rbac_dist"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "delivery_order_items",
        sa.Column("source_order_line_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_do_item_source_order_line_id",
        "delivery_order_items",
        "vinamilk_order_snapshots",
        ["source_order_line_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_delivery_order_items_source_order_line_id",
        "delivery_order_items",
        ["source_order_line_id"],
    )
    op.execute(
        """
        UPDATE delivery_order_items
        SET source_order_line_id = (
            SELECT MIN(snapshot.id)
            FROM vinamilk_order_snapshots AS snapshot
            WHERE UPPER(snapshot.order_number) = UPPER(delivery_order_items.source_order_number)
              AND UPPER(snapshot.product_code) = UPPER(delivery_order_items.sku)
            HAVING COUNT(*) = 1
        )
        WHERE source_order_number IS NOT NULL
          AND source_order_line_id IS NULL
        """
    )
    op.create_table(
        "vinamilk_order_line_edits",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("distributor_code", sa.String(length=60), nullable=True),
        sa.Column("order_number", sa.String(length=120), nullable=False),
        sa.Column("source_line_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=20), nullable=False),
        sa.Column("old_product_code", sa.String(length=120), nullable=True),
        sa.Column("new_product_code", sa.String(length=120), nullable=True),
        sa.Column("old_product_name", sa.String(length=255), nullable=True),
        sa.Column("new_product_name", sa.String(length=255), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("old_unit_price", sa.Numeric(14, 2), nullable=True),
        sa.Column("new_unit_price", sa.Numeric(14, 2), nullable=True),
        sa.Column("old_amount", sa.Numeric(14, 2), nullable=True),
        sa.Column("new_amount", sa.Numeric(14, 2), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("performed_by", sa.String(length=120), nullable=True),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_vinamilk_order_line_edits_order_number",
        "vinamilk_order_line_edits",
        ["order_number"],
    )
    op.create_index(
        "ix_vnm_order_line_edits_order_created",
        "vinamilk_order_line_edits",
        ["order_number", "created_at"],
    )
    op.create_index(
        "ix_vnm_order_line_edits_line_id",
        "vinamilk_order_line_edits",
        ["source_line_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_vnm_order_line_edits_line_id", table_name="vinamilk_order_line_edits")
    op.drop_index("ix_vnm_order_line_edits_order_created", table_name="vinamilk_order_line_edits")
    op.drop_index("ix_vinamilk_order_line_edits_order_number", table_name="vinamilk_order_line_edits")
    op.drop_table("vinamilk_order_line_edits")
    op.drop_index("ix_delivery_order_items_source_order_line_id", table_name="delivery_order_items")
    op.drop_constraint("fk_do_item_source_order_line_id", "delivery_order_items", type_="foreignkey")
    op.drop_column("delivery_order_items", "source_order_line_id")

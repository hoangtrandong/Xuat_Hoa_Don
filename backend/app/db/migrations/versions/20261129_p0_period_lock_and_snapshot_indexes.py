"""P0: accounting_periods table + indexed distributor_code & sync_source on vinamilk_order_snapshots

Revision ID: 20261129_p0_lock_idx
Revises: 20261128_o2c_phase1
Create Date: 2026-11-29 14:55:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = "20261129_p0_lock_idx"
down_revision = "20261128_o2c_phase1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    if "accounting_periods" not in existing_tables:
        op.create_table(
            "accounting_periods",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("distributor_id", sa.Integer(), sa.ForeignKey("distributors.id", ondelete="CASCADE"), nullable=False),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=True),
            sa.Column("year", sa.Integer(), nullable=False),
            sa.Column("month", sa.Integer(), nullable=False),
            sa.Column("is_locked", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("locked_at", sa.DateTime(), nullable=True),
            sa.Column("locked_by", sa.String(120), nullable=True),
            sa.Column("unlocked_at", sa.DateTime(), nullable=True),
            sa.Column("unlocked_by", sa.String(120), nullable=True),
            sa.Column("unlock_reason", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_acc_periods_dist_ym", "accounting_periods", ["distributor_id", "year", "month"])
        op.create_index("ix_acc_periods_dist_comp_ym", "accounting_periods", ["distributor_id", "company_id", "year", "month"])

    if "vinamilk_order_snapshots" in existing_tables:
        cols = {c["name"] for c in insp.get_columns("vinamilk_order_snapshots")}
        if "distributor_code" not in cols:
            op.add_column("vinamilk_order_snapshots", sa.Column("distributor_code", sa.String(60), nullable=True))
        if "sync_source" not in cols:
            op.add_column("vinamilk_order_snapshots", sa.Column("sync_source", sa.String(60), nullable=True))

        existing_indexes = {idx["name"] for idx in insp.get_indexes("vinamilk_order_snapshots")}
        if "ix_vinamilk_snap_dist_code" not in existing_indexes:
            op.create_index("ix_vinamilk_snap_dist_code", "vinamilk_order_snapshots", ["distributor_code"])
        if "ix_vinamilk_snap_sync_source" not in existing_indexes:
            op.create_index("ix_vinamilk_snap_sync_source", "vinamilk_order_snapshots", ["sync_source"])
        if "ix_vinamilk_snap_date_dist_src" not in existing_indexes:
            op.create_index(
                "ix_vinamilk_snap_date_dist_src",
                "vinamilk_order_snapshots",
                ["order_created_date", "distributor_code", "sync_source"],
            )

        # Backfill dữ liệu cũ cho PostgreSQL từ raw_payload & processing_status
        if bind.dialect.name == "postgresql":
            op.execute(sa.text("""
                UPDATE vinamilk_order_snapshots
                SET distributor_code = UPPER(TRIM(COALESCE(
                    NULLIF(raw_payload->>'Mã NPP', ''),
                    NULLIF(raw_payload->>'_distributor_code', ''),
                    CASE WHEN LOWER(COALESCE(performed_by, '')) IN ('', 'hệ thống') THEN NULL ELSE performed_by END
                )))
                WHERE distributor_code IS NULL
            """))
            op.execute(sa.text("""
                UPDATE vinamilk_order_snapshots
                SET sync_source = UPPER(TRIM(COALESCE(
                    NULLIF(raw_payload->>'Nguồn đồng bộ', ''),
                    NULLIF(raw_payload->>'_sync_source', ''),
                    CASE WHEN UPPER(COALESCE(processing_status, '')) LIKE 'NCC:%'
                         THEN SUBSTRING(processing_status FROM 5)
                         ELSE NULL END
                )))
                WHERE sync_source IS NULL
            """))


def downgrade() -> None:
    op.drop_index("ix_vinamilk_snap_date_dist_src", table_name="vinamilk_order_snapshots")
    op.drop_index("ix_vinamilk_snap_sync_source", table_name="vinamilk_order_snapshots")
    op.drop_index("ix_vinamilk_snap_dist_code", table_name="vinamilk_order_snapshots")
    op.drop_column("vinamilk_order_snapshots", "sync_source")
    op.drop_column("vinamilk_order_snapshots", "distributor_code")
    op.drop_index("ix_acc_periods_dist_comp_ym", table_name="accounting_periods")
    op.drop_index("ix_acc_periods_dist_ym", table_name="accounting_periods")
    op.drop_table("accounting_periods")

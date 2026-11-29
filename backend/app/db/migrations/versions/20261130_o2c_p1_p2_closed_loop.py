"""O2C Phase 1 + Phase 2 closed loop: idempotency, document sequences, credit approval, POD & trip settlement

Revision ID: 20261130_o2c_p1_p2
Revises: 20261129_p0_lock_idx
Create Date: 2026-11-30 09:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = "20261130_o2c_p1_p2"
down_revision = "20261129_p0_lock_idx"
branch_labels = None
depends_on = None


def _add_column_if_missing(insp, table: str, column: sa.Column) -> None:
    cols = {c["name"] for c in insp.get_columns(table)}
    if column.name not in cols:
        op.add_column(table, column)


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing_tables = set(insp.get_table_names())

    if "idempotency_keys" not in existing_tables:
        op.create_table(
            "idempotency_keys",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("idempotency_key", sa.String(128), nullable=False),
            sa.Column("endpoint", sa.String(200), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("request_hash", sa.String(64), nullable=False),
            sa.Column("status_code", sa.Integer(), nullable=False, server_default="200"),
            sa.Column("response_body", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("idempotency_key", "endpoint", name="uq_idempotency_key_endpoint"),
        )
        op.create_index("ix_idempotency_keys_key", "idempotency_keys", ["idempotency_key"])
        op.create_index("ix_idempotency_expires_at", "idempotency_keys", ["expires_at"])

    if "document_sequences" not in existing_tables:
        op.create_table(
            "document_sequences",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("prefix", sa.String(30), nullable=False),
            sa.Column("date_key", sa.String(16), nullable=False),
            sa.Column("last_value", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("prefix", "date_key", name="uq_doc_seq_prefix_date"),
        )

    if "vinamilk_order_snapshots" in existing_tables:
        _add_column_if_missing(
            insp,
            "vinamilk_order_snapshots",
            sa.Column("credit_approval_status", sa.String(30), nullable=False, server_default="NONE"),
        )
        _add_column_if_missing(
            insp,
            "vinamilk_order_snapshots",
            sa.Column("credit_approval_note", sa.Text(), nullable=True),
        )
        _add_column_if_missing(
            insp,
            "vinamilk_order_snapshots",
            sa.Column("credit_approved_by", sa.String(120), nullable=True),
        )
        _add_column_if_missing(
            insp,
            "vinamilk_order_snapshots",
            sa.Column("credit_approved_at", sa.DateTime(), nullable=True),
        )
        _add_column_if_missing(
            insp,
            "vinamilk_order_snapshots",
            sa.Column("credit_excess_amount", sa.Float(), nullable=True),
        )

    if "delivery_requests" in existing_tables:
        _add_column_if_missing(
            insp,
            "delivery_requests",
            sa.Column("settled_by", sa.String(120), nullable=True),
        )
        _add_column_if_missing(
            insp,
            "delivery_requests",
            sa.Column("settlement_note", sa.Text(), nullable=True),
        )

    if "delivery_request_orders" in existing_tables:
        _add_column_if_missing(
            insp,
            "delivery_request_orders",
            sa.Column("pod_signature_url", sa.String(500), nullable=True),
        )
        _add_column_if_missing(
            insp,
            "delivery_request_orders",
            sa.Column("pod_gps_lat", sa.Float(), nullable=True),
        )
        _add_column_if_missing(
            insp,
            "delivery_request_orders",
            sa.Column("pod_gps_lng", sa.Float(), nullable=True),
        )
        _add_column_if_missing(
            insp,
            "delivery_request_orders",
            sa.Column("pod_captured_at", sa.DateTime(), nullable=True),
        )
        _add_column_if_missing(
            insp,
            "delivery_request_orders",
            sa.Column("issued_invoice_id", sa.Integer(), nullable=True),
        )

    if "distributor_invoice_configs" in existing_tables:
        _add_column_if_missing(
            insp,
            "distributor_invoice_configs",
            sa.Column("invoice_qty_source", sa.String(20), nullable=False, server_default="DELIVERED"),
        )

    if "bank_receipts" in existing_tables and bind.dialect.name == "postgresql":
        op.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_bank_receipts_acct_ref "
            "ON bank_receipts (account_number, ref_number) "
            "WHERE ref_number IS NOT NULL AND ref_number <> ''"
        )


def downgrade() -> None:
    pass

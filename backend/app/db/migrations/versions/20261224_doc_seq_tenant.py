"""Partition document_sequences by distributor_id for multi-tenant numbering.

Revision ID: 20261224_doc_seq_tenant
Revises: 20261224_tenant_core
Create Date: 2026-12-24
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261224_doc_seq_tenant"
down_revision = "20261224_tenant_core"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "document_sequences" not in inspector.get_table_names():
        return

    cols = {c["name"] for c in inspector.get_columns("document_sequences")}
    if "distributor_id" not in cols:
        op.add_column(
            "document_sequences",
            sa.Column("distributor_id", sa.Integer(), nullable=False, server_default="0"),
        )

    idxs = {i["name"] for i in inspector.get_indexes("document_sequences")}
    if "ix_document_sequences_distributor_id" not in idxs:
        op.create_index("ix_document_sequences_distributor_id", "document_sequences", ["distributor_id"])

    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE document_sequences DROP CONSTRAINT IF EXISTS uq_doc_seq_prefix_date")
        op.execute(
            "DO $$ BEGIN "
            "IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_doc_seq_dist_prefix_date') THEN "
            "ALTER TABLE document_sequences ADD CONSTRAINT uq_doc_seq_dist_prefix_date "
            "UNIQUE (distributor_id, prefix, date_key); "
            "END IF; END $$;"
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "document_sequences" not in inspector.get_table_names():
        return
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE document_sequences DROP CONSTRAINT IF EXISTS uq_doc_seq_dist_prefix_date")
        op.execute(
            "ALTER TABLE document_sequences ADD CONSTRAINT uq_doc_seq_prefix_date UNIQUE (prefix, date_key)"
        )
    idxs = {i["name"] for i in inspector.get_indexes("document_sequences")}
    if "ix_document_sequences_distributor_id" in idxs:
        op.drop_index("ix_document_sequences_distributor_id", table_name="document_sequences")
    cols = {c["name"] for c in inspector.get_columns("document_sequences")}
    if "distributor_id" in cols:
        op.drop_column("document_sequences", "distributor_id")

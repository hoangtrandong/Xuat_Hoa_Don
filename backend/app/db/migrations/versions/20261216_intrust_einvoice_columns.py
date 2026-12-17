"""Add IntrustDSS E-Invoice tracking columns to issued_invoices

Revision ID: 20261216_intrust_einvoice
Revises: 20261213_money_numeric
Create Date: 2026-12-16 23:38:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = "20261216_intrust_einvoice"
down_revision = "20261213_money_numeric"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_cols = {col["name"] for col in inspector.get_columns("issued_invoices")}

    new_cols = [
        ("other_id", sa.String(length=50)),
        ("external_invoice_id", sa.String(length=100)),
        ("verify_code", sa.String(length=100)),
        ("link_pdf_file", sa.Text()),
        ("provider_status", sa.String(length=40)),
        ("provider_error", sa.Text()),
    ]
    for col_name, col_type in new_cols:
        if col_name not in existing_cols:
            op.add_column("issued_invoices", sa.Column(col_name, col_type, nullable=True))

    existing_indexes = {idx["name"] for idx in inspector.get_indexes("issued_invoices")}
    for idx_name, col_name in [
        ("ix_issued_invoices_other_id", "other_id"),
        ("ix_issued_invoices_external_invoice_id", "external_invoice_id"),
        ("ix_issued_invoices_provider_status", "provider_status"),
    ]:
        if idx_name not in existing_indexes:
            op.create_index(idx_name, "issued_invoices", [col_name], unique=False)


def downgrade() -> None:
    for idx_name in [
        "ix_issued_invoices_provider_status",
        "ix_issued_invoices_external_invoice_id",
        "ix_issued_invoices_other_id",
    ]:
        op.drop_index(idx_name, table_name="issued_invoices")

    for col_name in [
        "provider_error",
        "provider_status",
        "link_pdf_file",
        "verify_code",
        "external_invoice_id",
        "other_id",
    ]:
        op.drop_column("issued_invoices", col_name)

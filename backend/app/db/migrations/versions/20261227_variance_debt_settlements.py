"""Add variance_debt_settlements table for ERP-standard On-Account variance-to-employee debt settlements.

Revision ID: 20261227_var_debt_settle
Revises: 20261226_manual_inv_req
Create Date: 2026-12-27
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261227_var_debt_settle"
down_revision = "20261226_manual_inv_req"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "variance_debt_settlements" not in set(inspector.get_table_names()):
        op.create_table(
            "variance_debt_settlements",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "distributor_id",
                sa.Integer(),
                sa.ForeignKey("distributors.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("settlement_code", sa.String(40), nullable=False, unique=True),
            sa.Column("document_date", sa.Date(), nullable=False),
            sa.Column("source_staff_label", sa.String(200), nullable=False),
            sa.Column(
                "target_employee_id",
                sa.Integer(),
                sa.ForeignKey("employees.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column("target_employee_code", sa.String(40), nullable=False),
            sa.Column("target_employee_name", sa.String(160), nullable=False),
            sa.Column("direction", sa.String(30), nullable=False, server_default="TO_EMPLOYEE_DEBT"),
            sa.Column("amount", sa.Numeric(14, 2), nullable=False),
            sa.Column("reason", sa.String(500), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="POSTED"),
            sa.Column(
                "debt_ledger_entry_id",
                sa.Integer(),
                sa.ForeignKey("debt_ledger_entries.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "reversal_ledger_entry_id",
                sa.Integer(),
                sa.ForeignKey("debt_ledger_entries.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_by", sa.String(120), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("reversed_by", sa.String(120), nullable=True),
            sa.Column("reversed_at", sa.DateTime(), nullable=True),
            sa.Column("reversal_reason", sa.String(300), nullable=True),
        )
        op.create_index("ix_var_debt_settle_dist", "variance_debt_settlements", ["distributor_id"])
        op.create_index("ix_var_debt_settle_staff", "variance_debt_settlements", ["source_staff_label"])
        op.create_index("ix_var_debt_settle_emp", "variance_debt_settlements", ["target_employee_id"])
        op.create_index("ix_var_debt_settle_status", "variance_debt_settlements", ["status"])


def downgrade() -> None:
    op.drop_table("variance_debt_settlements")

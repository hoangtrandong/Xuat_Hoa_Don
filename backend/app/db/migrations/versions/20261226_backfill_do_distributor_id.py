"""Backfill NULL distributor_id on delivery_orders, delivery_requests, and employees.

Revision ID: 20261226_do_dist_backfill
Revises: 20261224_wh_sup_tenant
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op

from app.db.tenant_backfill import backfill_do_and_employee_distributors


revision = "20261226_do_dist_backfill"
down_revision = "20261224_wh_sup_tenant"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    backfill_do_and_employee_distributors(bind)


def downgrade() -> None:
    pass

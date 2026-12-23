"""Ensure all 13 business product foreign keys point to `distributor_products.id`.

Idempotent repair migration in case `20261221_prod_fks_to_dp` was skipped (e.g. `products` table
dropped beforehand) or failed partially on production.

Revision ID: 20261223_ensure_dp_fks
Revises: 20261221_prod_fks_to_dp
Create Date: 2026-12-23
"""

from __future__ import annotations

import importlib.util
from pathlib import Path


revision = "20261223_ensure_dp_fks"
down_revision = "20261221_prod_fks_to_dp"
branch_labels = None
depends_on = None


def _load_prev_helper():
    prev_path = Path(__file__).with_name("20261221_migrate_product_fks_to_dp.py")
    spec = importlib.util.spec_from_file_location("_mig_20261221_prod_fks_to_dp", prev_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load helper migration: {prev_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.migrate_business_fks_to_dp


def upgrade() -> None:
    migrate_business_fks_to_dp = _load_prev_helper()
    migrate_business_fks_to_dp()


def downgrade() -> None:
    # No-op: repair migration only ensures schema matches `20261221_prod_fks_to_dp`.
    pass

"""Tests for Vietnamese ROUND_HALF_UP VAT math, multi-VAT breakdown, and duplicate-invoice DB guard."""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.core.money import calc_vat_vnd, round_vnd
from app.models.multi_tenant_invoice import Distributor, IssuedInvoice
from app.services.einvoice_gateway import (
    DuplicateInvoiceOrderError,
    PreviewInvoiceLine,
    build_vat_breakdown,
    ensure_orders_not_already_invoiced,
    register_invoice_order_links,
    release_invoice_order_links,
)


@pytest.fixture
def einvoice_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)
    dist_a = Distributor(code="NPP-A", name="NPP Alpha", tax_code="0101111111")
    dist_b = Distributor(code="NPP-B", name="NPP Beta", tax_code="0102222222")
    db.add_all([dist_a, dist_b])
    db.commit()
    yield db, dist_a, dist_b
    db.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_round_vnd_uses_vietnamese_round_half_up_not_bankers_rounding():
    # Python built-in round(2.5) == 2 (Banker's rounding); Vietnamese accounting requires 3
    assert round_vnd(2.5) == 3
    assert round_vnd(0.5) == 1
    assert round_vnd(12.5) == 13
    assert round_vnd(-2.5) == -3
    assert round_vnd(100.49) == 100
    assert round_vnd(100.50) == 101


def test_calc_vat_vnd_handles_standard_rates_and_kct():
    assert calc_vat_vnd(125, 10) == 13  # 12.5 -> 13 (ROUND_HALF_UP)
    assert calc_vat_vnd(100000, 8) == 8000
    assert calc_vat_vnd(100000, 0) == 0
    assert calc_vat_vnd(100000, -1) == 0  # KCT (Không chịu thuế)
    assert calc_vat_vnd(100000, None) == 0


def test_build_vat_breakdown_aggregates_multi_rate_lines():
    lines = [
        PreviewInvoiceLine(
            line_number=1,
            product_code="SP8",
            product_name="Sua 8%",
            amount_before_tax=100000,
            vat_rate=8.0,
            vat_amount=8000,
            total_amount=108000,
        ),
        PreviewInvoiceLine(
            line_number=2,
            product_code="SP10",
            product_name="Nuoc 10%",
            amount_before_tax=200000,
            vat_rate=10.0,
            vat_amount=20000,
            total_amount=220000,
        ),
        PreviewInvoiceLine(
            line_number=3,
            item_type="PROMOTION",
            product_code="SP8-KM",
            product_name="Qua tang",
            amount_before_tax=0,
            vat_rate=8.0,
            vat_amount=0,
            total_amount=0,
        ),
    ]
    breakdown = build_vat_breakdown(lines)
    assert breakdown == [
        {"vat_rate": 8.0, "amount_before_tax": 100000, "vat_amount": 8000, "total_amount": 108000},
        {"vat_rate": 10.0, "amount_before_tax": 200000, "vat_amount": 20000, "total_amount": 220000},
    ]


def test_duplicate_invoice_order_guard_and_cancel_release(einvoice_db):
    db, dist_a, dist_b = einvoice_db

    inv_a1 = IssuedInvoice(
        distributor_id=dist_a.id,
        provider="INTRUST",
        invoice_template_code="1/001",
        invoice_series="1C26TDD",
        invoice_number="0000001",
        status="ISSUED",
        buyer_name="Khach A",
        source_order_numbers=["ORD-001", "ORD-002"],
    )
    db.add(inv_a1)
    db.flush()
    register_invoice_order_links(db, dist_a.id, inv_a1.id, ["ORD-001", "ORD-002"])
    db.commit()

    # Duplicate order (case-insensitive) for same distributor MUST be rejected
    with pytest.raises(DuplicateInvoiceOrderError) as exc:
        ensure_orders_not_already_invoiced(db, dist_a.id, ["ord-002", "ORD-003"])
    assert "ORD-002" in str(exc.value)
    assert "0000001" in str(exc.value)

    # Same order number in another distributor MUST be allowed
    ensure_orders_not_already_invoiced(db, dist_b.id, ["ORD-002"])

    # After cancelling inv_a1 and releasing links, ORD-002 can be re-invoiced
    inv_a1.status = "CANCELLED"
    release_invoice_order_links(db, inv_a1.id)
    db.commit()

    ensure_orders_not_already_invoiced(db, dist_a.id, ["ORD-002"])

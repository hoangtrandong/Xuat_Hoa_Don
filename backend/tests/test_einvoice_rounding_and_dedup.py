"""Tests for Vietnamese ROUND_HALF_UP VAT math, multi-VAT breakdown, and duplicate-invoice DB guard."""
from __future__ import annotations

from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.core.money import calc_vat_vnd, round_vnd
from app.models.multi_tenant_invoice import (
    Distributor,
    DistributorInvoiceConfig,
    IssuedInvoice,
)
from app.services.einvoice_gateway import (
    DuplicateInvoiceOrderError,
    IntrustEInvoiceProvider,
    PreviewInvoiceDocument,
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


def test_intrust_vnd_payload_uses_integer_money_fields():
    config = DistributorInvoiceConfig(
        id=1,
        distributor_id=1,
        provider="INTRUST",
        invoice_template_code="1/001",
        invoice_series="1C26TDD",
        default_vat_rate=8,
        discount_display="BY_LINE",
        promo_handling="ZERO_PRICE",
        seller_bank_account="",
        seller_bank_name="",
    )
    doc = PreviewInvoiceDocument(
        distributor_id=1,
        distributor_code="NPP-A",
        distributor_name="NPP Alpha",
        seller_tax_code="0101111111",
        seller_address="Ha Noi",
        seller_phone="",
        seller_bank_account="",
        seller_bank_name="",
        invoice_config_id=1,
        provider="INTRUST",
        invoice_template_code="1/001",
        invoice_series="1C26TDD",
        supplier_code="VINAMILK",
        source_order_numbers=["ORD-001"],
        buyer_code="KH-001",
        buyer_name="Nguyen Thi Ha",
        buyer_legal_name="Nguyen Thi Ha",
        buyer_tax_code="",
        buyer_address="Ha Noi",
        payment_method="TM/CK",
        subtotal_before_tax=462962.97,
        discount_amount=0,
        vat_amount=37037.04,
        total_payment=500000.01,
        items=[
            PreviewInvoiceLine(
                line_number=1,
                product_code="SKU-001",
                product_name="Sua",
                unit_name="Thùng",
                quantity=1,
                unit_price=462962.97,
                amount_before_tax=462962.97,
                vat_rate=8,
                vat_amount=37037.04,
                total_amount=500000.01,
            )
        ],
    )

    provider = IntrustEInvoiceProvider()
    payload = provider.build_provider_payload(doc, config)
    invoice = payload["invoice"]
    money_fields = (
        "amount",
        "amount_discount",
        "amount_vat8",
        "total_amount_product_vat8",
        "total_amount_vat",
        "amount_after_vat",
        "total_payment",
    )
    for field in money_fields:
        if invoice.get(field) is not None:
            assert isinstance(invoice[field], int), f"{field} must be integer VND"

    line = invoice["invoice_products"][0]
    for field in ("amount", "amount_vat", "amount_after_vat", "price", "amount_discount"):
        if line.get(field) is not None:
            assert isinstance(line[field], int), f"line.{field} must be integer VND"

    with patch("app.services.einvoice_gateway.IntrustEInvoiceClient") as client_class:
        review_draft = provider.create_internal_review_draft(doc, config)
        client_class.assert_not_called()

    assert review_draft["status"] == "DRAFT"
    assert review_draft["provider_status"] == "DMS_REVIEW_PENDING"
    assert review_draft["external_invoice_id"] is None
    assert review_draft["provider_payload"]["invoice"]["other_id"] == review_draft["other_id"]

    with patch("app.services.einvoice_gateway.IntrustEInvoiceClient") as client_class:
        client = client_class.return_value
        client.export_invoice.return_value = {
            "data": {
                "status": "DA_GUI_CQT",
                "id": "INTRUST-123",
                "invoice_number": "0000123",
            }
        }
        issued = provider.publish_saved_payload(
            review_draft["provider_payload"],
            config,
            "0101111111",
        )

    client.export_invoice.assert_called_once_with(review_draft["provider_payload"])
    assert issued["status"] == "ISSUED"
    assert issued["other_id"] == review_draft["other_id"]
    assert issued["external_invoice_id"] == "INTRUST-123"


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

    # Publishing the same local draft must ignore its own active order links.
    ensure_orders_not_already_invoiced(
        db,
        dist_a.id,
        ["ORD-001"],
        exclude_invoice_id=inv_a1.id,
    )

    # Same order number in another distributor MUST be allowed
    ensure_orders_not_already_invoiced(db, dist_b.id, ["ORD-002"])

    # After cancelling inv_a1 and releasing links, ORD-002 can be re-invoiced
    inv_a1.status = "CANCELLED"
    release_invoice_order_links(db, inv_a1.id)
    db.commit()

    ensure_orders_not_already_invoiced(db, dist_a.id, ["ORD-002"])


def test_auto_release_order_links_on_status_cancel_delete_and_replacement(einvoice_db):
    from app.models.multi_tenant_invoice import IssuedInvoiceItem
    from app.services.tax_inventory_service import create_adjustment_or_replacement_invoice

    db, dist_a, _ = einvoice_db

    # 1. Updating status to CANCELLED automatically releases links via ORM event listener
    inv1 = IssuedInvoice(
        distributor_id=dist_a.id,
        provider="INTRUST",
        invoice_template_code="1/001",
        invoice_series="1C26TDD",
        invoice_number="0000010",
        status="ISSUED",
        buyer_name="Khach Auto Cancel",
        source_order_numbers=["ORD-AUTO-1"],
    )
    db.add(inv1)
    db.flush()
    register_invoice_order_links(db, dist_a.id, inv1.id, ["ORD-AUTO-1"])
    db.commit()

    with pytest.raises(DuplicateInvoiceOrderError):
        ensure_orders_not_already_invoiced(db, dist_a.id, ["ORD-AUTO-1"])

    inv1.status = "CANCELLED"
    db.commit()  # No manual release_invoice_order_links() call!
    ensure_orders_not_already_invoiced(db, dist_a.id, ["ORD-AUTO-1"])

    # 2. Deleting an invoice automatically removes its links
    inv2 = IssuedInvoice(
        distributor_id=dist_a.id,
        provider="INTRUST",
        invoice_template_code="1/001",
        invoice_series="1C26TDD",
        invoice_number="0000011",
        status="DRAFT",
        buyer_name="Khach Auto Delete",
        source_order_numbers=["ORD-AUTO-2"],
        items=[
            IssuedInvoiceItem(
                line_number=1,
                product_code="SKU1",
                product_name="Sua 1",
                unit_name="Hop",
                quantity=2,
                unit_price=10000,
                amount_before_tax=20000,
                vat_rate=8.0,
                vat_amount=1600,
                total_amount=21600,
            )
        ],
    )
    db.add(inv2)
    db.flush()
    register_invoice_order_links(db, dist_a.id, inv2.id, ["ORD-AUTO-2"])
    db.commit()

    # 3. Replacement invoice releases parent's link and binds ORD-AUTO-2 to the new invoice
    rep_inv = create_adjustment_or_replacement_invoice(
        db,
        parent_invoice=inv2,
        mode="REPLACEMENT",
        reason="Sai so luong giao thuc te",
        items_payload=[
            {
                "product_code": "SKU1",
                "product_name": "Sua 1",
                "unit_name": "Hop",
                "quantity": 1,
                "unit_price": 10000,
                "vat_rate": 8.0,
            }
        ],
        issued_by="admin",
    )
    assert inv2.status == "REPLACED"
    # ORD-AUTO-2 is now locked by rep_inv
    with pytest.raises(DuplicateInvoiceOrderError):
        ensure_orders_not_already_invoiced(db, dist_a.id, ["ORD-AUTO-2"])

    # Deleting rep_inv frees ORD-AUTO-2 again
    db.delete(rep_inv)
    db.commit()
    ensure_orders_not_already_invoiced(db, dist_a.id, ["ORD-AUTO-2"])

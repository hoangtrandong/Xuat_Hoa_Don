"""Unit tests for Part 2 (per-item shortage & missing-info exclusion) and Part 3 (Retail Template M auto-routing)."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.multi_tenant_invoice import Distributor, DistributorInvoiceConfig
from app.services.invoice_consolidation import (
    allocate_groups_by_tax_stock,
    resolve_retail_m_invoice_config,
)


def _make_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def _sample_group() -> dict[str, Any]:
    return {
        "group_key": "G-01",
        "company_code": "CTY1",
        "company_tax_code": "0101234567",
        "buyer_name": "Cửa hàng A",
        "order_dates": ["2026-12-24"],
        "order_numbers": ["ORD-001"],
        "item_count": 3,
        "subtotal_before_tax": 300_000.0,
        "vat_amount": 24_000.0,
        "total_payment": 324_000.0,
        "items": [
            {
                "line_number": 1,
                "product_code": "SKU_OK",
                "source_product_code": "SKU_OK",
                "product_name": "Sữa tươi đủ tồn",
                "unit_name": "Thùng",
                "quantity": 5.0,
                "unit_price": 20_000.0,
                "amount_before_tax": 100_000.0,
                "vat_rate": 8.0,
                "vat_amount": 8_000.0,
                "total_amount": 108_000.0,
                "is_registered": True,
                "is_missing_info": False,
            },
            {
                "line_number": 2,
                "product_code": "SKU_SHORT",
                "source_product_code": "SKU_SHORT",
                "product_name": "Sữa chua thiếu tồn",
                "unit_name": "Thùng",
                "quantity": 10.0,
                "unit_price": 10_000.0,
                "amount_before_tax": 100_000.0,
                "vat_rate": 8.0,
                "vat_amount": 8_000.0,
                "total_amount": 108_000.0,
                "is_registered": True,
                "is_missing_info": False,
            },
            {
                "line_number": 3,
                "product_code": "SKU_UNREG",
                "source_product_code": "SKU_UNREG",
                "product_name": "SP chưa đăng ký",
                "unit_name": "Hộp",
                "quantity": 2.0,
                "unit_price": 50_000.0,
                "amount_before_tax": 100_000.0,
                "vat_rate": 8.0,
                "vat_amount": 8_000.0,
                "total_amount": 108_000.0,
                "is_registered": False,
                "is_missing_info": True,
            },
        ],
    }


def test_part2_all_or_nothing_vs_per_item_exclusion():
    db = _make_session()
    fake_tax_snapshot = {
        "balance_lookup": {
            ("0101234567", "SKU_OK"): 10.0,
            ("0101234567", "SKU_SHORT"): 3.0,
        },
        "sku_positive_by_mst": {},
    }

    with patch(
        "app.services.tax_inventory_service.compute_tax_inventory_by_mst",
        return_value=fake_tax_snapshot,
    ):
        # 1. Default (All-or-Nothing): whole group moves to shortage
        eligible_aon, shortage_aon = allocate_groups_by_tax_stock(
            db, [_sample_group()], distributor_id=1, exclude_shortage_items=False
        )
        assert len(eligible_aon) == 0
        assert len(shortage_aon) == 1

        # 2. Per-item exclusion: drops SKU_SHORT and SKU_UNREG, keeps SKU_OK and recalculates totals
        eligible_ex, shortage_ex = allocate_groups_by_tax_stock(
            db, [_sample_group()], distributor_id=1, exclude_shortage_items=True
        )
        assert len(shortage_ex) == 0
        assert len(eligible_ex) == 1
        grp = eligible_ex[0]
        assert grp["item_count"] == 1
        assert len(grp["items"]) == 1
        assert grp["items"][0]["product_code"] == "SKU_OK"
        assert grp["items"][0]["line_number"] == 1
        assert grp["subtotal_before_tax"] == 100_000.0
        assert grp["vat_amount"] == 8_000.0
        assert grp["total_payment"] == 108_000.0
        assert grp["excluded_item_count"] == 2
        excluded_codes = {x["product_code"] for x in grp["excluded_items"]}
        assert excluded_codes == {"SKU_SHORT", "SKU_UNREG"}


def test_part2_per_item_exclusion_all_items_short_goes_to_shortage():
    db = _make_session()
    fake_tax_snapshot = {
        "balance_lookup": {
            ("0101234567", "SKU_OK"): 0.0,
            ("0101234567", "SKU_SHORT"): 0.0,
        },
        "sku_positive_by_mst": {},
    }

    with patch(
        "app.services.tax_inventory_service.compute_tax_inventory_by_mst",
        return_value=fake_tax_snapshot,
    ):
        eligible, shortage = allocate_groups_by_tax_stock(
            db, [_sample_group()], distributor_id=1, exclude_shortage_items=True
        )
        assert len(eligible) == 0
        assert len(shortage) == 1


def test_part3_resolve_retail_m_invoice_config_by_flag_and_series():
    db = _make_session()
    dist = Distributor(code="NPP1", name="NPP Test")
    db.add(dist)
    db.flush()

    std_cfg = DistributorInvoiceConfig(
        distributor_id=dist.id,
        config_name="HĐĐT chuẩn",
        provider="INTRUST",
        invoice_template_code="1/001",
        invoice_series="1C26TDD",
        is_default=True,
        status="active",
    )
    series_m_cfg = DistributorInvoiceConfig(
        distributor_id=dist.id,
        config_name="HĐ bán lẻ",
        provider="INTRUST",
        invoice_template_code="1/002",
        invoice_series="1C26MAA",
        is_default=False,
        status="active",
    )
    db.add_all([std_cfg, series_m_cfg])
    db.commit()

    # Matches by TT78 Retail Template M series (1C26MAA)
    resolved = resolve_retail_m_invoice_config(db, dist.id, provider="INTRUST")
    assert resolved is not None
    assert resolved.id == series_m_cfg.id
    assert resolved.invoice_series == "1C26MAA"

    # Explicit form_layout_config.is_retail_m_template=True takes highest priority
    flag_m_cfg = DistributorInvoiceConfig(
        distributor_id=dist.id,
        config_name="Mẫu bán lẻ ưu tiên",
        provider="INTRUST",
        invoice_template_code="1/003",
        invoice_series="1C26TBB",
        form_layout_config={"is_retail_m_template": True},
        is_default=False,
        status="active",
    )
    db.add(flag_m_cfg)
    db.commit()

    resolved_prio = resolve_retail_m_invoice_config(db, dist.id, provider="INTRUST")
    assert resolved_prio is not None
    assert resolved_prio.id == flag_m_cfg.id

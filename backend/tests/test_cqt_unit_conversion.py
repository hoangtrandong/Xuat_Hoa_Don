from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models.customer import Company
from app.models.multi_tenant_invoice import (
    Distributor,
    PurchaseInvoice,
    PurchaseInvoiceItem,
)
from app.models.product import CqtProductMapping, DistributorProduct, InvoiceProduct
from app.services.tax_inventory_service import (
    compute_tax_inventory_by_mst,
    list_cqt_unit_mismatches,
    upsert_cqt_unit_conversion,
)


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = SessionLocal()
    try:
        dist = Distributor(code="NPP-TD", name="NPP Trung Dong", tax_code="2901234567")
        session.add(dist)
        session.flush()

        comp = Company(
            distributor_id=dist.id,
            code="CTY1",
            name="Cong Ty TNHH Trung Dong",
            tax_code="2901234567",
        )
        session.add(comp)
        session.flush()

        ip = InvoiceProduct(
            distributor_id=dist.id,
            code="IP-001",
            name="Nuoc Ngot 330ml",
            unit_name="Chai",
            vat_rate=8.0,
        )
        session.add(ip)
        session.flush()

        dp = DistributorProduct(
            distributor_id=dist.id,
            distributor_sku="DMS-001",
            distributor_product_name="Nuoc Ngot 330ml",
            invoice_product_id=ip.id,
            boxes_per_carton=24,
        )
        mapping = CqtProductMapping(
            distributor_id=dist.id,
            company_id=comp.id,
            cqt_sku="CQT-001",
            cqt_name="Nuoc Ngot 330ml Thung 24",
            cqt_unit="Thùng",
            invoice_product_id=ip.id,
            conversion_num=1,
            conversion_den=1,
        )
        session.add_all([dp, mapping])
        session.flush()

        inv = PurchaseInvoice(
            distributor_id=dist.id,
            invoice_template="1",
            invoice_symbol="1C26TAA",
            seller_tax_code="0300112233",
            seller_name="NCC Nuoc Ngot",
            buyer_tax_code="2901234567",
            buyer_name="Cong Ty TNHH Trung Dong",
            invoice_number="0000123",
            invoice_date=datetime(2026, 12, 20, 10, 0, 0),
            amount_before_tax=2450000,
            total_amount=2646000,
            xml_downloaded=True,
        )
        session.add(inv)
        session.flush()

        session.add_all([
            PurchaseInvoiceItem(
                purchase_invoice_id=inv.id,
                line_number=1,
                item_nature=1,
                product_code="CQT-001",
                product_name="Nuoc Ngot 330ml Thung 24",
                unit_name="Thùng",
                quantity=10,
                unit_price=240000,
                amount_before_tax=2400000,
            ),
            PurchaseInvoiceItem(
                purchase_invoice_id=inv.id,
                line_number=2,
                item_nature=1,
                product_code="CQT-001",
                product_name="Nuoc Ngot 330ml Le",
                unit_name="Chai",
                quantity=5,
                unit_price=10000,
                amount_before_tax=50000,
            ),
        ])
        session.commit()
        yield session, dist, comp, ip
    finally:
        session.close()


def test_cqt_unit_conversion_per_unit_sap_style(db_session):
    session, dist, comp, ip = db_session

    # 1. Trước khi khai báo quy đổi: phát hiện lệch ĐVT cho cặp (CQT-001, Thùng) và gợi ý 24 từ DMS
    mismatches = list_cqt_unit_mismatches(session, distributor_id=dist.id)
    assert len(mismatches) == 1
    assert mismatches[0]["cqt_sku"] == "CQT-001"
    assert mismatches[0]["cqt_unit"] == "Thùng"
    assert mismatches[0]["invoice_product_unit"] == "Chai"
    assert mismatches[0]["suggested_num"] == 24
    assert mismatches[0]["total_raw_qty"] == 10.0

    before = compute_tax_inventory_by_mst(
        session, distributor_id=dist.id, group_by="NPP_SKU"
    )
    assert len(before["items"]) == 1
    assert before["items"][0]["input_qty"] == 15.0
    assert before["items"][0]["input_amount"] == 2450000.0
    assert before["items"][0]["has_unit_mismatch"] is True

    # 2. Khai báo quy đổi 1 Thùng = 24 Chai
    saved = upsert_cqt_unit_conversion(
        session,
        cqt_sku="CQT-001",
        cqt_unit="Thùng",
        conversion_num=24,
        conversion_den=1,
        company_id=comp.id,
        distributor_id=dist.id,
        invoice_product_id=ip.id,
    )
    assert saved["conversion_num"] == 24
    assert saved["conversion_den"] == 1

    # 3. Không còn cảnh báo lệch ĐVT
    assert list_cqt_unit_mismatches(session, distributor_id=dist.id) == []

    # 4. Tồn kho Thuế: 10 Thùng * 24 + 5 Chai (không nhân nhầm!) = 245 Chai, thành tiền giữ nguyên 2.450.000đ
    after = compute_tax_inventory_by_mst(
        session, distributor_id=dist.id, group_by="NPP_SKU"
    )
    assert len(after["items"]) == 1
    assert after["items"][0]["input_qty"] == 245.0
    assert after["items"][0]["input_amount"] == 2450000.0
    assert after["items"][0]["has_unit_mismatch"] is False


def test_cqt_unit_conversion_allows_confirmed_1_to_1_equivalent_units(db_session):
    """Kiểm chứng trường hợp 2 ĐVT khác tên nhưng tương đương 1:1 (VD: 1 Gói = 1 Ly)."""
    session, dist, comp, _ = db_session
    ip_ly = InvoiceProduct(
        distributor_id=dist.id,
        code="900000897",
        name="Mi Gau Do 24 ly Lau Thai Tom",
        unit_name="Ly",
        vat_rate=8.0,
    )
    session.add(ip_ly)
    session.flush()

    inv = PurchaseInvoice(
        distributor_id=dist.id,
        invoice_template="1",
        invoice_symbol="1C26TBB",
        seller_tax_code="0300112233",
        seller_name="NCC Mi",
        buyer_tax_code="2901234567",
        buyer_name="Cong Ty TNHH Trung Dong",
        invoice_number="0000124",
        invoice_date=datetime(2026, 12, 21, 10, 0, 0),
        amount_before_tax=1590000,
        total_amount=1717200,
        xml_downloaded=True,
    )
    session.add(inv)
    session.flush()
    session.add(
        PurchaseInvoiceItem(
            purchase_invoice_id=inv.id,
            line_number=1,
            item_nature=1,
            product_code="900000897",
            product_name="Mi Gau Do 24 ly Lau Thai Tom",
            unit_name="Gói",
            quantity=318,
            unit_price=5000,
            amount_before_tax=1590000,
        )
    )
    session.commit()

    # Trước khi xác nhận 1 Gói = 1 Ly -> xuất hiện trong danh sách lệch ĐVT
    mismatches = list_cqt_unit_mismatches(session, distributor_id=dist.id)
    assert any(m["cqt_sku"] == "900000897" and m["cqt_unit"] == "Gói" for m in mismatches)

    # Xác nhận lưu tỷ lệ 1/1 (1 Gói = 1 Ly)
    saved = upsert_cqt_unit_conversion(
        session,
        cqt_sku="900000897",
        cqt_unit="Gói",
        conversion_num=1,
        conversion_den=1,
        company_id=comp.id,
        distributor_id=dist.id,
        invoice_product_id=ip_ly.id,
    )
    assert saved["conversion_num"] == 1
    assert saved["conversion_den"] == 1

    # Không còn cảnh báo lệch ĐVT cho 900000897 và tồn kho thuế giữ nguyên 318 Ly, has_unit_mismatch=False
    mismatches_after = list_cqt_unit_mismatches(session, distributor_id=dist.id)
    assert not any(m["cqt_sku"] == "900000897" for m in mismatches_after)

    inv_res = compute_tax_inventory_by_mst(
        session, distributor_id=dist.id, search="900000897", group_by="NPP_SKU"
    )
    assert len(inv_res["items"]) == 1
    assert inv_res["items"][0]["input_qty"] == 318.0
    assert inv_res["items"][0]["has_unit_mismatch"] is False

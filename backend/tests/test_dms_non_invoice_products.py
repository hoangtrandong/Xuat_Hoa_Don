from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.customer import Company, Customer
from app.models.multi_tenant_invoice import Distributor
from app.models.product import DmsNonInvoiceProduct, Product, ProductCategory, ProductUnit
from app.models.vinamilk import VinamilkOrderSnapshot
from app.services.invoice_consolidation import consolidate_dms_orders_for_invoicing


def test_consolidate_skips_active_dms_non_invoice_products():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        dist = Distributor(code="NPP-TEST", name="NPP Test", tax_code="2902292227")
        db.add(dist)
        db.flush()

        comp = Company(distributor_id=dist.id, code="CT01", name="Công ty A", tax_code="2902292227")
        db.add(comp)
        db.flush()

        cat = ProductCategory(code="CAT1", name="Sữa")
        unit = ProductUnit(code="THUNG", name="Thùng")
        db.add_all([cat, unit])
        db.flush()

        p_normal = Product(sku="SKU001", name="Sữa tươi", category_id=cat.id, unit_id=unit.id)
        p_inactive = Product(sku="KM_OFF", name="Hàng KM tạm tắt", category_id=cat.id, unit_id=unit.id)
        db.add_all([p_normal, p_inactive])
        db.flush()

        cust = Customer(
            distributor_id=dist.id,
            code="KH01",
            name="Cửa hàng A",
            type="RETAIL",
            tax_code="0101234567",
            company_id=comp.id,
        )
        db.add(cust)

        # Thêm 1 mã active (phải bị bỏ qua) và 1 mã inactive (vẫn phải được tính XHĐ)
        db.add_all(
            [
                DmsNonInvoiceProduct(
                    distributor_id=dist.id,
                    product_code="POSM01",
                    product_name="Ly thủy tinh tặng kèm",
                    supplier="VINAMILK",
                    reason="Hàng khuyến mãi không XHĐ",
                    status="active",
                ),
                DmsNonInvoiceProduct(
                    distributor_id=dist.id,
                    product_code="KM_OFF",
                    product_name="Hàng KM tạm tắt",
                    supplier="VINAMILK",
                    reason="Tạm tắt loại trừ",
                    status="inactive",
                ),
            ]
        )

        # Đơn hàng DMS có 3 dòng: SKU001 (bình thường), POSM01 (bị loại trừ), KM_OFF (tạm tắt -> vẫn tính)
        d = date(2026, 12, 1)
        db.add_all(
            [
                VinamilkOrderSnapshot(
                    remote_key="rk_1",
                    order_number="ORD-001",
                    customer_code="KH01",
                    product_code="SKU001",
                    product_name="Sữa tươi",
                    order_created_date=d,
                    delivery_date=d,
                    synced_from=d,
                    synced_to=d,
                    raw_payload={"Số lượng": 2, "Giá bán": 100000, "Thành tiền": 200000, "Mã NPP": "NPP-TEST"},
                ),
                VinamilkOrderSnapshot(
                    remote_key="rk_2",
                    order_number="ORD-001",
                    customer_code="KH01",
                    product_code="POSM01",
                    product_name="Ly thủy tinh tặng kèm",
                    order_created_date=d,
                    delivery_date=d,
                    synced_from=d,
                    synced_to=d,
                    raw_payload={"Số lượng": 5, "Giá bán": 10000, "Thành tiền": 50000, "Mã NPP": "NPP-TEST"},
                ),
                VinamilkOrderSnapshot(
                    remote_key="rk_3",
                    order_number="ORD-001",
                    customer_code="KH01",
                    product_code="KM_OFF",
                    product_name="Hàng KM tạm tắt",
                    order_created_date=d,
                    delivery_date=d,
                    synced_from=d,
                    synced_to=d,
                    raw_payload={"Số lượng": 1, "Giá bán": 10000, "Thành tiền": 10000, "Mã NPP": "NPP-TEST"},
                ),
            ]
        )
        db.commit()

        result = consolidate_dms_orders_for_invoicing(
            db,
            from_date=date(2026, 12, 1),
            to_date=date(2026, 12, 1),
            distributor_id=dist.id,
        )

        assert result["summary"]["excluded_non_invoice_lines"] == 1
        assert len(result["groups"]) == 1
        items = result["groups"][0]["items"]
        item_codes = {it["product_code"] for it in items}
        assert "SKU001" in item_codes
        assert "KM_OFF" in item_codes
        assert "POSM01" not in item_codes
    finally:
        db.close()


def test_consolidate_warns_when_missing_both_or_having_both_tax_and_cccd():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        dist = Distributor(code="NPP-ID", name="NPP ID", tax_code="2902292227")
        db.add(dist)
        db.flush()

        comp = Company(distributor_id=dist.id, code="CT01", name="Công ty A", tax_code="2902292227")
        db.add(comp)
        db.flush()

        cat = ProductCategory(code="CAT1", name="Sữa")
        unit = ProductUnit(code="THUNG", name="Thùng")
        db.add_all([cat, unit])
        db.flush()

        p = Product(sku="SKU001", name="Sữa tươi", category_id=cat.id, unit_id=unit.id)
        db.add(p)
        db.flush()

        # 4 khách hàng: chỉ MST (OK), chỉ CCCD (OK), thiếu cả 2 (lỗi), có cả 2 (lỗi)
        db.add_all(
            [
                Customer(distributor_id=dist.id, code="KH_MST", name="KH Chỉ MST", type="RETAIL", tax_code="0101234567", citizen_id=None, company_id=comp.id),
                Customer(distributor_id=dist.id, code="KH_CCCD", name="KH Chỉ CCCD", type="RETAIL", tax_code=None, citizen_id="040194010250", company_id=comp.id),
                Customer(distributor_id=dist.id, code="KH_NONE", name="KH Thiếu cả 2", type="RETAIL", tax_code=None, citizen_id=None, company_id=comp.id),
                Customer(distributor_id=dist.id, code="KH_BOTH", name="KH Có cả 2", type="RETAIL", tax_code="0109999999", citizen_id="040199999999", company_id=comp.id),
            ]
        )

        d = date(2026, 12, 2)
        for idx, code in enumerate(["KH_MST", "KH_CCCD", "KH_NONE", "KH_BOTH"], start=1):
            db.add(
                VinamilkOrderSnapshot(
                    remote_key=f"rk_id_{idx}",
                    order_number=f"ORD-{idx}",
                    customer_code=code,
                    product_code="SKU001",
                    product_name="Sữa tươi",
                    order_created_date=d,
                    delivery_date=d,
                    synced_from=d,
                    synced_to=d,
                    raw_payload={"Số lượng": 1, "Giá bán": 100000, "Thành tiền": 100000, "Mã NPP": "NPP-ID"},
                )
            )
        db.commit()

        result = consolidate_dms_orders_for_invoicing(
            db,
            from_date=d,
            to_date=d,
            distributor_id=dist.id,
        )
        by_code = {g["customer_codes"][0]: g for g in result["groups"]}

        assert "TAX_OR_CCCD" not in by_code["KH_MST"]["missing_flags"]
        assert "BOTH_TAX_AND_CCCD" not in by_code["KH_MST"]["missing_flags"]

        assert "TAX_OR_CCCD" not in by_code["KH_CCCD"]["missing_flags"]
        assert "BOTH_TAX_AND_CCCD" not in by_code["KH_CCCD"]["missing_flags"]

        assert "TAX_OR_CCCD" in by_code["KH_NONE"]["missing_flags"]
        assert by_code["KH_NONE"]["is_valid"] is False

        assert "BOTH_TAX_AND_CCCD" in by_code["KH_BOTH"]["missing_flags"]
        assert by_code["KH_BOTH"]["is_valid"] is False
    finally:
        db.close()

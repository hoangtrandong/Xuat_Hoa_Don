from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.v1.endpoints.product_groups import _sync_dms_spec_to_products
from app.core.database import Base
from app.models.inventory import DeliveryOrder, DeliveryOrderItem, DeliveryRequest, Warehouse
from app.models.product import DistributorProduct, InvoiceProduct, Product, ProductCategory, ProductUnit
from app.services.delivery_order_service import list_delivery_orders, update_delivery_order_status
import pytest


def _make_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False)()


def test_dms_spec_sync_and_do_enrichment_without_name_guessing():
    db = _make_session()
    try:
        cat = ProductCategory(code="MI", name="Mì ăn liền")
        unit = ProductUnit(code="GOI", name="Gói")
        db.add_all([cat, unit])
        db.flush()

        inv_prod = InvoiceProduct(
            code="900000173",
            name="Mì Gấu Đỏ 30 gói Gà SP",
            unit_name="Gói",
            supplier="Gấu Đỏ",
        )
        db.add(inv_prod)
        db.flush()

        prod = Product(
            sku="900000173",
            name="Mì Gấu Đỏ 30 gói Gà SP",
            category_id=cat.id,
            unit_id=unit.id,
            invoice_product_id=inv_prod.id,
            boxes_per_carton=1,
            base_price=2633,
        )
        db.add(prod)
        db.flush()

        dp = DistributorProduct(
            distributor_sku="900000173",
            distributor_product_name="Mì GĐ_Gà SP 30gói",
            invoice_product_id=inv_prod.id,
            invoice_product_code=inv_prod.code,
            invoice_product_name=inv_prod.name,
            boxes_per_carton=1,
            supplier="Gấu Đỏ",
        )
        db.add(dp)
        db.flush()

        do = DeliveryOrder(
            code="DO-TEST-001",
            customer_code="1301717",
            customer_name="Liệu Hoàn",
            status="DRAFT",
            total_qty=60,
            total_amount=152980,
            order_count=1,
        )
        db.add(do)
        db.flush()

        db.add(
            DeliveryOrderItem(
                delivery_order_id=do.id,
                product_id=prod.id,
                sku="900000173",
                product_name="Mì GĐ_Gà SP 30gói",
                boxes_per_carton=1,
                sale_qty=60,
                promo_qty=0,
                quantity=60,
                unit_price=2633,
                amount=152980,
            )
        )
        db.commit()

        # 1. Chưa khai báo quy cách trên SP DMS -> giữ nguyên 1 (KHÔNG tự suy luận từ tên "30 gói")
        dos_before = list_delivery_orders(db)
        assert len(dos_before) == 1
        item_before = dos_before[0].items[0]
        assert item_before.invoice_product_code == "900000173"
        assert item_before.invoice_product_name == "Mì Gấu Đỏ 30 gói Gà SP"
        assert item_before.unit_name == "Gói"
        assert item_before.effective_boxes_per_carton == 1

        # 2. Khai báo quy cách 30 trên SP DMS -> đồng bộ sang Product và DO trả về 30
        dp.boxes_per_carton = 30
        _sync_dms_spec_to_products(db, dp)
        db.commit()

        db.refresh(prod)
        assert prod.boxes_per_carton == 30

        dos_after = list_delivery_orders(db)
        item_after = dos_after[0].items[0]
        assert item_after.effective_boxes_per_carton == 30
    finally:
        db.close()


def test_cannot_start_delivery_before_warehouse_completes_dr():
    db = _make_session()
    try:
        wh = Warehouse(code="KHO-001", name="Kho tổng", location="Nghệ An", manager="Thủ kho")
        db.add(wh)
        db.flush()

        dr = DeliveryRequest(
            code="DR-TEST-001",
            warehouse_id=wh.id,
            status="SUBMITTED",
        )
        db.add(dr)
        db.flush()

        do = DeliveryOrder(
            code="DO-TEST-GUARD",
            customer_code="1301717",
            customer_name="Liệu Hoàn",
            delivery_request_id=dr.id,
            status="ASSIGNED",
            total_qty=60,
            total_amount=152980,
            order_count=1,
        )
        db.add(do)
        db.commit()

        # Phiếu xuất kho chưa COMPLETED -> chặn chuyển sang IN_TRANSIT hoặc DELIVERED
        with pytest.raises(ValueError, match="chưa xuất kho"):
            update_delivery_order_status(db, do.id, "IN_TRANSIT")

        with pytest.raises(ValueError, match="chưa xuất kho"):
            update_delivery_order_status(db, do.id, "DELIVERED")

        # Nếu lỡ bị kẹt ở IN_TRANSIT khi DR chưa xuất kho -> cho phép đưa về ASSIGNED
        do.status = "IN_TRANSIT"
        db.commit()
        reset_do = update_delivery_order_status(db, do.id, "ASSIGNED")
        assert reset_do.status == "ASSIGNED"
        assert reset_do.delivery_request_status == "SUBMITTED"

        # Khi thủ kho hoàn tất xuất kho (COMPLETED) -> cho phép đi giao & giao thành công
        dr.status = "COMPLETED"
        db.commit()
        in_transit = update_delivery_order_status(db, do.id, "IN_TRANSIT")
        assert in_transit.status == "IN_TRANSIT"
        assert in_transit.delivery_request_status == "COMPLETED"

        delivered = update_delivery_order_status(db, do.id, "DELIVERED")
        assert delivered.status == "DELIVERED"
    finally:
        db.close()


def test_one_step_complete_from_submitted_updates_linked_do():
    from app.crud import delivery_request as dr_crud

    db = _make_session()
    try:
        wh = Warehouse(code="KHO-002", name="Kho phụ", location="Nghệ An", manager="Thủ kho")
        db.add(wh)
        db.flush()

        dr = DeliveryRequest(
            code="DR-ONESTEP-001",
            warehouse_id=wh.id,
            status="SUBMITTED",
        )
        db.add(dr)
        db.flush()

        do = DeliveryOrder(
            code="DO-ONESTEP-001",
            customer_code="1301717",
            customer_name="Liệu Hoàn",
            delivery_request_id=dr.id,
            status="ASSIGNED",
            total_qty=30,
            total_amount=90000,
            order_count=1,
        )
        db.add(do)
        db.commit()

        # Xuất kho 1 bước trực tiếp từ SUBMITTED -> COMPLETED (không cần qua RECEIVED)
        completed_dr = dr_crud.transition(db, dr.id, "complete", performed_by="Thủ kho")
        assert completed_dr.status == "COMPLETED"
        assert completed_dr.received_at is not None
        assert completed_dr.completed_at is not None

        db.refresh(do)
        assert do.status == "IN_TRANSIT"
    finally:
        db.close()

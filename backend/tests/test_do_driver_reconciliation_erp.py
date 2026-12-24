"""ERP regression tests: DO Tổng per-driver reconciliation against DeliveryRequest (PXK)."""
from datetime import date, datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.employee import Employee
from app.models.inventory import (
    DeliveryOrder,
    DeliveryOrderItem,
    DeliveryOrderSource,
    DeliveryRequest,
    DeliveryRequestItem,
    InventoryLot,
    Warehouse,
    WarehouseLocation,
)
from app.models.multi_tenant_invoice import Distributor
from app.models.product import DistributorProduct, InvoiceProduct
from app.services import delivery_order_service as service


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_env(db):
    dist = Distributor(code="NPP1", name="NPP Trung Đông")
    db.add(dist)
    db.commit()

    wh = Warehouse(distributor_id=dist.id, code="KHO1", name="Kho Chính", location="HN")
    emp1 = Employee(
        code="NV01",
        name="Nguyễn Văn A",
        position="NVGH",
        phone="0901111111",
        email="nv01@test.local",
        distributor_id=dist.id,
    )
    emp2 = Employee(
        code="NV02",
        name="Trần Văn B",
        position="NVGH",
        phone="0902222222",
        email="nv02@test.local",
        distributor_id=dist.id,
    )
    ip = InvoiceProduct(
        distributor_id=dist.id,
        code="SP01",
        name="Sữa tươi 180ml",
        unit_name="Hộp",
        status="active",
    )
    db.add_all([wh, emp1, emp2, ip])
    db.commit()

    loc = WarehouseLocation(warehouse_id=wh.id, code="A1-01", name="Kệ A1", is_active=True)
    dp = DistributorProduct(
        distributor_id=dist.id,
        distributor_name=dist.name,
        distributor_sku="SP01",
        distributor_product_name="Sữa tươi 180ml",
        invoice_product_id=ip.id,
        invoice_product_code=ip.code,
        boxes_per_carton=48,
        unit="Hộp",
        status="active",
    )
    db.add_all([loc, dp])
    db.commit()

    lot = InventoryLot(
        warehouse_id=wh.id,
        location_id=loc.id,
        product_id=dp.id,
        lot_number="LOT-2026",
        expiry_date=datetime(2027, 12, 31),
        quantity_on_hand=500,
    )
    db.add(lot)
    db.commit()
    return dist, wh, emp1, emp2, dp


def test_merge_blocks_mixing_draft_and_dispatched_or_different_drivers(db_session):
    dist, wh, emp1, emp2, dp = _seed_env(db_session)
    dr = DeliveryRequest(code="PXK-001", warehouse_id=wh.id, distributor_id=dist.id, status="SUBMITTED")
    db_session.add(dr)
    db_session.commit()

    do_dispatched_1 = DeliveryOrder(
        code="DO-1",
        distributor_id=dist.id,
        customer_code="KH01",
        customer_name="Cửa hàng A",
        employee_id=emp1.id,
        employee_code=emp1.code,
        employee_name=emp1.name,
        delivery_request_id=dr.id,
        status="ASSIGNED",
        total_qty=10,
        planned_date=date.today(),
    )
    do_draft = DeliveryOrder(
        code="DO-2",
        distributor_id=dist.id,
        customer_code="KH01",
        customer_name="Cửa hàng A",
        employee_id=emp1.id,
        employee_code=emp1.code,
        employee_name=emp1.name,
        delivery_request_id=None,
        status="DRAFT",
        total_qty=5,
        planned_date=date.today(),
    )
    do_dispatched_2_other_emp = DeliveryOrder(
        code="DO-3",
        distributor_id=dist.id,
        customer_code="KH01",
        customer_name="Cửa hàng A",
        employee_id=emp2.id,
        employee_code=emp2.code,
        employee_name=emp2.name,
        delivery_request_id=dr.id,
        status="ASSIGNED",
        total_qty=8,
        planned_date=date.today(),
    )
    db_session.add_all([do_dispatched_1, do_draft, do_dispatched_2_other_emp])
    db_session.commit()

    # 1. Cấm gộp DO đã xuất kho với DO DRAFT chưa xếp kho
    with pytest.raises(ValueError, match="Không thể gộp Lệnh Giao Hàng đã xếp xe/xuất kho với Lệnh chưa xếp kho"):
        service.merge_delivery_orders(db_session, [do_dispatched_1.id, do_draft.id])

    # 2. Cấm gộp 2 DO đã xuất kho thuộc 2 NVGH khác nhau
    with pytest.raises(ValueError, match="nhiều NVGH khác nhau"):
        service.merge_delivery_orders(db_session, [do_dispatched_1.id, do_dispatched_2_other_emp.id])


def test_dispatch_reconciles_per_driver_totals_exact_match(db_session):
    dist, wh, emp1, emp2, dp = _seed_env(db_session)

    # NV01 có 2 DO cùng KH01 (gộp thành DO Tổng = 24 + 12 = 36 hộp)
    do1 = DeliveryOrder(
        code="DO-101",
        distributor_id=dist.id,
        customer_code="KH01",
        customer_name="Cửa hàng 1",
        employee_id=emp1.id,
        employee_code="nv01",  # cố tình viết thường để kiểm tra chuẩn hóa
        employee_name=emp1.name,
        status="DRAFT",
        total_qty=24,
        total_amount=240000,
        planned_date=date.today(),
    )
    do2 = DeliveryOrder(
        code="DO-102",
        distributor_id=dist.id,
        customer_code="KH01",
        customer_name="Cửa hàng 1",
        employee_id=emp1.id,
        employee_code="NV01",
        employee_name=emp1.name,
        status="DRAFT",
        total_qty=12,
        total_amount=120000,
        planned_date=date.today(),
    )
    # NV02 có 1 DO riêng = 48 hộp
    do3 = DeliveryOrder(
        code="DO-103",
        distributor_id=dist.id,
        customer_code="KH02",
        customer_name="Cửa hàng 2",
        employee_id=emp2.id,
        employee_code="NV02",
        employee_name=emp2.name,
        status="DRAFT",
        total_qty=48,
        total_amount=480000,
        planned_date=date.today(),
    )
    db_session.add_all([do1, do2, do3])
    db_session.flush()

    db_session.add_all([
        DeliveryOrderSource(delivery_order_id=do1.id, order_number="SO-101", customer_code="KH01", amount=240000, total_qty=24),
        DeliveryOrderItem(delivery_order_id=do1.id, source_order_number="SO-101", product_id=dp.id, sku="SP01", product_name=dp.distributor_product_name, quantity=24, unit_price=10000, amount=240000),
        DeliveryOrderSource(delivery_order_id=do2.id, order_number="SO-102", customer_code="KH01", amount=120000, total_qty=12),
        DeliveryOrderItem(delivery_order_id=do2.id, source_order_number="SO-102", product_id=dp.id, sku="SP01", product_name=dp.distributor_product_name, quantity=12, unit_price=10000, amount=120000),
        DeliveryOrderSource(delivery_order_id=do3.id, order_number="SO-103", customer_code="KH02", amount=480000, total_qty=48),
        DeliveryOrderItem(delivery_order_id=do3.id, source_order_number="SO-103", product_id=dp.id, sku="SP01", product_name=dp.distributor_product_name, quantity=48, unit_price=10000, amount=480000),
    ])
    db_session.commit()

    master = service.merge_delivery_orders(db_session, [do1.id, do2.id], performed_by="admin")
    assert master.distributor_id == dist.id
    assert master.total_qty == 36

    result = service.dispatch_dos_to_delivery_request(
        db_session,
        delivery_order_ids=[master.id, do3.id],
        warehouse_id=wh.id,
        created_by="admin",
        submit_to_warehouse=True,
    )
    assert result["total_qty"] == 84

    dr_items = db_session.scalars(
        select(DeliveryRequestItem).where(DeliveryRequestItem.request_id == result["delivery_request_id"])
    ).all()
    assert len(dr_items) == 1
    item = dr_items[0]
    assert item.quantity == 84
    allocs = item.employee_allocations or {}
    # Tổng từng NVGH trên Phiếu Xuất Kho khớp tuyệt đối 100% với DO Tổng của từng NVGH
    assert allocs["NV01"]["quantity"] == 36
    assert allocs["NV02"]["quantity"] == 48
    assert sum(v["quantity"] for v in allocs.values()) == item.quantity

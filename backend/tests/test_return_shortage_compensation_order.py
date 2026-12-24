"""4-way ERP tests: Warehouse partial return receipt -> auto 'Đơn bù/Đã giao' + full credit of cancelled order + NVGH compensation debt."""
from datetime import datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.crud import debt_ledger as crud
from app.models.employee import Employee
from app.models.finance import DebtLedgerEntry, DeliveryReturn, DeliveryReturnItem
from app.models.inventory import (
    DeliveryRequest,
    DeliveryRequestOrder,
    DeliveryRequestOrderItem,
    InventoryLot,
    Warehouse,
    WarehouseLocation,
)
from app.models.multi_tenant_invoice import Distributor
from app.models.product import DistributorProduct
from app.models.vinamilk import VinamilkOrderSnapshot
from app.schemas.debt_ledger import DeliveryReturnReceiveItem
from app.services import delivery_order_service as do_service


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


def test_partial_return_creates_compensation_order_and_balances_4_ways(db_session):
    dist = Distributor(code="NPP1", name="NPP Trung Đông")
    db_session.add(dist)
    db_session.commit()

    wh = Warehouse(distributor_id=dist.id, code="KHO1", name="Kho Chính", location="HN")
    emp = Employee(
        code="NV01",
        name="Nguyễn Văn A",
        position="NVGH",
        phone="0901111111",
        email="nv01@test.local",
        distributor_id=dist.id,
    )
    dp = DistributorProduct(
        distributor_id=dist.id,
        distributor_name=dist.name,
        distributor_sku="SP01",
        distributor_product_name="Sữa tươi 180ml",
        unit="Hộp",
        status="active",
    )
    db_session.add_all([wh, emp, dp])
    db_session.commit()

    loc = WarehouseLocation(warehouse_id=wh.id, code="A1", name="Kệ A1", is_active=True)
    dr = DeliveryRequest(code="PXK-001", warehouse_id=wh.id, distributor_id=dist.id, status="COMPLETED")
    db_session.add_all([loc, dr])
    db_session.commit()

    dro = DeliveryRequestOrder(
        delivery_request_id=dr.id,
        order_number="SO-ORIG-001",
        employee_id=emp.id,
        employee_code=emp.code,
        employee_name=emp.name,
        customer_code="KH01",
        customer_name="Cửa hàng 1",
        amount=1_000_000,
    )
    db_session.add(dro)
    db_session.commit()

    dro_item = DeliveryRequestOrderItem(
        delivery_request_order_id=dro.id,
        product_id=dp.id,
        ordered_qty=10,
        delivered_qty=10,
        returned_qty=0,
        unit_price=100_000,
        line_total=1_000_000,
    )
    # Công nợ ban đầu khi xuất đơn gốc: +1.000.000đ
    orig_debt = DebtLedgerEntry(
        distributor_id=dist.id,
        party_type="EMPLOYEE",
        party_id=emp.id,
        entry_type="DELIVERY_EXPORT",
        amount=1_000_000,
        source_type="DELIVERY_REQUEST",
        source_id=dr.id,
        source_code=dr.code,
        document_date=datetime.utcnow(),
        created_by="admin",
    )
    ret = DeliveryReturn(
        code="PTH-001",
        distributor_id=dist.id,
        delivery_request_id=dr.id,
        employee_id=emp.id,
        order_id=dro.id,
        amount=1_000_000,
        status="PENDING_WAREHOUSE",
        settlement_party_type="EMPLOYEE",
        settlement_party_id=emp.id,
    )
    db_session.add_all([dro_item, orig_debt, ret])
    db_session.commit()

    ret_item = DeliveryReturnItem(
        delivery_return_id=ret.id,
        product_id=dp.id,
        quantity=10,
        unit_price=100_000,
        amount=1_000_000,
        item_condition="GOOD",
    )
    db_session.add(ret_item)
    db_session.commit()

    # Thủ kho thực nhận 8/10 hộp (thiếu 2 hộp), bật tạo Đơn bù với giá mới 110.000đ/hộp (= 220.000đ)
    updated_ret = crud.receive_delivery_return(
        db_session,
        return_id=ret.id,
        received_by="thukho",
        items_payload=[
            DeliveryReturnReceiveItem(
                item_id=ret_item.id,
                actual_received_qty=8,
                item_condition="GOOD",
                location_id=loc.id,
                lot_number="LOT-RET-01",
                compensation_unit_price=110_000,
            )
        ],
        restore_stock=True,
        create_compensation_order=True,
        note="Thiếu 2 hộp, lập đơn bù NVGH",
    )
    assert updated_ret.status == "WAREHOUSE_RECEIVED"

    # Chiều 1: Tồn kho WMS chỉ nhập lại đúng 8 hộp thực nhận
    lots = db_session.scalars(select(InventoryLot).where(InventoryLot.product_id == dp.id)).all()
    assert sum(l.quantity_on_hand for l in lots) == 8

    # Chiều 2: Màn hình trả hàng khớp đủ 10/10 (returned_qty == 10, delivered_qty == 0)
    db_session.refresh(dro_item)
    assert dro_item.returned_qty == 10
    assert dro_item.delivered_qty == 0

    # Chiều 3: Đơn bù "Đơn bù/Đã giao" được sinh ra cho đúng 2 hộp = 220.000đ
    comp_snaps = db_session.scalars(
        select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.sync_source == "RETURN_COMPENSATION")
    ).all()
    assert len(comp_snaps) == 1
    comp = comp_snaps[0]
    assert comp.status == "Đơn bù/Đã giao"
    assert comp.processing_status == "Đơn bù/Đã giao"
    assert comp.distributor_code == "NPP1"
    assert comp.raw_payload["quantity"] == 2
    assert comp.raw_payload["amount"] == 220_000

    # Chiều 4: Công nợ NVGH cân bằng tuyệt đối: +1.000.000 (gốc) - 1.000.000 (tất toán hủy) + 220.000 (đơn bù) = +220.000đ
    ledger = db_session.scalars(
        select(DebtLedgerEntry).where(DebtLedgerEntry.party_id == emp.id)
    ).all()
    net_balance = round(sum(float(e.amount) for e in ledger), 2)
    assert net_balance == 220_000.0

    # Chốt chặn: Đơn bù KHÔNG hiện trong danh sách chờ tạo DO và bị chặn nếu cố tạo DO
    pending_dos = do_service.list_pending_orders_for_do(db_session, distributor_id=dist.id)
    assert all(p["order_number"] != comp.order_number for p in pending_dos)
    with pytest.raises(ValueError, match="Đơn bù/Đã giao"):
        do_service.create_dos_from_orders(db_session, [comp.order_number])

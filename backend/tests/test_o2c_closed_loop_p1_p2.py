from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.core.idempotency import check_idempotency, store_idempotency
from app.core.sequence import next_document_code
from app.crud import bank_receipt as bank_receipt_crud
from app.crud import delivery_request as dr_crud
from app.crud import inventory as inv_crud
from app.models.accounting_period import AccountingPeriod
from app.models.customer import Customer, Store
from app.models.employee import Employee
from app.models.finance import DebtLedgerEntry, DeliveryReturn, DeliveryReturnItem
from app.models.inventory import (
    DeliveryAllocation,
    DeliveryOrder,
    DeliveryRequest,
    DeliveryRequestItem,
    DeliveryRequestOrder,
    InventoryLot,
    InventoryTransaction,
    Warehouse,
    WarehouseLocation,
)
from app.models.multi_tenant_invoice import Distributor, DistributorInvoiceConfig
from app.models.product import Product, ProductCategory, ProductGroup, ProductGroupItem, ProductUnit
from app.models.vinamilk import VinamilkOrderSnapshot
from app.schemas.inventory import StockAdjust
from app.services.delivery_order_service import (
    auto_create_dos_for_orders,
    update_delivery_order_status,
)
from app.services.einvoice_gateway import InvoiceFormEngine


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        wh = Warehouse(code="WH-T", name="Kho Test", location="HCM")
        session.add(wh)
        session.flush()
        loc = WarehouseLocation(warehouse_id=wh.id, code="A-01", name="Ke A1", is_active=True)
        session.add(loc)
        cat = ProductCategory(code="CAT-1", name="Sua")
        unit = ProductUnit(code="HOP", name="Hop")
        session.add_all([cat, unit])
        session.flush()
        prod = Product(
            sku="SKU-001",
            name="Sua tuoi 1L",
            category_id=cat.id,
            unit_id=unit.id,
            base_price=10000,
            vat_rate=10.0,
            boxes_per_carton=12,
        )
        session.add(prod)
        session.flush()
        pg = ProductGroup(name="Sua tuoi 1L", representative_product_id=prod.id)
        session.add(pg)
        session.flush()
        session.add(ProductGroupItem(product_group_id=pg.id, product_id=prod.id))
        emp = Employee(
            code="NV01",
            name="Nguyen Van A",
            position="NVGH",
            phone="0901234567",
            email="nv01@test.local",
            status="active",
        )
        store = Store(code="CH01", name="Tap hoa A", credit_limit=500000.0)
        session.add_all([emp, store])
        session.flush()
        cust = Customer(code="CH01", name="Tap hoa A", type="RETAIL", store_id=store.id)
        session.add(cust)
        session.commit()
        yield session


def test_sequence_generates_unique_monotonic_codes(db: Session):
    c1 = next_document_code(db, "SO", ref_date=date(2026, 11, 30))
    c2 = next_document_code(db, "SO", ref_date=date(2026, 11, 30))
    c3 = next_document_code(db, "PAY", ref_date=date(2026, 11, 30))
    assert c1 == "SO-261130-0001"
    assert c2 == "SO-261130-0002"
    assert c3 == "PAY-261130-0001"


def test_idempotency_replays_and_rejects_mismatch(db: Session):
    replayed, cached, h1 = check_idempotency(db, "key-1", "/api/v1/test", {"a": 1})
    assert replayed is False
    assert cached is None
    store_idempotency(db, "key-1", "/api/v1/test", h1, {"ok": True, "id": 99})

    replayed2, cached2, _ = check_idempotency(db, "key-1", "/api/v1/test", {"a": 1})
    assert replayed2 is True
    assert cached2 == {"ok": True, "id": 99}

    with pytest.raises(HTTPException) as exc:
        check_idempotency(db, "key-1", "/api/v1/test", {"a": 2})
    assert exc.value.status_code == 409


def test_do_state_machine_blocks_invalid_transitions(db: Session):
    do_obj = DeliveryOrder(
        code="DO-TEST-001",
        status="DRAFT",
        customer_code="CH01",
        customer_name="Tap hoa A",
        total_qty=10,
        total_amount=100000,
    )
    db.add(do_obj)
    db.commit()

    # Cannot jump directly DRAFT -> DELIVERED
    with pytest.raises(ValueError, match="Không thể chuyển"):
        update_delivery_order_status(db, do_obj.id, "DELIVERED")

    # A delivery request must be completed by the warehouse before delivery can start.
    update_delivery_order_status(db, do_obj.id, "ASSIGNED")
    with pytest.raises(ValueError, match="chưa có Phiếu xuất kho"):
        update_delivery_order_status(db, do_obj.id, "IN_TRANSIT")

    request = DeliveryRequest(
        code="DR-STATE-TEST",
        warehouse_id=db.scalar(select(Warehouse)).id,
        status="SUBMITTED",
    )
    db.add(request)
    db.flush()
    do_obj.delivery_request_id = request.id
    dr_crud.transition(db, request.id, "complete")
    assert do_obj.status == "IN_TRANSIT"
    updated = update_delivery_order_status(db, do_obj.id, "DELIVERED")
    assert updated.status == "DELIVERED"

    # Cannot revert DELIVERED -> DRAFT
    with pytest.raises(ValueError, match="Không thể chuyển"):
        update_delivery_order_status(db, do_obj.id, "DRAFT")


def test_manual_out_respects_delivery_allocation_and_positive_adjust(db: Session):
    wh = db.scalar(select(Warehouse))
    loc = db.scalar(select(WarehouseLocation))
    prod = db.scalar(select(Product))

    # Opening stock = 10
    inv_crud.adjust_stock(
        db,
        StockAdjust(
            warehouse_id=wh.id,
            product_id=prod.id,
            type="OPENING",
            quantity=10,
            lot_number="LOT-1",
            location_id=loc.id,
        ),
    )
    lot = db.scalar(select(InventoryLot).where(InventoryLot.product_id == prod.id))

    # Active DeliveryRequest reserves 8 units
    dr = DeliveryRequest(code="DR-RES-1", warehouse_id=wh.id, status="SUBMITTED")
    db.add(dr)
    db.flush()
    item = DeliveryRequestItem(request_id=dr.id, product_id=prod.id, quantity=8)
    db.add(item)
    db.flush()
    db.add(
        DeliveryAllocation(
            item_id=item.id,
            allocated_quantity=8,
            lot_id=lot.id,
            location_id=loc.id,
        )
    )
    db.commit()

    # Attempting to manually OUT 5 units must fail (only 2 unreserved!)
    with pytest.raises(ValueError, match="giữ chỗ"):
        inv_crud.adjust_stock(
            db,
            StockAdjust(
                warehouse_id=wh.id,
                product_id=prod.id,
                type="OUT",
                quantity=5,
                lot_number="LOT-1",
                location_id=loc.id,
            ),
        )

    # Positive ADJUST should now work (+4 units -> total 14)
    txn = inv_crud.adjust_stock(
        db,
        StockAdjust(
            warehouse_id=wh.id,
            product_id=prod.id,
            type="ADJUST",
            quantity=4,
            lot_number="LOT-1",
            location_id=loc.id,
        ),
    )
    assert txn.quantity == 4
    db.refresh(lot)
    assert lot.quantity_on_hand == 14


def test_bank_allocatable_orders_uses_net_amount_and_93_day_span_no_crash(db: Session):
    wh = db.scalar(select(Warehouse))
    emp = db.scalar(select(Employee))
    store = db.scalar(select(Store))

    # Two completed trips 150 days apart (> 93 days)
    dr_old = DeliveryRequest(
        code="DR-OLD",
        warehouse_id=wh.id,
        status="COMPLETED",
        completed_at=datetime.utcnow() - timedelta(days=150),
    )
    dr_new = DeliveryRequest(
        code="DR-NEW",
        warehouse_id=wh.id,
        status="COMPLETED",
        completed_at=datetime.utcnow() - timedelta(days=1),
    )
    db.add_all([dr_old, dr_new])
    db.flush()

    dro = DeliveryRequestOrder(
        delivery_request_id=dr_new.id,
        store_id=store.id,
        order_number="ORD-NET-1",
        employee_id=emp.id,
        employee_code=emp.code,
        customer_code=store.code,
        customer_name=store.name,
        amount=Decimal("200000"),
        returned_amount=Decimal("50000"),
        net_amount=Decimal("150000"),
        payment_status="UNPAID",
    )
    db.add(dro)
    db.commit()

    # Allocatable order must use net_amount (150,000), not gross amount (200,000)
    orders = bank_receipt_crud.get_allocatable_orders_for_store(db, store_id=store.id)
    assert len(orders) == 1
    assert orders[0]["total_amount"] == 150000.0
    assert orders[0]["remaining_amount"] == 150000.0

    # 150-day span must NOT crash with 93-day ValueError
    emp_days = bank_receipt_crud.get_allocatable_employee_days_for_store(db, store_id=store.id)
    assert isinstance(emp_days, list)


def test_credit_approval_pending_blocks_auto_create_do(db: Session):
    snap = VinamilkOrderSnapshot(
        remote_key="manual:TC-CREDIT-001:1",
        order_number="TC-CREDIT-001",
        customer_code="CH01",
        customer_name="Tap hoa A",
        product_code="SKU-001",
        product_name="Sua tuoi 1L",
        status="Đã duyệt",
        is_synthetic=True,
        credit_approval_status="PENDING_APPROVAL",
        order_created_date=date.today(),
        synced_from=date.today(),
        synced_to=date.today(),
        raw_payload={"Số lượng": 5, "Đơn giá": 10000, "Thành tiền": 50000},
    )
    db.add(snap)
    db.commit()

    dos = auto_create_dos_for_orders(db, ["TC-CREDIT-001"], only_recent_days=None)
    assert dos == []


def test_einvoice_uses_product_vat_delivered_qty_and_no_double_promo_discount(db: Session):
    wh = db.scalar(select(Warehouse))
    emp = db.scalar(select(Employee))
    prod = db.scalar(select(Product))

    dist = Distributor(code="NPP1", name="NPP Test", tax_code="0101234567")
    db.add(dist)
    db.flush()
    cfg = DistributorInvoiceConfig(
        distributor_id=dist.id,
        provider="VIETTEL",
        default_vat_rate=8.0,
        promo_handling="DISCOUNT_LINE",
        discount_display="TOTAL_BOTTOM",
        invoice_qty_source="DELIVERED",
    )
    db.add(cfg)

    snap = VinamilkOrderSnapshot(
        remote_key="vnm:ORD-INV-1:1",
        order_number="ORD-INV-1",
        customer_code="CH01",
        customer_name="Tap hoa A",
        product_code=prod.sku,
        product_name=prod.name,
        order_created_date=date.today(),
        synced_from=date.today(),
        synced_to=date.today(),
        raw_payload={
            "Số lượng": 10,
            "Số lượng KM": 2,
            "Giá bán": 10000,
            "Số tiền CK": 5000,
        },
    )
    db.add(snap)

    # 3 units were returned and received by warehouse -> delivered qty should be 7
    dr = DeliveryRequest(code="DR-INV-1", warehouse_id=wh.id, status="COMPLETED")
    db.add(dr)
    db.flush()
    dro = DeliveryRequestOrder(
        delivery_request_id=dr.id,
        order_number="ORD-INV-1",
        employee_id=emp.id,
        employee_code=emp.code,
        amount=100000,
    )
    db.add(dro)
    db.flush()
    ret = DeliveryReturn(
        code="RET-INV-1",
        delivery_request_id=dr.id,
        employee_id=emp.id,
        order_id=dro.id,
        amount=30000,
        status="WAREHOUSE_RECEIVED",
    )
    db.add(ret)
    db.flush()
    db.add(
        DeliveryReturnItem(
            delivery_return_id=ret.id,
            product_id=prod.id,
            quantity=3,
            actual_received_qty=3,
            unit_price=10000,
            amount=30000,
        )
    )
    db.commit()

    docs = InvoiceFormEngine.build_invoice_previews(db, dist, cfg, ["ORD-INV-1"])
    assert len(docs) == 1
    doc = docs[0]
    normal_line = next(it for it in doc.items if it.item_type == "NORMAL")
    # Delivered qty = 10 - 3 = 7
    assert normal_line.quantity == 7.0
    # Product.vat_rate = 10% (not default 8%)
    assert normal_line.vat_rate == 10.0
    # Subtotal = 7 * 10,000 - 5,000 = 65,000 (promo_val 20,000 must NOT be subtracted!)
    assert doc.subtotal_before_tax == 65000.0
    # VAT = 10% of 65,000 = 6,500
    assert doc.vat_amount == 6500.0


def test_close_trip_settlement_locks_trip(db: Session):
    wh = db.scalar(select(Warehouse))
    emp = db.scalar(select(Employee))
    dr = DeliveryRequest(code="DR-CLOSE-1", warehouse_id=wh.id, status="COMPLETED", completed_at=datetime.utcnow())
    db.add(dr)
    db.flush()
    db.add(
        DeliveryRequestOrder(
            delivery_request_id=dr.id,
            order_number="ORD-CL-1",
            employee_id=emp.id,
            employee_code=emp.code,
            amount=100000,
            payment_status="PAID_CASH",
            payment_method="CASH",
        )
    )
    db.commit()

    res = dr_crud.close_trip_settlement(db, dr.id, note="Can doi xong", performed_by="ketoan1")
    assert res["variance"] == 0.0
    assert res["settled_by"] == "ketoan1"

    with pytest.raises(ValueError, match="đã được chốt"):
        dr_crud.close_trip_settlement(db, dr.id, performed_by="ketoan1")


def test_period_lock_blocks_inventory_adjustment(db: Session):
    wh = db.scalar(select(Warehouse))
    prod = db.scalar(select(Product))
    dist = Distributor(code="NPP-LOCK", name="NPP Lock", tax_code="0109999999")
    db.add(dist)
    db.flush()
    today = datetime.utcnow().date()
    db.add(
        AccountingPeriod(
            distributor_id=dist.id,
            year=today.year,
            month=today.month,
            is_locked=True,
            locked_by="admin",
        )
    )
    db.commit()

    with pytest.raises(HTTPException) as exc:
        inv_crud.adjust_stock(
            db,
            StockAdjust(warehouse_id=wh.id, product_id=prod.id, type="IN", quantity=5),
        )
    assert exc.value.status_code == 423

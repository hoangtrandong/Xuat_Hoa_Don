"""Wave 4 regression tests: Idempotency-Key replay/conflict & GET cross-tenant read isolation."""
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.v1.endpoints.delivery_orders import (
    get_merge_suggestions,
    get_pending_orders_for_do,
)
from app.api.v1.endpoints.delivery_requests import list_borrowed_goods
from app.api.v1.endpoints.delivery_returns import get_eligible_new_orders
from app.api.v1.endpoints.inventory import confirm_inventory_import
from app.core.database import Base
from app.crud import employee_borrow as borrow_crud
from app.models.inventory import (
    DeliveryOrder,
    InventoryLot,
    InventoryTransaction,
    Warehouse,
    WarehouseLocation,
)
from app.models.multi_tenant_invoice import Distributor
from app.models.product import DistributorProduct
from app.models.vinamilk import VinamilkOrderSnapshot
from app.schemas.inventory import (
    InventoryImportAllocation,
    InventoryImportConfirm,
    InventoryImportItem,
)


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


def _make_user(user_id: int, username: str, dist_id: int | None, role_name: str = "admin"):
    return SimpleNamespace(
        id=user_id,
        username=username,
        distributor_id=dist_id,
        roles=[SimpleNamespace(name=role_name)],
    )


def test_inventory_import_confirm_idempotency_prevents_double_post(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    db_session.add(dist1)
    db_session.commit()

    wh1 = Warehouse(distributor_id=dist1.id, code="KHO1", name="Kho 1", location="HN")
    dp1 = DistributorProduct(
        distributor_id=dist1.id,
        distributor_name=dist1.name,
        distributor_sku="SP01",
        distributor_product_name="Sản phẩm 1",
        status="active",
    )
    db_session.add_all([wh1, dp1])
    db_session.commit()

    loc1 = WarehouseLocation(warehouse_id=wh1.id, code="A1", name="Kệ A1", is_active=True)
    db_session.add(loc1)
    db_session.commit()

    u1 = _make_user(1, "u1", dist1.id, "admin")
    payload = InventoryImportConfirm(
        warehouse_id=wh1.id,
        invoice_number="INV-001",
        items=[
            InventoryImportItem(
                product_id=dp1.id,
                sku="SP01",
                product_name="Sản phẩm 1",
                lot_number="LOT-01",
                expiry_date=datetime(2027, 12, 31),
                quantity=20,
                actual_qty=20,
                allocations=[InventoryImportAllocation(location_id=loc1.id, quantity=20)],
            )
        ],
    )

    # Lần 1: ghi 20 hộp
    r1 = confirm_inventory_import(
        payload=payload,
        db=db_session,
        current_user=u1,
        idempotency_key="idem-import-001",
    )
    assert len(r1) == 1

    # Lần 2 (retry cùng key & payload): trả kết quả cũ, KHÔNG cộng thêm tồn kho
    r2 = confirm_inventory_import(
        payload=payload,
        db=db_session,
        current_user=u1,
        idempotency_key="idem-import-001",
    )
    assert len(r2) == 1
    lots = db_session.scalars(select(InventoryLot).where(InventoryLot.product_id == dp1.id)).all()
    assert sum(l.quantity_on_hand for l in lots) == 20
    txns = db_session.scalars(select(InventoryTransaction)).all()
    assert len(txns) == 1

    # Lần 3 (cùng key nhưng khác payload): báo 409 Conflict
    diff_payload = payload.model_copy(update={"invoice_number": "INV-002"})
    with pytest.raises(HTTPException) as exc:
        confirm_inventory_import(
            payload=diff_payload,
            db=db_session,
            current_user=u1,
            idempotency_key="idem-import-001",
        )
    assert exc.value.status_code == 409


def test_get_read_endpoints_do_not_leak_cross_tenant_data(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    dist2 = Distributor(code="NPP2", name="NPP 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()

    today = date.today()
    snap1 = VinamilkOrderSnapshot(
        remote_key="K-NPP1-1",
        order_number="ORD-NPP1-999",
        customer_code="KH1",
        customer_name="KH NPP1",
        product_code="SP01",
        product_name="SP 1",
        distributor_code="NPP1",
        order_created_date=today,
        synced_from=today,
        synced_to=today,
        raw_payload={"quantity": 10, "amount": 100000},
    )
    do1 = DeliveryOrder(
        code="DO-NPP1-A",
        distributor_id=dist1.id,
        customer_code="KH1",
        customer_name="KH NPP1",
        status="DRAFT",
        is_master=False,
        planned_date=today,
    )
    do2 = DeliveryOrder(
        code="DO-NPP1-B",
        distributor_id=dist1.id,
        customer_code="KH1",
        customer_name="KH NPP1",
        status="DRAFT",
        is_master=False,
        planned_date=today,
    )
    dp1 = DistributorProduct(
        distributor_id=dist1.id,
        distributor_name=dist1.name,
        distributor_sku="SP01",
        distributor_product_name="SP 1",
        status="active",
    )
    db_session.add_all([snap1, do1, do2, dp1])
    db_session.commit()

    borrow_crud.create_posted_batch(
        db_session,
        import_hash="borrow-npp1",
        filename="npp1.xlsx",
        entries=[
            {
                "product_id": dp1.id,
                "external_employee_code": "NV01",
                "quantity": -3,
                "amount": -30000,
            }
        ],
        created_by="u1",
    )
    db_session.commit()

    u1 = _make_user(1, "u1", dist1.id)
    u2 = _make_user(2, "u2", dist2.id)

    # NPP1 thấy dữ liệu của mình, NPP2 không thấy gì của NPP1
    assert len(get_pending_orders_for_do(db=db_session, current_user=u1)) == 1
    assert len(get_pending_orders_for_do(db=db_session, current_user=u2)) == 0

    assert len(get_merge_suggestions(db=db_session, current_user=u1)) == 1
    assert len(get_merge_suggestions(db=db_session, current_user=u2)) == 0

    assert len(get_eligible_new_orders(db=db_session, current_user=u1)) == 1
    assert len(get_eligible_new_orders(db=db_session, current_user=u2)) == 0

    ledger_u1 = list_borrowed_goods(db=db_session, current_user=u1)
    ledger_u2 = list_borrowed_goods(db=db_session, current_user=u2)
    assert len(ledger_u1.get("balances", [])) == 1
    assert len(ledger_u2.get("balances", [])) == 0

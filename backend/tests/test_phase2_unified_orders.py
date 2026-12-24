"""Phase 2 tests: Unified Order Abstraction Service (DMS + Manual SalesOrder) with tenant isolation."""
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.v1.endpoints.sales import get_unified_order_endpoint, list_unified_orders_endpoint
from app.core.database import Base
from app.models.customer import Customer
from app.models.inventory import Warehouse
from app.models.multi_tenant_invoice import Distributor
from app.models.product import DistributorProduct
from app.models.sales import SalesOrder, SalesOrderItem
from app.models.vinamilk import VinamilkOrderSnapshot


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


def _make_user(username: str, dist_id: int | None):
    return SimpleNamespace(
        id=1,
        username=username,
        distributor_id=dist_id,
        roles=[SimpleNamespace(name="admin")],
    )


def test_unified_orders_merges_dms_and_sales_orders_with_tenant_isolation(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    dist2 = Distributor(code="NPP2", name="NPP 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()

    wh1 = Warehouse(distributor_id=dist1.id, code="KHO1", name="Kho 1", location="HN")
    cust1 = Customer(distributor_id=dist1.id, code="KH01", name="Cửa hàng 1", type="retail")
    dp1 = DistributorProduct(
        distributor_id=dist1.id,
        distributor_name=dist1.name,
        distributor_sku="SP01",
        distributor_product_name="Sữa 180ml",
        status="active",
    )
    db_session.add_all([wh1, cust1, dp1])
    db_session.commit()

    today = date.today()
    snap1 = VinamilkOrderSnapshot(
        remote_key="DMS-NPP1-1",
        order_number="DMS-001",
        customer_code="KH01",
        customer_name="Cửa hàng 1",
        product_code="SP01",
        product_name="Sữa 180ml",
        distributor_code="NPP1",
        sync_source="VINAMILK",
        order_created_date=today,
        synced_from=today,
        synced_to=today,
        raw_payload={"quantity": 10, "unit_price": 15000, "amount": 150000},
    )
    snap2_other_dist = VinamilkOrderSnapshot(
        remote_key="DMS-NPP2-1",
        order_number="DMS-NPP2-999",
        customer_code="KH99",
        customer_name="Cửa hàng NPP2",
        product_code="SP99",
        product_name="SP NPP2",
        distributor_code="NPP2",
        sync_source="KIOTVIET",
        order_created_date=today,
        synced_from=today,
        synced_to=today,
        raw_payload={"quantity": 5, "unit_price": 20000, "amount": 100000},
    )
    so1 = SalesOrder(
        distributor_id=dist1.id,
        warehouse_id=wh1.id,
        code="SO-MANUAL-001",
        customer_id=cust1.id,
        status="confirmed",
        subtotal=200000,
        discount=0,
        total=200000,
        created_at=datetime.utcnow(),
    )
    db_session.add_all([snap1, snap2_other_dist, so1])
    db_session.flush()
    db_session.add(
        SalesOrderItem(
            order_id=so1.id,
            product_id=dp1.id,
            quantity=20,
            price=10000,
            line_total=200000,
        )
    )
    db_session.commit()

    u1 = _make_user("u1", dist1.id)
    u2 = _make_user("u2", dist2.id)

    # NPP1 thấy cả 2 nguồn (1 DMS + 1 Manual), không thấy đơn NPP2
    list_u1 = list_unified_orders_endpoint(
        from_date=None, to_date=None, source_type=None, search=None, limit=50, distributor_id=None, db=db_session, current_user=u1
    )
    nums_u1 = {r["order_number"] for r in list_u1}
    assert nums_u1 == {"DMS-001", "SO-MANUAL-001"}

    # NPP2 chỉ thấy đơn của NPP2
    list_u2 = list_unified_orders_endpoint(
        from_date=None, to_date=None, source_type=None, search=None, limit=50, distributor_id=None, db=db_session, current_user=u2
    )
    assert {r["order_number"] for r in list_u2} == {"DMS-NPP2-999"}

    # Tra cứu 1 đơn thống nhất theo số đơn
    found = get_unified_order_endpoint(order_number="DMS-001", distributor_id=None, db=db_session, current_user=u1)
    assert found["source_type"] == "DMS_SYNC"
    assert found["total_qty"] == 10

    # NPP2 không tra cứu được đơn NPP1
    with pytest.raises(HTTPException) as exc:
        get_unified_order_endpoint(order_number="DMS-001", distributor_id=None, db=db_session, current_user=u2)
    assert exc.value.status_code == 404

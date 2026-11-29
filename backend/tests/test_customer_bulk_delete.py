from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.customer import Customer
from app.models.inventory import Warehouse
from app.models.multi_tenant_invoice import Distributor
from app.models.sales import SalesOrder
from app.api.v1.endpoints.customers import BulkDeleteCustomersPayload, bulk_delete_customers


def test_bulk_delete_customers_skips_with_orders_and_enforces_scope():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = SessionLocal()
    try:
        dist1 = Distributor(code="NPP-1", name="NPP 1", tax_code="0100000001")
        dist2 = Distributor(code="NPP-2", name="NPP 2", tax_code="0100000002")
        db.add_all([dist1, dist2])
        db.flush()

        c1 = Customer(code="KH-001", name="KH Xóa 1", type="RETAIL", distributor_id=dist1.id)
        c2 = Customer(code="KH-002", name="KH Xóa 2", type="RETAIL", distributor_id=dist1.id)
        c3 = Customer(code="KH-003", name="KH Có Đơn", type="RETAIL", distributor_id=dist1.id)
        c_other = Customer(code="KH-999", name="KH NPP Khác", type="RETAIL", distributor_id=dist2.id)
        db.add_all([c1, c2, c3, c_other])
        db.flush()

        wh = Warehouse(code="WH-01", name="Kho chính", location="Hà Nội")
        db.add(wh)
        db.flush()

        db.add(SalesOrder(code="SO-001", customer_id=c3.id, warehouse_id=wh.id))
        db.commit()

        user_dist1 = SimpleNamespace(
            id=10,
            username="npp1_admin",
            distributor_id=dist1.id,
            roles=[SimpleNamespace(name="admin")],
        )

        # Xóa 3 KH của NPP 1: 2 KH chưa có đơn bị xóa, 1 KH đã có đơn được bỏ qua
        res = bulk_delete_customers(
            payload=BulkDeleteCustomersPayload(customer_ids=[c1.id, c2.id, c3.id, c1.id]),
            db=db,
            current_user=user_dist1,
        )
        assert res["ok"] is True
        assert res["deleted"] == 2
        assert set(res["deleted_ids"]) == {c1.id, c2.id}
        assert len(res["skipped"]) == 1
        assert res["skipped"][0]["code"] == "KH-003"
        assert db.scalar(select(Customer).where(Customer.id == c1.id)) is None
        assert db.scalar(select(Customer).where(Customer.id == c2.id)) is None
        assert db.scalar(select(Customer).where(Customer.id == c3.id)) is not None

        # User thuộc NPP 1 không thể xóa KH thuộc NPP 2
        with pytest.raises(HTTPException) as exc_info:
            bulk_delete_customers(
                payload=BulkDeleteCustomersPayload(customer_ids=[c_other.id]),
                db=db,
                current_user=user_dist1,
            )
        assert exc_info.value.status_code == 403
        assert db.scalar(select(Customer).where(Customer.id == c_other.id)) is not None
    finally:
        db.close()
        engine.dispose()

from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.customer import Customer, Store
from app.models.multi_tenant_invoice import Distributor
from app.schemas.store import StoreCreate
from app.api.v1.endpoints.stores import (
    BulkDeleteStoresPayload,
    bulk_delete_stores,
    create_store,
    list_stores,
)
from app.api.v1.endpoints.customers import (
    BulkAssignStorePayload,
    bulk_assign_store,
)


def test_store_crud_multi_tenant_bulk_delete_and_customer_linking():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = SessionLocal()
    try:
        dist1 = Distributor(code="NPP-1", name="NPP 1", tax_code="0100000001")
        dist2 = Distributor(code="NPP-2", name="NPP 2", tax_code="0100000002")
        db.add_all([dist1, dist2])
        db.flush()

        user1 = SimpleNamespace(
            id=1, username="u1", distributor_id=dist1.id, roles=[SimpleNamespace(name="admin")]
        )
        user2 = SimpleNamespace(
            id=2, username="u2", distributor_id=dist2.id, roles=[SimpleNamespace(name="admin")]
        )

        # Tạo cửa hàng trong từng NPP
        st1 = create_store(
            StoreCreate(code="CH-001", name="Tạp Hóa A", route="Tuyến 1"),
            db=db,
            current_user=user1,
        )
        st2 = create_store(
            StoreCreate(code="CH-002", name="Tạp Hóa B", route="Tuyến 2"),
            db=db,
            current_user=user1,
        )
        st_other = create_store(
            StoreCreate(code="CH-001", name="Tạp Hóa NPP2", route="Tuyến 1"),
            db=db,
            current_user=user2,
        )
        assert st1.distributor_id == dist1.id
        assert st_other.distributor_id == dist2.id

        # Danh sách cửa hàng bị cô lập theo NPP
        list1 = list_stores(distributor_id=None, db=db, current_user=user1)
        assert {s.code for s in list1} == {"CH-001", "CH-002"}

        # Ghép nhiều mã KH vào 1 cửa hàng thực tế
        c1 = Customer(code="KH-101", name="KH 101", type="RETAIL", distributor_id=dist1.id)
        c2 = Customer(code="KH-102", name="KH 102", type="RETAIL", distributor_id=dist1.id)
        db.add_all([c1, c2])
        db.commit()

        link_res = bulk_assign_store(
            BulkAssignStorePayload(customer_ids=[c1.id, c2.id], store_id=st1.id),
            db=db,
            current_user=user1,
        )
        assert link_res["ok"] is True
        assert link_res["updated"] == 2
        assert link_res["store_id"] == st1.id

        # Kiểm tra customer_count trên Store
        refreshed = list_stores(distributor_id=None, db=db, current_user=user1)
        st1_loaded = next(s for s in refreshed if s.id == st1.id)
        assert st1_loaded.customer_count == 2

        # Không được ghép KH của NPP 1 sang cửa hàng của NPP 2
        with pytest.raises(HTTPException) as exc_cross:
            bulk_assign_store(
                BulkAssignStorePayload(customer_ids=[c1.id], store_id=st_other.id),
                db=db,
                current_user=user1,
            )
        assert exc_cross.value.status_code == 403

        # Gỡ ghép cửa hàng cho c2
        unlink_res = bulk_assign_store(
            BulkAssignStorePayload(customer_ids=[c2.id], store_id=None),
            db=db,
            current_user=user1,
        )
        assert unlink_res["updated"] == 1
        assert db.get(Customer, c2.id).store_id is None

        # Xóa hàng loạt cửa hàng (st1, st2) -> xóa sạch, không xóa KH
        del_res = bulk_delete_stores(
            BulkDeleteStoresPayload(store_ids=[st1.id, st2.id]),
            db=db,
            current_user=user1,
        )
        assert del_res["deleted"] == 2
        assert db.scalar(select(Store).where(Store.id == st1.id)) is None
        assert db.get(Customer, c1.id) is not None
    finally:
        db.close()
        engine.dispose()

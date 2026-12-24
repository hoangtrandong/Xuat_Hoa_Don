"""Wave 2 regression tests: Multi-Tenant isolation & Period Lock for DO, DeliveryRequest, DeliveryReturn, EmployeeBorrow."""
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.v1.endpoints.delivery_orders import (
    approve_variance_do,
    bulk_assign_employee_to_dos,
    bulk_cancel_draft_dos,
    merge_delivery_orders,
)
from app.api.v1.endpoints.delivery_requests import (
    close_delivery_trip_settlement,
    save_order_pod,
)
from app.api.v1.endpoints.delivery_returns import (
    cancel_delivery_return,
    create_delivery_return,
    receive_delivery_return,
)
from app.core.database import Base
from app.crud import employee_borrow as borrow_crud
from app.models.accounting_period import AccountingPeriod
from app.models.employee import Employee
from app.models.finance import DeliveryReturn
from app.models.inventory import DeliveryOrder, DeliveryRequest, Warehouse
from app.models.multi_tenant_invoice import Distributor
from app.models.product import DistributorProduct
from app.schemas.debt_ledger import (
    DeliveryReturnCancelRequest,
    DeliveryReturnCreate,
    DeliveryReturnReceiveRequest,
)
from app.schemas.delivery_order import (
    ApproveVarianceDORequest,
    BulkAssignEmployeeRequest,
    BulkCancelDraftDOsRequest,
    MergeDeliveryOrdersRequest,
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


def test_delivery_orders_cross_tenant_blocked(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    dist2 = Distributor(code="NPP2", name="NPP 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()

    do1 = DeliveryOrder(
        code="DO-NPP1-001",
        distributor_id=dist1.id,
        customer_code="KH1",
        customer_name="Cửa hàng 1",
        status="DRAFT",
    )
    do2 = DeliveryOrder(
        code="DO-NPP1-002",
        distributor_id=dist1.id,
        customer_code="KH1",
        customer_name="Cửa hàng 1",
        status="DRAFT",
    )
    db_session.add_all([do1, do2])
    db_session.commit()

    u2 = _make_user(2, "u2_admin", dist2.id, "admin")

    with pytest.raises(HTTPException) as exc1:
        merge_delivery_orders(
            payload=MergeDeliveryOrdersRequest(delivery_order_ids=[do1.id, do2.id]),
            current_user=u2,
            db=db_session,
        )
    assert exc1.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        approve_variance_do(
            do_id=do1.id,
            payload=ApproveVarianceDORequest(approve=True),
            current_user=u2,
            db=db_session,
        )
    assert exc2.value.status_code == 403

    with pytest.raises(HTTPException) as exc3:
        bulk_assign_employee_to_dos(
            payload=BulkAssignEmployeeRequest(delivery_order_ids=[do1.id], employee_id=1),
            current_user=u2,
            db=db_session,
        )
    assert exc3.value.status_code == 403

    with pytest.raises(HTTPException) as exc4:
        bulk_cancel_draft_dos(
            payload=BulkCancelDraftDOsRequest(delivery_order_ids=[do1.id]),
            current_user=u2,
            db=db_session,
        )
    assert exc4.value.status_code == 403


def test_delivery_request_settlement_and_pod_cross_tenant_blocked(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    dist2 = Distributor(code="NPP2", name="NPP 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()

    wh1 = Warehouse(distributor_id=dist1.id, code="KHO1", name="Kho 1", location="HN")
    db_session.add(wh1)
    db_session.commit()

    dr1 = DeliveryRequest(
        code="PXK-001",
        warehouse_id=wh1.id,
        distributor_id=dist1.id,
        status="COMPLETED",
    )
    db_session.add(dr1)
    db_session.commit()

    u2 = _make_user(2, "u2", dist2.id, "admin")

    with pytest.raises(HTTPException) as exc1:
        close_delivery_trip_settlement(request_id=dr1.id, payload={}, db=db_session, current_user=u2)
    assert exc1.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        save_order_pod(request_id=dr1.id, order_id=1, payload={}, db=db_session, current_user=u2)
    assert exc2.value.status_code == 403


def test_delivery_return_and_employee_borrow_respect_tenant_and_locked_period(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    dist2 = Distributor(code="NPP2", name="NPP 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()

    wh1 = Warehouse(distributor_id=dist1.id, code="KHO1", name="Kho 1", location="HN")
    now = datetime.utcnow()
    period = AccountingPeriod(
        distributor_id=dist1.id,
        year=now.year,
        month=now.month,
        is_locked=True,
        locked_by="admin",
        locked_at=now,
    )
    dp1 = DistributorProduct(
        distributor_id=dist1.id,
        distributor_name=dist1.name,
        distributor_sku="SP01",
        distributor_product_name="Sản phẩm 1",
        status="active",
    )
    db_session.add_all([wh1, period, dp1])
    db_session.commit()

    dr1 = DeliveryRequest(
        code="PXK-002",
        warehouse_id=wh1.id,
        distributor_id=dist1.id,
        status="COMPLETED",
    )
    db_session.add(dr1)
    db_session.commit()

    emp1 = Employee(
        code="NV01",
        name="Nhân viên 1",
        position="NVBH",
        phone="0900000001",
        email="nv01@test.local",
        distributor_id=dist1.id,
    )
    db_session.add(emp1)
    db_session.commit()

    ret1 = DeliveryReturn(
        code="PTH-001",
        distributor_id=dist1.id,
        delivery_request_id=dr1.id,
        employee_id=emp1.id,
        status="PENDING",
        amount=100000,
        created_at=now,
    )
    db_session.add(ret1)
    db_session.commit()

    u1 = _make_user(1, "u1", dist1.id, "admin")
    u2 = _make_user(2, "u2", dist2.id, "admin")

    # NPP2 không thể tạo phiếu trả gắn vào phiếu xuất của NPP1
    with pytest.raises(HTTPException) as exc_cross:
        create_delivery_return(
            payload=DeliveryReturnCreate(delivery_request_id=dr1.id, employee_id=emp1.id, amount=50000),
            current_user=u2,
            db=db_session,
        )
    assert exc_cross.value.status_code == 403

    # NPP1 bị chặn khi kỳ kế toán đang khóa
    with pytest.raises(HTTPException) as exc_recv:
        receive_delivery_return(
            return_id=ret1.id,
            payload=DeliveryReturnReceiveRequest(),
            current_user=u1,
            db=db_session,
        )
    assert exc_recv.value.status_code in (400, 403, 409, 423)

    with pytest.raises(HTTPException) as exc_cancel:
        cancel_delivery_return(
            return_id=ret1.id,
            payload=DeliveryReturnCancelRequest(reason="test"),
            current_user=u1,
            db=db_session,
        )
    assert exc_cancel.value.status_code in (400, 403, 409, 423)

    # Hàng mượn NV bị chặn khi kỳ kế toán đang khóa
    with pytest.raises(HTTPException) as exc_borrow:
        borrow_crud.create_posted_batch(
            db_session,
            import_hash="hash-locked-test",
            filename="test.xlsx",
            entries=[
                {
                    "product_id": dp1.id,
                    "external_employee_code": "NV01",
                    "quantity": -5,
                    "amount": -50000,
                }
            ],
            created_by="u1",
        )
    assert exc_borrow.value.status_code in (400, 403, 409, 423)

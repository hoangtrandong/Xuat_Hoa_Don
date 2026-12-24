"""Wave 3 regression tests: Multi-Tenant isolation & per-distributor Period Lock in sync.py."""
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.v1.endpoints.sync import (
    AllocationBulkDeleteRequest,
    AllocationUpdateRequest,
    FullOrderVarianceRequest,
    bulk_delete_order_allocations,
    full_order_variance_endpoint,
    undo_reconcile_replaced_order,
    update_order_allocation,
)
from app.core.database import Base
from app.models.accounting_period import AccountingPeriod
from app.models.customer import Company
from app.models.multi_tenant_invoice import Distributor
from app.models.vinamilk import VinamilkOrderSnapshot
from app.models.vinamilk_allocation import VinamilkOrderAllocation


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
        employee_id=None,
        roles=[SimpleNamespace(name=role_name)],
    )


def test_sync_allocations_and_variance_cross_tenant_blocked(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    dist2 = Distributor(code="NPP2", name="NPP 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()

    comp1 = Company(distributor_id=dist1.id, code="CTY1", name="Công ty 1", tax_code="0100000001")
    db_session.add(comp1)
    db_session.commit()

    today = date.today()
    snap1 = VinamilkOrderSnapshot(
        remote_key="KEY-NPP1-1",
        order_number="ORD-NPP1-001",
        customer_code="KH1",
        customer_name="KH 1",
        product_code="SP01",
        product_name="SP 1",
        distributor_code="NPP1",
        order_created_date=today,
        synced_from=today,
        synced_to=today,
        raw_payload={"quantity": 10},
    )
    db_session.add(snap1)
    db_session.commit()

    alloc1 = VinamilkOrderAllocation(
        snapshot_id=snap1.id,
        order_number=snap1.order_number,
        product_code="SP01",
        allocated_quantity=10,
        company_id=comp1.id,
        company_code=comp1.code,
        company_name=comp1.name,
    )
    db_session.add(alloc1)
    db_session.commit()

    u2 = _make_user(2, "u2", dist2.id, "admin")

    # 1. NPP2 không được sửa dòng cân đối của NPP1
    with pytest.raises(HTTPException) as exc1:
        update_order_allocation(
            allocation_id=alloc1.id,
            payload=AllocationUpdateRequest(allocated_quantity=5),
            db=db_session,
            current_user=u2,
        )
    assert exc1.value.status_code == 403

    # 2. NPP2 không được xóa dòng cân đối của NPP1 theo ID
    with pytest.raises(HTTPException) as exc2:
        bulk_delete_order_allocations(
            payload=AllocationBulkDeleteRequest(allocation_ids=[alloc1.id]),
            db=db_session,
            current_user=u2,
        )
    assert exc2.value.status_code == 403

    # 3. NPP2 gọi delete_all=True không được chạm vào dòng cân đối của NPP1
    res_del_all = bulk_delete_order_allocations(
        payload=AllocationBulkDeleteRequest(delete_all=True, from_date=today, to_date=today),
        db=db_session,
        current_user=u2,
    )
    assert res_del_all["deleted"] == 0
    assert db_session.scalar(select(VinamilkOrderAllocation).where(VinamilkOrderAllocation.id == alloc1.id)) is not None

    # 4. NPP2 không được ghi nhận âm/dương nguyên đơn của NPP1
    with pytest.raises(HTTPException) as exc4:
        full_order_variance_endpoint(
            payload=FullOrderVarianceRequest(source_order_number=snap1.order_number, mode="NEGATIVE"),
            db=db_session,
            current_user=u2,
        )
    assert exc4.value.status_code == 403


def test_sync_period_lock_blocks_locked_distributor_only(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    dist2 = Distributor(code="NPP2", name="NPP 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()

    now = datetime.utcnow()
    today = now.date()
    period1 = AccountingPeriod(
        distributor_id=dist1.id,
        year=today.year,
        month=today.month,
        is_locked=True,
        locked_by="admin",
        locked_at=now,
    )
    snap1 = VinamilkOrderSnapshot(
        remote_key="KEY-LOCK-1",
        order_number="ORD-LOCK-001",
        customer_code="KH1",
        customer_name="KH 1",
        product_code="SP01",
        product_name="SP 1",
        distributor_code="NPP1",
        order_created_date=today,
        synced_from=today,
        synced_to=today,
        raw_payload={"quantity": 10},
    )
    db_session.add_all([period1, snap1])
    db_session.commit()

    u1 = _make_user(1, "u1", dist1.id, "admin")

    with pytest.raises(HTTPException) as exc1:
        full_order_variance_endpoint(
            payload=FullOrderVarianceRequest(source_order_number=snap1.order_number, mode="NEGATIVE"),
            db=db_session,
            current_user=u1,
        )
    assert exc1.value.status_code in (400, 403, 409, 423)

    with pytest.raises(HTTPException) as exc2:
        undo_reconcile_replaced_order(
            new_order_number=snap1.order_number,
            db=db_session,
            current_user=u1,
        )
    assert exc2.value.status_code in (400, 403, 409, 423)

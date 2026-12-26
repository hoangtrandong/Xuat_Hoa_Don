from datetime import date, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models.customer import Customer, Store
from app.models.inventory import DeliveryOrder
from app.models.multi_tenant_invoice import Distributor
from app.models.product import DistributorProduct
from app.models.vinamilk import VinamilkOrderSnapshot
from app.services.delivery_order_service import (
    create_dos_from_orders,
    list_delivery_orders,
)


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = SessionLocal()
    try:
        dist = Distributor(code="NPP-TD", name="NPP Trung Dong")
        session.add(dist)
        session.flush()

        store = Store(code="CH01", name="Tap Hoa Minh Anh", distributor_id=dist.id)
        session.add(store)
        session.flush()

        cust = Customer(
            code="KH01",
            name="Tap Hoa Minh Anh",
            type="retail",
            store_id=store.id,
            distributor_id=dist.id,
        )
        dp = DistributorProduct(
            distributor_id=dist.id,
            distributor_sku="SP01",
            distributor_product_name="Sua Tuoi 1L",
            boxes_per_carton=12,
        )
        session.add_all([cust, dp])
        session.flush()

        session.add_all([
            VinamilkOrderSnapshot(
                remote_key="so-24",
                order_number="SO-24",
                distributor_code="NPP-TD",
                customer_code="KH01",
                customer_name="Tap Hoa Minh Anh",
                product_code="SP01",
                product_name="Sua Tuoi 1L",
                order_created_date=date(2026, 12, 24),
                synced_from=date(2026, 12, 24),
                synced_to=date(2026, 12, 24),
                raw_payload={"Số lượng": 12, "Giá trị": 120000},
            ),
            VinamilkOrderSnapshot(
                remote_key="so-26",
                order_number="SO-26",
                distributor_code="NPP-TD",
                customer_code="KH01",
                customer_name="Tap Hoa Minh Anh",
                product_code="SP01",
                product_name="Sua Tuoi 1L",
                order_created_date=date(2026, 12, 26),
                synced_from=date(2026, 12, 26),
                synced_to=date(2026, 12, 26),
                raw_payload={"Số lượng": 24, "Giá trị": 240000},
            ),
        ])
        session.commit()
        yield session, dist
    finally:
        session.close()


def test_create_do_sets_distributor_id_and_tenant_filter_finds_it(db_session):
    session, dist = db_session
    created = create_dos_from_orders(
        session,
        order_numbers=["SO-24"],
        auto_merge_by_store=False,
        created_by="admin",
    )
    assert len(created) == 1
    assert created[0].distributor_id == dist.id

    visible = list_delivery_orders(session, distributor_id=dist.id)
    assert [d.id for d in visible] == [created[0].id]


def test_list_do_yesterday_backlog_excludes_future_date_and_cancelled(db_session):
    session, dist = db_session
    created = create_dos_from_orders(
        session,
        order_numbers=["SO-24", "SO-26"],
        auto_merge_by_store=False,
        created_by="admin",
    )
    do_24, do_26 = created[0], created[1]
    # 2026-12-24 10:00 VN = 2026-12-24 03:00 UTC
    do_24.created_at = datetime(2026, 12, 24, 3, 0, 0)
    do_24.planned_date = date(2026, 12, 24)
    do_24.status = "DRAFT"

    # 2026-12-26 10:00 VN = 2026-12-26 03:00 UTC
    do_26.created_at = datetime(2026, 12, 26, 3, 0, 0)
    do_26.planned_date = date(2026, 12, 26)
    do_26.status = "DRAFT"

    cancelled_do = DeliveryOrder(
        code="DO-CANCELLED-25",
        distributor_id=dist.id,
        status="CANCELLED",
        planned_date=date(2026, 12, 25),
        created_at=datetime(2026, 12, 25, 3, 0, 0),
        updated_at=datetime(2026, 12, 25, 3, 0, 0),
    )
    session.add(cancelled_do)
    session.commit()

    # Lọc "Hôm qua" (25/12) theo created_at với include_backlog=True:
    # - Giữ DO tồn đọng ngày 24/12 (<= 25/12)
    # - Tuyệt đối không kéo DO ngày 26/12 (> 25/12)
    # - Không trả về DO đã hủy
    res_created = list_delivery_orders(
        session,
        date_from=date(2026, 12, 25),
        date_to=date(2026, 12, 25),
        date_field="created_at",
        include_backlog=True,
        distributor_id=dist.id,
    )
    assert [d.id for d in res_created] == [do_24.id]

    res_planned = list_delivery_orders(
        session,
        date_from=date(2026, 12, 25),
        date_to=date(2026, 12, 25),
        date_field="planned_date",
        include_backlog=True,
        distributor_id=dist.id,
    )
    assert [d.id for d in res_planned] == [do_24.id]

    res_strict = list_delivery_orders(
        session,
        date_from=date(2026, 12, 25),
        date_to=date(2026, 12, 25),
        date_field="created_at",
        include_backlog=False,
        distributor_id=dist.id,
    )
    assert res_strict == []


def test_upload_employees_assigns_distributor_id(db_session):
    from io import BytesIO
    from types import SimpleNamespace
    from fastapi import UploadFile
    from openpyxl import Workbook
    from app.api.v1.endpoints.employees import upload_employees
    from app.crud import employee as emp_crud
    from app.models.employee import Employee

    session, dist = db_session
    # Tạo sẵn 1 nhân viên legacy bị NULL distributor_id
    legacy_emp = Employee(
        code="NV001",
        name="Nhan Vien Cu",
        position="Nhân viên giao hàng",
        phone="0901111111",
        distributor_id=None,
    )
    session.add(legacy_emp)
    session.commit()

    wb = Workbook()
    ws = wb.active
    ws.append(["Mã nhân viên", "Họ và tên", "Vị trí", "Số điện thoại"])
    ws.append(["NV001", "Nhan Vien Cu Updated", "Nhân viên giao hàng", "0901111111"])
    ws.append(["NV002", "Nhan Vien Moi", "Nhân viên kinh doanh", "0902222222"])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    upload = UploadFile(filename="employees.xlsx", file=buf)
    user = SimpleNamespace(username="admin_td", distributor_id=dist.id, roles=[])

    res = upload_employees(file=upload, db=session, current_user=user)
    assert res["created"] == 1
    assert res["updated"] == 1

    visible = emp_crud.list_(session, distributor_id=dist.id)
    assert sorted(e.code for e in visible) == ["NV001", "NV002"]
    assert all(e.distributor_id == dist.id for e in visible)


def test_backfill_do_and_employee_distributors_repairs_null_records(db_session):
    from app.db.tenant_backfill import backfill_do_and_employee_distributors
    from app.models.employee import Employee

    session, dist = db_session
    # Thêm 1 NPP thứ 2 để chắc chắn fallback vẫn chọn đúng NPP Trung Đông (dist)
    dist2 = Distributor(code="NPP-KHAC", name="NPP Khac")
    session.add(dist2)
    session.flush()

    orphan_emp = Employee(
        code="NV-ORPHAN",
        name="Nhan Vien Legacy",
        position="Nhân viên giao hàng",
        phone="0903333333",
        distributor_id=None,
    )
    orphan_do = DeliveryOrder(
        code="DO-ORPHAN-24",
        distributor_id=None,
        status="DRAFT",
        planned_date=date(2026, 12, 24),
        created_at=datetime(2026, 12, 24, 3, 0, 0),
        updated_at=datetime(2026, 12, 24, 3, 0, 0),
    )
    session.add_all([orphan_emp, orphan_do])
    session.commit()

    fixed = backfill_do_and_employee_distributors(session.connection())
    session.commit()
    session.refresh(orphan_emp)
    session.refresh(orphan_do)

    assert fixed["employees"] == 1
    assert fixed["delivery_orders"] == 1
    assert orphan_emp.distributor_id == dist.id
    assert orphan_do.distributor_id == dist.id

    # Chạy lại lần 2 -> idempotent (0 thay đổi)
    fixed_again = backfill_do_and_employee_distributors(session.connection())
    assert fixed_again == {"employees": 0, "delivery_requests": 0, "delivery_orders": 0}


def test_list_do_by_order_date_finds_orders_synced_next_day(db_session):
    session, dist = db_session
    # Đơn SO-24 có order_created_date = 2026-12-24 nhưng mới được tạo DO vào ngày 2026-12-26
    created = create_dos_from_orders(
        session,
        order_numbers=["SO-24", "SO-26"],
        auto_merge_by_store=False,
        created_by="admin",
    )
    do_24, do_26 = created[0], created[1]
    # Cả 2 DO đều có created_at = 26/12/2026 11:15 VN (04:15 UTC)
    do_24.created_at = datetime(2026, 12, 26, 4, 15, 0)
    do_26.created_at = datetime(2026, 12, 26, 4, 15, 0)
    session.commit()

    # Lọc theo Ngày đơn hàng (order_date) = 24/12 phải tìm đúng do_24 (không kéo do_26)
    res_24 = list_delivery_orders(
        session,
        date_from=date(2026, 12, 24),
        date_to=date(2026, 12, 24),
        date_field="order_date",
        include_backlog=False,
        distributor_id=dist.id,
    )
    assert [d.id for d in res_24] == [do_24.id]
    assert do_24.planned_date == date(2026, 12, 24)

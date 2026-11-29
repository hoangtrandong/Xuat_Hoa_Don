from io import BytesIO
from fastapi import UploadFile
from openpyxl import Workbook
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models.inventory import InventoryLot, Warehouse, WarehouseLocation
from app.models.product import Product, ProductCategory, ProductUnit
from app.models.user import Role, User
from app.api.v1.endpoints.inventory import (
    bulk_delete_warehouse_locations,
    create_warehouse,
    create_warehouse_location,
    delete_warehouse_location,
    download_warehouse_locations_template,
    update_warehouse_location_status,
    upload_warehouse_locations,
)
from app.schemas.inventory import (
    BulkDeleteLocationsRequest,
    WarehouseCreate,
    WarehouseLocationCreate,
    WarehouseLocationStatusUpdate,
)


@pytest.fixture
def db_and_admin():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = Session(engine)
    role = Role(name="admin")
    admin = User(
        username="admin",
        email="admin@example.com",
        hashed_password="x",
        full_name="Super Admin",
        is_active=True,
        distributor_id=None,
        roles=[role],
    )
    session.add_all([role, admin])
    session.commit()
    try:
        yield session, admin
    finally:
        session.close()


def _make_excel_upload(rows: list[list[object]]) -> UploadFile:
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return UploadFile(filename="locations.xlsx", file=buf)


def test_warehouse_location_crud_upload_and_bulk_delete(db_and_admin):
    db, admin = db_and_admin

    # 1. Create warehouse
    wh = create_warehouse(
        WarehouseCreate(code="KHO-MAIN", name="Kho Trung Tâm", location="TP Vinh", manager="An"),
        db=db,
        current_user=admin,
    )
    assert wh.code == "KHO-MAIN"

    # 2. Download Excel template
    tpl = download_warehouse_locations_template()
    assert len(tpl.body) > 1000

    # 3. Create single location & edit code/name
    loc1 = create_warehouse_location(
        WarehouseLocationCreate(warehouse_id=wh.id, code="a-01-01", name="Khu A kệ 1"),
        db=db,
        current_user=admin,
    )
    assert loc1.code == "A-01-01"

    loc1_updated = update_warehouse_location_status(
        loc1.id,
        WarehouseLocationStatusUpdate(code="A-01-01A", name="Khu A kệ 1 tầng 1"),
        db=db,
        current_user=admin,
    )
    assert loc1_updated.code == "A-01-01A"
    assert loc1_updated.name == "Khu A kệ 1 tầng 1"

    # 4. Upload Excel multiple locations (1 update existing + 2 new)
    upload_file = _make_excel_upload([
        ["Mã vị trí", "Tên / Mô tả", "Trạng thái"],
        ["Bắt buộc. VD: A-01-01", "Hướng dẫn", "active"],
        ["A-01-01A", "Khu A cập nhật từ Excel", "active"],
        ["A-01-02", "Khu A kệ 1 tầng 2", "active"],
        ["B-01-01", "Khu B kệ 1 tầng 1", "inactive"],
    ])
    res = upload_warehouse_locations(warehouse_id=wh.id, file=upload_file, db=db, current_user=admin)
    assert res["created"] == 2
    assert res["updated"] == 1
    assert res["imported"] == 3

    all_locs = db.query(WarehouseLocation).filter(WarehouseLocation.warehouse_id == wh.id).all()
    by_code = {l.code: l for l in all_locs}
    assert by_code["A-01-01A"].name == "Khu A cập nhật từ Excel"
    assert by_code["A-01-02"].is_active is True
    assert by_code["B-01-01"].is_active is False

    # 5. Add stock to A-01-02 so it cannot be deleted
    cat = ProductCategory(code="SUA", name="Sữa")
    unit = ProductUnit(code="THUNG", name="Thùng")
    db.add_all([cat, unit])
    db.flush()
    prod = Product(sku="SP01", name="Sữa tươi", category_id=cat.id, unit_id=unit.id, base_price=100000)
    db.add(prod)
    db.flush()
    db.add(
        InventoryLot(
            warehouse_id=wh.id,
            location_id=by_code["A-01-02"].id,
            product_id=prod.id,
            lot_number="LOT1",
            quantity_on_hand=10,
        )
    )
    db.commit()

    # 6. Delete unused single location (B-01-01)
    del_res = delete_warehouse_location(by_code["B-01-01"].id, db=db, current_user=admin)
    assert del_res["ok"] is True

    # 7. Bulk delete remaining: A-01-01A deleted, A-01-02 skipped (has stock)
    bulk_res = bulk_delete_warehouse_locations(
        BulkDeleteLocationsRequest(location_ids=[by_code["A-01-01A"].id, by_code["A-01-02"].id]),
        db=db,
        current_user=admin,
    )
    assert bulk_res["deleted"] == 1
    assert len(bulk_res["skipped"]) == 1
    assert bulk_res["skipped"][0]["code"] == "A-01-02"

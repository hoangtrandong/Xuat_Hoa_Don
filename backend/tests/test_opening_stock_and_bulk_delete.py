"""Tests for opening stock Excel upload (by InvoiceProduct code) and bulk stock delete."""
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import UploadFile
from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.v1.endpoints.inventory import (
    bulk_delete_stock,
    download_opening_stock_template,
    upload_opening_stock,
)
from app.core.database import Base
from app.models.inventory import InventoryLot, InventoryTransaction, Warehouse
from app.models.multi_tenant_invoice import Distributor
from app.models.product import DistributorProduct, InvoiceProduct, Product, ProductCategory, ProductUnit
from app.schemas.inventory import BulkDeleteStockRequest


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


def test_opening_stock_template_upload_and_bulk_delete(db_session):
    wh = Warehouse(code="KHO1", name="Kho Chính", location="HN")
    ip1 = InvoiceProduct(code="01TD03", name="Sữa tươi 180ml", unit_name="Hộp", status="active")
    ip2 = InvoiceProduct(code="07KD12", name="Sữa chua ăn 100g", unit_name="Hộp", status="active")
    category = ProductCategory(code="DAIRY", name="Sữa")
    unit = ProductUnit(code="HOP", name="Hộp")
    db_session.add_all([wh, ip1, ip2, category, unit])
    db_session.commit()
    db_session.add_all([
        DistributorProduct(
            distributor_sku=ip1.code,
            distributor_product_name=ip1.name,
            boxes_per_carton=12,
            unit="Hộp",
            invoice_product_id=ip1.id,
            invoice_product_code=ip1.code,
            status="active",
        ),
        DistributorProduct(
            distributor_sku=ip2.code,
            distributor_product_name=ip2.name,
            boxes_per_carton=24,
            unit="Hộp",
            invoice_product_id=ip2.id,
            invoice_product_code=ip2.code,
            status="active",
        ),
    ])
    db_session.commit()

    user = SimpleNamespace(id=1, username="admin")

    # 1. Template download
    tpl_resp = download_opening_stock_template()
    wb_tpl = load_workbook(BytesIO(tpl_resp.body))
    headers = [c.value for c in wb_tpl.active[1]]
    assert "Mã SP XHĐ" in headers
    assert "Số lượng tồn đầu" in headers

    # 2. Upload tồn đầu kỳ using existing product master links
    wb = Workbook()
    ws = wb.active
    ws.append(["STT", "Mã SP XHĐ", "Tên sản phẩm", "Vị trí kho", "Số lô", "Hạn sử dụng", "Số lượng tồn đầu", "Ghi chú"])
    ws.append([1, "01TD03", "Sữa tươi 180ml", "A1-01", "LOT-01", "31/12/2026", 480, "Tồn đầu"])
    ws.append([2, "07KD12", "Sữa chua ăn 100g", "A1-02", "LOT-02", "15/01/2027", 240, "Tồn đầu"])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    res = upload_opening_stock(
        warehouse_id=wh.id,
        mode="ADD",
        file=UploadFile(filename="ton-dau-ky.xlsx", file=buf),
        db=db_session,
        current_user=user,
    )
    assert res["success"] is True
    assert res["imported_rows"] == 2
    assert res["total_quantity"] == 720
    assert set(res["created_locations"]) == {"A1-01", "A1-02"}

    lots = db_session.scalars(select(InventoryLot).where(InventoryLot.quantity_on_hand > 0)).all()
    assert len(lots) == 2
    assert sum(l.quantity_on_hand for l in lots) == 720

    # 3. Bulk delete tồn kho theo invoice_product_ids
    del_res = bulk_delete_stock(
        payload=BulkDeleteStockRequest(
            warehouse_id=wh.id,
            invoice_product_ids=[ip1.id, ip2.id],
        ),
        db=db_session,
        current_user=user,
    )
    assert del_res["success"] is True
    assert del_res["cleared_products"] == 2
    assert del_res["cleared_quantity"] == 720

    remaining_lots = db_session.scalars(select(InventoryLot).where(InventoryLot.quantity_on_hand > 0)).all()
    assert remaining_lots == []

    # Kiểm tra lịch sử thẻ kho ghi nhận cả OPENING và ADJUST (BULK_DELETE)
    txns = db_session.scalars(select(InventoryTransaction)).all()
    assert len([t for t in txns if t.type == "OPENING"]) == 2
    assert len([t for t in txns if t.ref_type == "BULK_DELETE"]) == 2


def test_opening_stock_rejects_unlinked_invoice_product_without_creating_master(db_session):
    wh = Warehouse(code="KHO2", name="Kho phụ", location="HN")
    ip = InvoiceProduct(code="XHD-UNLINKED", name="Sản phẩm chưa liên kết", unit_name="Hộp")
    db_session.add_all([wh, ip])
    db_session.commit()

    wb = Workbook()
    ws = wb.active
    ws.append(["Mã SP XHĐ", "Số lượng tồn đầu"])
    ws.append([ip.code, 10])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    with pytest.raises(HTTPException, match="chưa được liên kết"):
        upload_opening_stock(
            warehouse_id=wh.id,
            mode="ADD",
            file=UploadFile(filename="opening.xlsx", file=buf),
            db=db_session,
            current_user=SimpleNamespace(id=1, username="admin"),
        )

    assert db_session.query(Product).count() == 0
    assert db_session.query(InventoryLot).count() == 0


def test_opening_stock_rejects_invalid_mode_and_fractional_quantity(db_session):
    wh = Warehouse(code="KHO3", name="Kho phụ", location="HN")
    ip = InvoiceProduct(code="VALID", name="Sản phẩm hợp lệ", unit_name="Hộp")
    category = ProductCategory(code="CAT-VALID", name="Nhóm hợp lệ")
    unit = ProductUnit(code="UNIT-VALID", name="Hộp")
    db_session.add_all([wh, ip, category, unit])
    db_session.commit()
    product = DistributorProduct(
        distributor_sku=ip.code,
        distributor_product_name=ip.name,
        boxes_per_carton=12,
        unit="Hộp",
        invoice_product_id=ip.id,
        invoice_product_code=ip.code,
        status="active",
    )
    db_session.add(product)
    db_session.commit()
    user = SimpleNamespace(id=1, username="admin")

    with pytest.raises(HTTPException, match="Chế độ nhập phải là ADD hoặc REPLACE"):
        upload_opening_stock(
            warehouse_id=wh.id,
            mode="REPLCAE",
            file=UploadFile(filename="opening.xlsx", file=BytesIO()),
            db=db_session,
            current_user=user,
        )

    wb = Workbook()
    ws = wb.active
    ws.append(["Mã SP XHĐ", "Số lượng tồn đầu"])
    ws.append([ip.code, 10])
    ws.append(["MISSING", 1.5])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    with pytest.raises(HTTPException, match="Số lượng không hợp lệ"):
        upload_opening_stock(
            warehouse_id=wh.id,
            mode="ADD",
            file=UploadFile(filename="opening.xlsx", file=buf),
            db=db_session,
            current_user=user,
        )

    assert db_session.query(InventoryLot).count() == 0
    assert db_session.query(InventoryTransaction).count() == 0


def test_opening_stock_scopes_duplicate_invoice_code_by_active_distributor(db_session):
    dist1 = Distributor(code="NPP1", name="Nhà phân phối 1")
    dist2 = Distributor(code="NPP2", name="Nhà phân phối 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()
    wh = Warehouse(distributor_id=dist1.id, code="KHO4", name="Kho NPP1", location="HCM")
    wh2 = Warehouse(distributor_id=dist2.id, code="KHO4", name="Kho NPP2", location="HCM")
    db_session.add_all([wh, wh2])
    db_session.commit()

    ip1 = InvoiceProduct(distributor_id=dist1.id, code="900000173", name="SP 173 NPP1", unit_name="Hộp", status="active")
    ip2 = InvoiceProduct(distributor_id=dist2.id, code="900000173", name="SP 173 NPP2", unit_name="Hộp", status="active")
    db_session.add_all([ip1, ip2])
    db_session.commit()

    dp1 = DistributorProduct(
        distributor_id=dist1.id,
        distributor_name=dist1.name,
        distributor_sku="900000173",
        distributor_product_name="SP 173 NPP1",
        invoice_product_id=ip1.id,
        invoice_product_code=ip1.code,
        status="active",
    )
    dp2 = DistributorProduct(
        distributor_id=dist2.id,
        distributor_name=dist2.name,
        distributor_sku="900000173",
        distributor_product_name="SP 173 NPP2",
        invoice_product_id=ip2.id,
        invoice_product_code=ip2.code,
        status="active",
    )
    db_session.add_all([dp1, dp2])
    db_session.commit()

    def make_excel(qty: int) -> BytesIO:
        wb = Workbook()
        ws = wb.active
        ws.append(["Mã SP XHĐ", "Vị trí kho", "Số lô", "Hạn sử dụng", "Số lượng tồn đầu"])
        ws.append(["900000173", "A1", "LOT-1", "31/12/2026", qty])
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf

    super_admin = SimpleNamespace(
        id=1,
        username="superadmin",
        roles=[SimpleNamespace(name="super_admin")],
        distributor_id=None,
    )
    npp2_user = SimpleNamespace(
        id=2,
        username="user_npp2",
        roles=[SimpleNamespace(name="staff")],
        distributor_id=dist2.id,
    )

    # 1. Super Admin không chọn NPP trên kho chưa gán NPP -> vẫn báo trùng giữa nhiều NPP
    wh_shared = Warehouse(distributor_id=None, code="KHO-ALL", name="Kho chung", location="HCM")
    db_session.add(wh_shared)
    db_session.commit()
    with pytest.raises(HTTPException, match="bị trùng giữa nhiều nhà phân phối"):
        upload_opening_stock(
            warehouse_id=wh_shared.id,
            mode="ADD",
            distributor_id=None,
            file=UploadFile(filename="opening.xlsx", file=make_excel(10)),
            db=db_session,
            current_user=super_admin,
        )

    # 2. Super Admin chọn phạm vi NPP1 -> upload thành công cho sản phẩm của NPP1
    res1 = upload_opening_stock(
        warehouse_id=wh.id,
        mode="ADD",
        distributor_id=dist1.id,
        file=UploadFile(filename="opening.xlsx", file=make_excel(100)),
        db=db_session,
        current_user=super_admin,
    )
    assert res1["success"] is True
    assert res1["total_quantity"] == 100
    lots_dp1 = db_session.scalars(select(InventoryLot).where(InventoryLot.product_id == dp1.id)).all()
    assert sum(l.quantity_on_hand for l in lots_dp1) == 100

    # 3. User thuộc NPP2 (không cần truyền distributor_id) -> tự áp phạm vi NPP2 trên kho của NPP2
    res2 = upload_opening_stock(
        warehouse_id=wh2.id,
        mode="ADD",
        distributor_id=None,
        file=UploadFile(filename="opening.xlsx", file=make_excel(50)),
        db=db_session,
        current_user=npp2_user,
    )
    assert res2["success"] is True
    assert res2["total_quantity"] == 50
    lots_dp2 = db_session.scalars(select(InventoryLot).where(InventoryLot.product_id == dp2.id)).all()
    assert sum(l.quantity_on_hand for l in lots_dp2) == 50

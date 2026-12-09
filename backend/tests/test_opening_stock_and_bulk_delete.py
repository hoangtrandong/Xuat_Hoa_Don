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
from app.models.product import InvoiceProduct, Product, ProductCategory, ProductUnit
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
        Product(
            sku=ip1.code,
            name=ip1.name,
            category_id=category.id,
            unit_id=unit.id,
            boxes_per_carton=12,
            base_price=18000,
            invoice_product_id=ip1.id,
        ),
        Product(
            sku=ip2.code,
            name=ip2.name,
            category_id=category.id,
            unit_id=unit.id,
            boxes_per_carton=24,
            base_price=12000,
            invoice_product_id=ip2.id,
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
    product = Product(
        sku=ip.code,
        name=ip.name,
        category_id=category.id,
        unit_id=unit.id,
        boxes_per_carton=12,
        base_price=100,
        invoice_product_id=ip.id,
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

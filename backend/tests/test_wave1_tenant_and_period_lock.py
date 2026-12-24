"""Wave 1 regression tests: Multi-Tenant isolation (Warehouse, Inventory, SupplierDictionary, E-Invoice) & Period Lock."""
from datetime import datetime
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, UploadFile
from openpyxl import Workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.v1.endpoints.inventory import (
    bulk_delete_stock,
    create_warehouse,
    list_lots,
    list_warehouses,
    upload_opening_stock,
)
from app.api.v1.endpoints.multi_tenant_einvoice import delete_invoice_config
from app.api.v1.endpoints.supplier_dictionaries import (
    create_supplier_dictionary,
    delete_supplier_dictionary,
    list_supplier_dictionaries,
)
from app.core.database import Base
from app.models.accounting_period import AccountingPeriod
from app.models.inventory import Warehouse
from app.models.multi_tenant_invoice import Distributor, DistributorInvoiceConfig
from app.models.product import DistributorProduct, InvoiceProduct
from app.schemas.inventory import BulkDeleteStockRequest, WarehouseCreate
from app.schemas.supplier_dictionary import SupplierDictionaryCreate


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


def _make_user(user_id: int, username: str, dist_id: int | None, role_name: str = "staff"):
    return SimpleNamespace(
        id=user_id,
        username=username,
        distributor_id=dist_id,
        roles=[SimpleNamespace(name=role_name)],
    )


def test_warehouse_and_inventory_multi_tenant_isolation(db_session):
    dist1 = Distributor(code="NPP1", name="Nhà phân phối 1")
    dist2 = Distributor(code="NPP2", name="Nhà phân phối 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()

    super_admin = _make_user(1, "admin", None, "admin")
    u1 = _make_user(2, "user_npp1", dist1.id)
    u2 = _make_user(3, "user_npp2", dist2.id)

    # Cả 2 NPP đều có thể tạo mã kho KHO1 riêng
    wh1 = create_warehouse(
        payload=WarehouseCreate(code="KHO1", name="Kho NPP 1", distributor_id=dist1.id),
        db=db_session,
        current_user=super_admin,
    )
    wh2 = create_warehouse(
        payload=WarehouseCreate(code="KHO1", name="Kho NPP 2", distributor_id=dist2.id),
        db=db_session,
        current_user=super_admin,
    )
    assert wh1.distributor_id == dist1.id
    assert wh2.distributor_id == dist2.id

    # Mỗi NPP chỉ thấy kho của mình
    assert [w.id for w in list_warehouses(db=db_session, current_user=u1)] == [wh1.id]
    assert [w.id for w in list_warehouses(db=db_session, current_user=u2)] == [wh2.id]

    # NPP2 không thể xem lô hàng hoặc xóa tồn kho của NPP1
    with pytest.raises(HTTPException) as exc_lots:
        list_lots(warehouse_id=wh1.id, db=db_session, current_user=u2)
    assert exc_lots.value.status_code == 403

    with pytest.raises(HTTPException) as exc_del:
        bulk_delete_stock(
            payload=BulkDeleteStockRequest(warehouse_id=wh1.id, product_ids=[1]),
            db=db_session,
            current_user=u2,
        )
    assert exc_del.value.status_code == 403


def test_supplier_dictionary_per_distributor_isolation(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    dist2 = Distributor(code="NPP2", name="NPP 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()

    u1 = _make_user(2, "u1", dist1.id)
    u2 = _make_user(3, "u2", dist2.id)

    d1 = create_supplier_dictionary(
        payload=SupplierDictionaryCreate(standard_name="Vinamilk", short_code="VNM"),
        db=db_session,
        current_user=u1,
    )
    d2 = create_supplier_dictionary(
        payload=SupplierDictionaryCreate(standard_name="Vinamilk", short_code="VNM"),
        db=db_session,
        current_user=u2,
    )
    assert d1.distributor_id == dist1.id
    assert d2.distributor_id == dist2.id

    assert [x.id for x in list_supplier_dictionaries(db=db_session, current_user=u1)] == [d1.id]
    assert [x.id for x in list_supplier_dictionaries(db=db_session, current_user=u2)] == [d2.id]

    with pytest.raises(HTTPException) as exc:
        delete_supplier_dictionary(dict_id=d1.id, db=db_session, current_user=u2)
    assert exc.value.status_code == 403


def test_inventory_opening_and_bulk_delete_respect_locked_period(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    db_session.add(dist1)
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
    ip = InvoiceProduct(distributor_id=dist1.id, code="SP01", name="SP 01", unit_name="Hộp", status="active")
    db_session.add_all([wh1, period, ip])
    db_session.commit()

    dp = DistributorProduct(
        distributor_id=dist1.id,
        distributor_name=dist1.name,
        distributor_sku="SP01",
        distributor_product_name="SP 01",
        invoice_product_id=ip.id,
        invoice_product_code=ip.code,
        status="active",
    )
    db_session.add(dp)
    db_session.commit()

    u1 = _make_user(2, "u1", dist1.id)

    wb = Workbook()
    ws = wb.active
    ws.append(["Mã SP XHĐ", "Số lượng tồn đầu"])
    ws.append(["SP01", 10])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)

    with pytest.raises(HTTPException) as exc_open:
        upload_opening_stock(
            warehouse_id=wh1.id,
            mode="ADD",
            file=UploadFile(filename="opening.xlsx", file=buf),
            db=db_session,
            current_user=u1,
        )
    assert exc_open.value.status_code in (400, 403, 409, 423)

    with pytest.raises(HTTPException) as exc_del:
        bulk_delete_stock(
            payload=BulkDeleteStockRequest(warehouse_id=wh1.id, product_ids=[dp.id]),
            db=db_session,
            current_user=u1,
        )
    assert exc_del.value.status_code in (400, 403, 409, 423)


def test_einvoice_delete_config_blocks_cross_tenant_idor(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    dist2 = Distributor(code="NPP2", name="NPP 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()

    cfg = DistributorInvoiceConfig(
        distributor_id=dist1.id,
        config_name="Config NPP1",
        provider="INTRUST",
        status="active",
    )
    db_session.add(cfg)
    db_session.commit()

    u2 = _make_user(3, "u2", dist2.id)
    with pytest.raises(HTTPException) as exc:
        delete_invoice_config(config_id=cfg.id, db=db_session, current_user=u2)
    assert exc.value.status_code == 403

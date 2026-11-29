import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.auth import hash_password
from app.core.config import settings
from app.core.database import Base, get_db
from app.main import app
from app.models.inventory import InventoryLot, Warehouse, WarehouseLocation
from app.models.product import Product, ProductCategory, ProductUnit
from app.models.user import Permission, Role, User


@pytest.fixture
def warehouse_management_client(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "test-warehouse-management-key-32-chars")
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)

    inventory_read = Permission(code="inventory:read", description="Read inventory")
    inventory_write = Permission(code="inventory:write", description="Write inventory")
    admin_role = Role(name="admin", permissions=[inventory_read, inventory_write])
    staff_role = Role(name="staff", permissions=[inventory_read, inventory_write])
    admin = User(
        username="admin",
        email="admin@example.test",
        full_name="Administrator",
        hashed_password=hash_password("a-strong-password"),
        is_active=True,
        must_change_password=False,
        roles=[admin_role],
    )
    staff = User(
        username="warehouse-staff",
        email="warehouse-staff@example.test",
        full_name="Warehouse Staff",
        hashed_password=hash_password("a-strong-password"),
        is_active=True,
        must_change_password=False,
        roles=[staff_role],
    )
    db.add_all([admin, staff])
    db.commit()

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        with TestClient(app) as client:
            admin_login = client.post(
                "/api/v1/auth/login",
                json={"username": admin.username, "password": "a-strong-password"},
            )
            staff_login = client.post(
                "/api/v1/auth/login",
                json={"username": staff.username, "password": "a-strong-password"},
            )
            admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}
            staff_headers = {"Authorization": f"Bearer {staff_login.json()['access_token']}"}
            yield client, db, admin_headers, staff_headers
    finally:
        app.dependency_overrides.clear()
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_admin_can_create_warehouse_and_manage_layout_positions(warehouse_management_client):
    client, _, admin_headers, _ = warehouse_management_client

    warehouse_response = client.post(
        "/api/v1/inventory/warehouses/",
        json={
            "code": " kho-hcm ",
            "name": "Kho Hồ Chí Minh",
            "location": "Bình Tân",
            "manager": "Nguyễn Văn A",
        },
        headers=admin_headers,
    )
    assert warehouse_response.status_code == 201
    warehouse = warehouse_response.json()
    assert warehouse["code"] == "KHO-HCM"
    warehouse_list = client.get("/api/v1/inventory/warehouses/", headers=admin_headers)
    assert warehouse_list.status_code == 200
    assert any(item["id"] == warehouse["id"] for item in warehouse_list.json())

    duplicate_warehouse = client.post(
        "/api/v1/inventory/warehouses/",
        json={"code": "kho-hcm", "name": "Kho trùng"},
        headers=admin_headers,
    )
    assert duplicate_warehouse.status_code == 409

    location_response = client.post(
        "/api/v1/inventory/locations/",
        json={
            "warehouse_id": warehouse["id"],
            "code": "a-01-k-02",
            "name": "Khu A - Kệ 01 - Tầng 02",
        },
        headers=admin_headers,
    )
    assert location_response.status_code == 201
    location = location_response.json()
    assert location["code"] == "A-01-K-02"
    assert location["is_active"] is True
    location_list = client.get(
        f"/api/v1/inventory/locations/?warehouse_id={warehouse['id']}",
        headers=admin_headers,
    )
    assert location_list.status_code == 200
    assert any(item["id"] == location["id"] for item in location_list.json())

    duplicate_location = client.post(
        "/api/v1/inventory/locations/",
        json={"warehouse_id": warehouse["id"], "code": "A-01-K-02"},
        headers=admin_headers,
    )
    assert duplicate_location.status_code == 409

    deactivate_response = client.patch(
        f"/api/v1/inventory/locations/{location['id']}",
        json={"is_active": False},
        headers=admin_headers,
    )
    assert deactivate_response.status_code == 200
    assert deactivate_response.json()["is_active"] is False


def test_only_system_admin_can_manage_warehouses_and_locations(warehouse_management_client):
    client, db, _, staff_headers = warehouse_management_client
    warehouse = Warehouse(code="WH01", name="Kho chính", location="HN")
    db.add(warehouse)
    db.flush()
    location = WarehouseLocation(
        warehouse_id=warehouse.id,
        code="A-01",
        name="Kệ A01",
        is_active=True,
    )
    db.add(location)
    db.commit()

    create_warehouse_response = client.post(
        "/api/v1/inventory/warehouses/",
        json={"code": "WH02", "name": "Kho phụ"},
        headers=staff_headers,
    )
    update_location_response = client.patch(
        f"/api/v1/inventory/locations/{location.id}",
        json={"is_active": False},
        headers=staff_headers,
    )
    assert create_warehouse_response.status_code == 403
    assert update_location_response.status_code == 403


def test_location_with_stock_cannot_be_deactivated(warehouse_management_client):
    client, db, admin_headers, _ = warehouse_management_client
    warehouse = Warehouse(code="WH-STOCK", name="Kho có hàng", location="HN")
    category = ProductCategory(code="CAT01", name="Thực phẩm")
    unit = ProductUnit(code="EA", name="Cái")
    db.add_all([warehouse, category, unit])
    db.flush()
    location = WarehouseLocation(
        warehouse_id=warehouse.id,
        code="A-01",
        name="Kệ A01",
        is_active=True,
    )
    product = Product(
        sku="SKU-STOCK",
        name="Sản phẩm kiểm thử",
        category_id=category.id,
        unit_id=unit.id,
    )
    db.add_all([location, product])
    db.flush()
    db.add(
        InventoryLot(
            warehouse_id=warehouse.id,
            location_id=location.id,
            product_id=product.id,
            lot_number="LOT-01",
            quantity_on_hand=5,
            locked_quantity=0,
        )
    )
    db.commit()

    response = client.patch(
        f"/api/v1/inventory/locations/{location.id}",
        json={"is_active": False},
        headers=admin_headers,
    )
    assert response.status_code == 409
    assert "còn tồn kho" in response.json()["detail"]

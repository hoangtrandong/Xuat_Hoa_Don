"""Cross-tenant isolation & privilege-escalation regression tests for core modules."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.admin_bootstrap import RESOURCES
from app.core.auth import hash_password
from app.core.config import settings
from app.core.database import Base, get_db
from app.main import app
from app.models.accounting_period import AccountingPeriod
from app.models.customer import Customer, Store
from app.models.employee import Employee
from app.models.finance import BankReceipt, CashReceipt, DebtLedgerEntry, DebtTransfer
from app.models.inventory import DeliveryOrder, Vehicle, Warehouse
from app.models.multi_tenant_invoice import Distributor
from app.models.product import DistributorProduct
from app.models.sales import SalesOrder
from app.models.user import Permission, Role, User
from app.schemas.inventory import StockAdjust
from app.crud import inventory as inventory_crud


@pytest.fixture
def tenant_env(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "test-multi-tenant-isolation-secret-key-32+")
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)

    perms = []
    for res in RESOURCES:
        perms.append(Permission(code=f"{res}:read", description=f"Read {res}"))
        perms.append(Permission(code=f"{res}:write", description=f"Write {res}"))
    admin_role = Role(name="admin", permissions=perms)
    db.add(admin_role)
    db.flush()

    dist_a = Distributor(code="NPP-A", name="NPP Alpha", tax_code="0101111111")
    dist_b = Distributor(code="NPP-B", name="NPP Beta", tax_code="0102222222")
    db.add_all([dist_a, dist_b])
    db.flush()

    super_admin = User(
        username="admin",
        email="super@example.test",
        full_name="Super Admin",
        hashed_password=hash_password("strong-pass-1"),
        is_active=True,
        must_change_password=False,
        distributor_id=None,
        roles=[admin_role],
    )
    user_a = User(
        username="admin_a",
        email="admin_a@example.test",
        full_name="Admin NPP A",
        hashed_password=hash_password("strong-pass-a"),
        is_active=True,
        must_change_password=False,
        distributor_id=dist_a.id,
        roles=[admin_role],
    )
    user_b = User(
        username="admin_b",
        email="admin_b@example.test",
        full_name="Admin NPP B",
        hashed_password=hash_password("strong-pass-b"),
        is_active=True,
        must_change_password=False,
        distributor_id=dist_b.id,
        roles=[admin_role],
    )
    db.add_all([super_admin, user_a, user_b])
    db.flush()

    emp_a = Employee(
        distributor_id=dist_a.id, code="NVA01", name="NV Alpha", position="Sales", phone="0901111111"
    )
    emp_b = Employee(
        distributor_id=dist_b.id, code="NVB01", name="NV Beta", position="Sales", phone="0902222222"
    )
    store_a = Store(distributor_id=dist_a.id, code="STA01", name="Cua hang A")
    store_b = Store(distributor_id=dist_b.id, code="STB01", name="Cua hang B")
    wh_a = Warehouse(distributor_id=dist_a.id, code="WHA", name="Kho A", location="HN")
    wh_b = Warehouse(distributor_id=dist_b.id, code="WHB", name="Kho B", location="HCM")
    veh_a = Vehicle(distributor_id=dist_a.id, code="XEA", plate_number="29A-11111", name="Xe A")
    veh_b = Vehicle(distributor_id=dist_b.id, code="XEB", plate_number="51A-22222", name="Xe B")
    db.add_all([emp_a, emp_b, store_a, store_b, wh_a, wh_b, veh_a, veh_b])
    db.flush()

    cust_a = Customer(distributor_id=dist_a.id, code="KHA01", name="Khach A", type="RETAIL", store_id=store_a.id)
    cust_b = Customer(distributor_id=dist_b.id, code="KHB01", name="Khach B", type="RETAIL", store_id=store_b.id)
    prod_a = DistributorProduct(
        distributor_id=dist_a.id, distributor_sku="SKUA", distributor_product_name="Sua A", unit_price=10000
    )
    prod_b = DistributorProduct(
        distributor_id=dist_b.id, distributor_sku="SKUB", distributor_product_name="Sua B", unit_price=10000
    )
    db.add_all([cust_a, cust_b, prod_a, prod_b])
    db.flush()

    so_a = SalesOrder(
        distributor_id=dist_a.id, code="SO-A-01", customer_id=cust_a.id, warehouse_id=wh_a.id, total=100000
    )
    so_b = SalesOrder(
        distributor_id=dist_b.id, code="SO-B-01", customer_id=cust_b.id, warehouse_id=wh_b.id, total=200000
    )
    do_a = DeliveryOrder(distributor_id=dist_a.id, code="DO-A-01", store_id=store_a.id, total_amount=100000)
    do_b = DeliveryOrder(distributor_id=dist_b.id, code="DO-B-01", store_id=store_b.id, total_amount=200000)
    cr_a = CashReceipt(
        distributor_id=dist_a.id, code="CR-A-01", party_type="EMPLOYEE", party_id=emp_a.id, amount=50000
    )
    cr_b = CashReceipt(
        distributor_id=dist_b.id, code="CR-B-01", party_type="EMPLOYEE", party_id=emp_b.id, amount=60000
    )
    br_a = BankReceipt(
        distributor_id=dist_a.id, code="BR-A-01", store_id=store_a.id, amount=70000, unallocated_amount=70000
    )
    br_b = BankReceipt(
        distributor_id=dist_b.id, code="BR-B-01", store_id=store_b.id, amount=80000, unallocated_amount=80000
    )
    db.add_all([so_a, so_b, do_a, do_b, cr_a, cr_b, br_a, br_b])
    db.commit()

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as client:
        tok_a = client.post("/api/v1/auth/login", json={"username": "admin_a", "password": "strong-pass-a"}).json()["access_token"]
        tok_b = client.post("/api/v1/auth/login", json={"username": "admin_b", "password": "strong-pass-b"}).json()["access_token"]
        tok_super = client.post("/api/v1/auth/login", json={"username": "admin", "password": "strong-pass-1"}).json()["access_token"]
        yield {
            "client": client,
            "db": db,
            "hdr_a": {"Authorization": f"Bearer {tok_a}"},
            "hdr_b": {"Authorization": f"Bearer {tok_b}"},
            "hdr_super": {"Authorization": f"Bearer {tok_super}"},
            "dist_a": dist_a,
            "dist_b": dist_b,
            "super_admin": super_admin,
            "user_a": user_a,
            "user_b": user_b,
            "emp_a": emp_a,
            "emp_b": emp_b,
            "store_a": store_a,
            "store_b": store_b,
            "cust_a": cust_a,
            "cust_b": cust_b,
            "wh_a": wh_a,
            "wh_b": wh_b,
            "veh_a": veh_a,
            "veh_b": veh_b,
            "prod_a": prod_a,
            "prod_b": prod_b,
            "so_a": so_a,
            "so_b": so_b,
            "do_a": do_a,
            "do_b": do_b,
            "cr_a": cr_a,
            "cr_b": cr_b,
            "br_a": br_a,
            "br_b": br_b,
            "admin_role": admin_role,
        }
    app.dependency_overrides.clear()
    db.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_user_management_blocks_privilege_escalation_and_cross_tenant_access(tenant_env):
    client = tenant_env["client"]
    hdr_a = tenant_env["hdr_a"]
    dist_a = tenant_env["dist_a"]
    dist_b = tenant_env["dist_b"]

    # 1. NPP A only sees NPP A users (never NPP B or Super Admin)
    res = client.get("/api/v1/users/", headers=hdr_a)
    assert res.status_code == 200
    assert {u["username"] for u in res.json()} == {"admin_a"}

    # 2. NPP A creating a user with distributor_id=None gets forced to dist_a (no Super Admin escalation!)
    create_res = client.post(
        "/api/v1/users/",
        json={
            "username": "staff_a_new",
            "email": "staff_a_new@example.test",
            "full_name": "Staff A",
            "password": "strong-password-123",
            "role_ids": [tenant_env["admin_role"].id],
            "distributor_id": None,
        },
        headers=hdr_a,
    )
    assert create_res.status_code == 201
    assert create_res.json()["distributor_id"] == dist_a.id

    # 3. NPP A cannot create user for NPP B
    cross_create = client.post(
        "/api/v1/users/",
        json={
            "username": "evil_b",
            "email": "evil_b@example.test",
            "full_name": "Evil B",
            "password": "strong-password-123",
            "role_ids": [tenant_env["admin_role"].id],
            "distributor_id": dist_b.id,
        },
        headers=hdr_a,
    )
    assert cross_create.status_code == 403

    # 4. NPP A cannot patch Super Admin or NPP B user
    assert client.patch(
        f"/api/v1/users/{tenant_env['super_admin'].id}",
        json={"password": "hacked-password"},
        headers=hdr_a,
    ).status_code == 403
    assert client.patch(
        f"/api/v1/users/{tenant_env['user_b'].id}",
        json={"is_active": False},
        headers=hdr_a,
    ).status_code == 403

    # 5. NPP A cannot remove distributor_id from its own user to escalate to Super Admin
    assert client.patch(
        f"/api/v1/users/{create_res.json()['id']}",
        json={"distributor_id": None},
        headers=hdr_a,
    ).status_code == 403


def test_finance_and_debt_endpoints_isolated_per_tenant(tenant_env):
    client = tenant_env["client"]
    hdr_a = tenant_env["hdr_a"]

    # Employee debts & Store debts
    emp_debts = client.get("/api/v1/employee-debts", headers=hdr_a)
    assert emp_debts.status_code == 200
    assert [e["code"] for e in emp_debts.json()] == ["NVA01"]
    assert client.get(f"/api/v1/employee-debts/{tenant_env['emp_b'].id}/ledger", headers=hdr_a).status_code == 403

    store_debts = client.get("/api/v1/store-debts", headers=hdr_a)
    assert store_debts.status_code == 200
    assert [s["code"] for s in store_debts.json()] == ["STA01"]
    assert client.get(f"/api/v1/store-debts/{tenant_env['store_b'].id}/ledger", headers=hdr_a).status_code == 403

    # Cash receipts
    cr_list = client.get("/api/v1/cash-receipts", headers=hdr_a)
    assert cr_list.status_code == 200
    assert [r["code"] for r in cr_list.json()] == ["CR-A-01"]
    cr_cross = client.post(
        "/api/v1/cash-receipts",
        json={"party_type": "EMPLOYEE", "party_id": tenant_env["emp_b"].id, "amount": 10000},
        headers=hdr_a,
    )
    assert cr_cross.status_code == 400

    # Bank receipts
    br_list = client.get("/api/v1/bank-receipts", headers=hdr_a)
    assert br_list.status_code == 200
    assert [r["code"] for r in br_list.json()] == ["BR-A-01"]
    assert client.get(f"/api/v1/bank-receipts/{tenant_env['br_b'].id}", headers=hdr_a).status_code == 403


def test_sales_employees_vehicles_and_delivery_orders_isolated_per_tenant(tenant_env):
    client = tenant_env["client"]
    hdr_a = tenant_env["hdr_a"]

    # Employees
    emps = client.get("/api/v1/employees/", headers=hdr_a)
    assert emps.status_code == 200
    assert [e["code"] for e in emps.json()] == ["NVA01"]
    assert client.get(f"/api/v1/employees/{tenant_env['emp_b'].id}", headers=hdr_a).status_code == 403

    # Vehicles
    vehs = client.get("/api/v1/vehicles", headers=hdr_a)
    assert vehs.status_code == 200
    assert [v["code"] for v in vehs.json()] == ["XEA"]
    assert client.delete(f"/api/v1/vehicles/{tenant_env['veh_b'].id}", headers=hdr_a).status_code == 403

    # Sales orders
    orders = client.get("/api/v1/sales-orders/", headers=hdr_a)
    assert orders.status_code == 200
    assert [o["code"] for o in orders.json()] == ["SO-A-01"]
    assert client.get(f"/api/v1/sales-orders/{tenant_env['so_b'].id}", headers=hdr_a).status_code == 403

    # Delivery orders
    dos = client.get("/api/v1/delivery-orders", headers=hdr_a)
    assert dos.status_code == 200
    assert [d["code"] for d in dos.json()] == ["DO-A-01"]
    assert client.patch(
        f"/api/v1/delivery-orders/{tenant_env['do_b'].id}/status",
        json={"status": "CANCELLED"},
        headers=hdr_a,
    ).status_code == 403


def test_period_lock_is_isolated_per_distributor(tenant_env):
    db = tenant_env["db"]
    dist_a = tenant_env["dist_a"]
    now = datetime.utcnow()

    # Lock current month ONLY for NPP A
    db.add(
        AccountingPeriod(
            distributor_id=dist_a.id,
            company_id=None,
            year=now.year,
            month=now.month,
            is_locked=True,
            locked_by="admin",
        )
    )
    db.commit()

    # Adjusting stock in NPP A's warehouse MUST be blocked (423)
    with pytest.raises(Exception) as exc_a:
        inventory_crud.adjust_stock(
            db,
            StockAdjust(
                warehouse_id=tenant_env["wh_a"].id,
                product_id=tenant_env["prod_a"].id,
                type="IN",
                quantity=10,
            ),
            created_by="admin_a",
        )
    assert getattr(exc_a.value, "status_code", None) == 423

    # Adjusting stock in NPP B's warehouse MUST SUCCEED (not blocked by NPP A's lock!)
    txn_b = inventory_crud.adjust_stock(
        db,
        StockAdjust(
            warehouse_id=tenant_env["wh_b"].id,
            product_id=tenant_env["prod_b"].id,
            type="IN",
            quantity=10,
        ),
        created_by="admin_b",
    )
    assert txn_b.quantity == 10


def test_delivery_requests_isolated_per_tenant(tenant_env):
    from app.models.inventory import DeliveryRequest

    db = tenant_env["db"]
    client = tenant_env["client"]
    hdr_a = tenant_env["hdr_a"]

    dr_a = DeliveryRequest(
        distributor_id=tenant_env["dist_a"].id,
        code="DR-A-01",
        warehouse_id=tenant_env["wh_a"].id,
        status="DRAFT",
    )
    dr_b = DeliveryRequest(
        distributor_id=tenant_env["dist_b"].id,
        code="DR-B-01",
        warehouse_id=tenant_env["wh_b"].id,
        status="DRAFT",
    )
    db.add_all([dr_a, dr_b])
    db.commit()

    res = client.get("/api/v1/delivery-requests/", headers=hdr_a)
    assert res.status_code == 200
    assert [r["code"] for r in res.json()] == ["DR-A-01"]

    assert client.get(f"/api/v1/delivery-requests/{dr_b.id}", headers=hdr_a).status_code == 403
    assert client.delete(f"/api/v1/delivery-requests/{dr_b.id}", headers=hdr_a).status_code == 403


def test_sync_orders_and_bulk_delete_isolated_per_tenant(tenant_env):
    from datetime import date
    from app.models.vinamilk import VinamilkOrderSnapshot

    db = tenant_env["db"]
    client = tenant_env["client"]
    hdr_a = tenant_env["hdr_a"]
    today = date.today()

    snap_a = VinamilkOrderSnapshot(
        remote_key="K-A-1",
        order_number="ORD-A-001",
        customer_code="KHA01",
        customer_name="Khach A",
        product_code="SKUA",
        product_name="Sua A",
        distributor_code="NPP-A",
        order_created_date=today,
        synced_from=today,
        synced_to=today,
        raw_payload={"orderNumber": "ORD-A-001"},
    )
    snap_b = VinamilkOrderSnapshot(
        remote_key="K-B-1",
        order_number="ORD-B-001",
        customer_code="KHB01",
        customer_name="Khach B",
        product_code="SKUB",
        product_name="Sua B",
        distributor_code="NPP-B",
        order_created_date=today,
        synced_from=today,
        synced_to=today,
        raw_payload={"orderNumber": "ORD-B-001"},
    )
    db.add_all([snap_a, snap_b])
    db.commit()

    # NPP A cannot request NPP B orders via query param
    cross_q = client.get(
        f"/api/v1/sync/vinamilk-orders?from_date={today}&to_date={today}&distributor_code=NPP-B",
        headers=hdr_a,
    )
    assert cross_q.status_code == 403

    # Order options only return NPP A orders
    opts = client.get("/api/v1/sync/vinamilk-orders/order-options", headers=hdr_a)
    assert opts.status_code == 200
    assert opts.json()["order_numbers"] == ["ORD-A-001"]

    # NPP A cannot bulk-delete NPP B's order
    del_res = client.post(
        "/api/v1/sync/vinamilk-orders/bulk-delete",
        json={"orders": [{"order_number": "ORD-B-001"}]},
        headers=hdr_a,
    )
    assert del_res.status_code == 403

    # NPP A cannot access NPP B's partial delivery context or credit-approve NPP B's order
    assert client.get(
        "/api/v1/sync/vinamilk-orders/ORD-B-001/partial-delivery-context",
        headers=hdr_a,
    ).status_code == 403
    assert client.post(
        "/api/v1/sync/vinamilk-orders/ORD-B-001/credit-approve",
        json={"decision": "APPROVE"},
        headers=hdr_a,
    ).status_code == 403

    # Credit approvals list only shows NPP A pending orders
    snap_a.credit_approval_status = "PENDING_APPROVAL"
    snap_b.credit_approval_status = "PENDING_APPROVAL"
    db.commit()
    cred_res = client.get("/api/v1/sync/vinamilk-orders/credit-approvals", headers=hdr_a)
    assert cred_res.status_code == 200
    assert [r["order_number"] for r in cred_res.json()] == ["ORD-A-001"]

    # Sales summary only aggregates NPP A snapshots
    snap_a.warehouse_updated = True
    snap_b.warehouse_updated = True
    snap_a.raw_payload = {"Số lượng": 5, "Giá trị": 50000}
    snap_b.raw_payload = {"Số lượng": 99, "Giá trị": 990000}
    db.commit()
    sum_res = client.get(
        f"/api/v1/sync/vinamilk-orders/summary?from_date={today}&to_date={today}&group_by=product",
        headers=hdr_a,
    )
    assert sum_res.status_code == 200
    assert sum_res.json()["totals"]["sold_qty"] == 5.0
    assert sum_res.json()["totals"]["sold_value"] == 50000.0


def test_document_sequence_partitioned_per_distributor(tenant_env):
    from app.core.sequence import next_document_code

    db = tenant_env["db"]
    dist_a = tenant_env["dist_a"]
    dist_b = tenant_env["dist_b"]

    code_a1 = next_document_code(db, "SO", distributor_id=dist_a.id)
    code_a2 = next_document_code(db, "SO", distributor_id=dist_a.id)
    code_b1 = next_document_code(db, "SO", distributor_id=dist_b.id)

    assert code_a1.startswith(f"SO-D{dist_a.id}-") and code_a1.endswith("-0001")
    assert code_a2.startswith(f"SO-D{dist_a.id}-") and code_a2.endswith("-0002")
    assert code_b1.startswith(f"SO-D{dist_b.id}-") and code_b1.endswith("-0001")

"""Tests for Vietnam (UTC+7) business date conversion & Period Lock enforcement."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.core.timezone import VN_TZ, to_vn_date, vn_today
from app.crud import bank_receipt as bank_crud
from app.crud import debt_ledger as debt_crud
from app.crud import finance as finance_crud
from app.crud import inventory as inventory_crud
from app.crud import sales as sales_crud
from app.models.accounting_period import AccountingPeriod
from app.models.customer import Customer, Store
from app.models.employee import Employee
from app.models.inventory import InventoryLot, Warehouse, WarehouseLocation
from app.models.multi_tenant_invoice import Distributor
from app.models.product import DistributorProduct
from app.schemas.bank_receipt import BankReceiptCreate
from app.schemas.finance import PaymentCreate
from app.schemas.inventory import StockAdjust
from app.schemas.sales import SalesOrderCreate, SalesOrderItemCreate
from app.services.accounting_period_service import ensure_period_not_locked


@pytest.fixture
def period_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)

    dist_a = Distributor(code="NPP-A", name="NPP Alpha", tax_code="0101111111")
    dist_b = Distributor(code="NPP-B", name="NPP Beta", tax_code="0102222222")
    db.add_all([dist_a, dist_b])
    db.flush()

    emp_a = Employee(distributor_id=dist_a.id, code="NVA", name="NV A", position="Sales", phone="0901111111")
    store_a = Store(distributor_id=dist_a.id, code="STA", name="CH A")
    store_b = Store(distributor_id=dist_b.id, code="STB", name="CH B")
    wh_a = Warehouse(distributor_id=dist_a.id, code="WHA", name="Kho A", location="HN")
    db.add_all([emp_a, store_a, store_b, wh_a])
    db.flush()

    cust_a = Customer(distributor_id=dist_a.id, code="KHA", name="Khach A", type="RETAIL", store_id=store_a.id)
    prod_a = DistributorProduct(
        distributor_id=dist_a.id, distributor_sku="SKUA", distributor_product_name="Sua A", unit_price=10000
    )
    db.add_all([cust_a, prod_a])
    db.commit()

    yield {
        "db": db,
        "dist_a": dist_a,
        "dist_b": dist_b,
        "emp_a": emp_a,
        "store_a": store_a,
        "store_b": store_b,
        "wh_a": wh_a,
        "cust_a": cust_a,
        "prod_a": prod_a,
    }
    db.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_to_vn_date_midnight_boundary_converts_utc_to_vietnam_date():
    # 2026-09-30 18:30:00 UTC == 2026-10-01 01:30:00+07:00 (VN)
    naive_utc_early_vn_morning = datetime(2026, 9, 30, 18, 30, 0)
    aware_utc_early_vn_morning = datetime(2026, 9, 30, 18, 30, 0, tzinfo=timezone.utc)
    aware_vn = datetime(2026, 10, 1, 1, 30, 0, tzinfo=VN_TZ)

    assert to_vn_date(naive_utc_early_vn_morning) == date(2026, 10, 1)
    assert to_vn_date(aware_utc_early_vn_morning) == date(2026, 10, 1)
    assert to_vn_date(aware_vn) == date(2026, 10, 1)
    assert to_vn_date("2026-09-30T18:30:00Z") == date(2026, 10, 1)
    assert to_vn_date("01/10/2026") == date(2026, 10, 1)


def test_period_lock_respects_vn_timezone_boundary(period_db):
    db = period_db["db"]
    dist_a = period_db["dist_a"]

    # Lock September 2026 for NPP A (October 2026 is OPEN)
    db.add(AccountingPeriod(distributor_id=dist_a.id, year=2026, month=9, is_locked=True, locked_by="admin"))
    db.commit()

    # 2026-09-30 18:30:00 UTC is 01:30 AM Oct 1st VN -> MUST NOT be blocked by September lock
    ensure_period_not_locked(
        db,
        datetime(2026, 9, 30, 18, 30, 0),
        distributor_id=dist_a.id,
        action_label="test Oct 1 VN morning",
    )

    # 2026-09-30 16:59:59 UTC is 23:59:59 Sep 30 VN -> MUST be blocked by September lock (423)
    with pytest.raises(HTTPException) as exc:
        ensure_period_not_locked(
            db,
            datetime(2026, 9, 30, 16, 59, 59),
            distributor_id=dist_a.id,
            action_label="test Sep 30 VN night",
        )
    assert exc.value.status_code == 423


def test_backdated_bank_receipt_and_inventory_blocked_by_locked_month(period_db):
    db = period_db["db"]
    dist_a = period_db["dist_a"]
    dist_b = period_db["dist_b"]

    # Lock August 2026 ONLY for NPP A
    db.add(AccountingPeriod(distributor_id=dist_a.id, year=2026, month=8, is_locked=True, locked_by="admin"))
    db.commit()

    # 1. Backdated BankReceipt into Aug 2026 for NPP A -> 423 LOCKED
    with pytest.raises(HTTPException) as exc_br:
        bank_crud.create_bank_receipt(
            db,
            BankReceiptCreate(
                store_id=period_db["store_a"].id,
                amount=100000,
                transaction_date=datetime(2026, 8, 15, 10, 0, 0),
                ref_number="REF-AUG-A",
            ),
            created_by="admin_a",
            distributor_id=dist_a.id,
        )
    assert exc_br.value.status_code == 423

    # 2. Same Aug 2026 BankReceipt for NPP B -> ALLOWED
    br_b = bank_crud.create_bank_receipt(
        db,
        BankReceiptCreate(
            store_id=period_db["store_b"].id,
            amount=100000,
            transaction_date=datetime(2026, 8, 15, 10, 0, 0),
            ref_number="REF-AUG-B",
        ),
        created_by="admin_b",
        distributor_id=dist_b.id,
    )
    assert br_b.id is not None

    # 3. Backdated Inventory adjustment into Aug 2026 for NPP A -> 423 LOCKED
    with pytest.raises(HTTPException) as exc_inv:
        inventory_crud.adjust_stock(
            db,
            StockAdjust(
                warehouse_id=period_db["wh_a"].id,
                product_id=period_db["prod_a"].id,
                type="IN",
                quantity=5,
                document_date=datetime(2026, 8, 20, 9, 0, 0),
            ),
            created_by="admin_a",
        )
    assert exc_inv.value.status_code == 423


def test_inventory_additions_keep_different_expiry_dates_in_separate_lots(period_db):
    db = period_db["db"]
    warehouse = period_db["wh_a"]
    product = period_db["prod_a"]
    location = WarehouseLocation(warehouse_id=warehouse.id, code="A-01", is_active=True)
    db.add(location)
    db.flush()
    expiry_a = datetime(2027, 1, 31)
    expiry_b = datetime(2027, 2, 28)

    first = inventory_crud.adjust_stock(
        db,
        StockAdjust(
            warehouse_id=warehouse.id,
            product_id=product.id,
            type="IN",
            quantity=10,
            location_id=location.id,
            expiry_date=expiry_a,
        ),
    )
    second = inventory_crud.adjust_stock(
        db,
        StockAdjust(
            warehouse_id=warehouse.id,
            product_id=product.id,
            type="IN",
            quantity=7,
            location_id=location.id,
            expiry_date=expiry_b,
        ),
    )
    same_expiry = inventory_crud.adjust_stock(
        db,
        StockAdjust(
            warehouse_id=warehouse.id,
            product_id=product.id,
            type="IN",
            quantity=3,
            location_id=location.id,
            expiry_date=expiry_a,
        ),
    )

    lots = db.scalars(
        select(InventoryLot)
        .where(InventoryLot.product_id == product.id)
        .order_by(InventoryLot.expiry_date)
    ).all()
    assert first.lot_id == same_expiry.lot_id
    assert second.lot_id != first.lot_id
    assert [(lot.expiry_date, lot.quantity_on_hand) for lot in lots] == [
        (expiry_a, 13),
        (expiry_b, 7),
    ]


def test_current_month_lock_blocks_cash_receipt_payment_and_sales_order(period_db):
    db = period_db["db"]
    dist_a = period_db["dist_a"]
    today = vn_today()

    db.add(
        AccountingPeriod(
            distributor_id=dist_a.id,
            year=today.year,
            month=today.month,
            is_locked=True,
            locked_by="admin",
        )
    )
    db.commit()

    # Cash receipt blocked
    with pytest.raises(HTTPException) as exc_cr:
        debt_crud.create_cash_receipt(
            db,
            party_type="STORE",
            party_id=period_db["store_a"].id,
            amount=50000,
            created_by="admin_a",
            distributor_id=dist_a.id,
        )
    assert exc_cr.value.status_code == 423

    # Payment blocked
    with pytest.raises(HTTPException) as exc_pay:
        finance_crud.create_payment(
            db,
            PaymentCreate(customer_id=period_db["cust_a"].id, amount=50000, method="CASH"),
            distributor_id=dist_a.id,
        )
    assert exc_pay.value.status_code == 423

    # Sales order blocked
    with pytest.raises(HTTPException) as exc_so:
        sales_crud.create(
            db,
            SalesOrderCreate(
                customer_id=period_db["cust_a"].id,
                warehouse_id=period_db["wh_a"].id,
                items=[SalesOrderItemCreate(product_id=period_db["prod_a"].id, quantity=2, price=10000)],
            ),
            distributor_id=dist_a.id,
        )
    assert exc_so.value.status_code == 423

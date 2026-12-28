from datetime import date, datetime, timedelta
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.customer import Store
from app.models.employee import Employee
from app.models.inventory import DeliveryOrder, DeliveryOrderItem, Warehouse
from app.models.product import DistributorProduct, Product, ProductCategory, ProductUnit
from app.services.delivery_order_service import (
    approve_variance_do,
    create_positive_advance_do,
    dispatch_dos_to_delivery_request,
    get_stock_variance_summary,
    list_do_items_by_order_number,
    offset_positive_advance_do,
    release_negative_hold_do,
    report_negative_hold_by_order,
    split_delivery_order,
)


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    try:
        cat = ProductCategory(code="CAT1", name="Sua")
        unit = ProductUnit(code="THUNG", name="Thung")
        session.add_all([cat, unit])
        session.flush()
        emp = Employee(code="NV01", name="Nguyen Van A", position="NVBH", phone="0901234567", email="nv01@test.local")
        wh = Warehouse(code="WH-MAIN", name="Kho Chinh", location="HCM", manager="Admin")
        store = Store(code="CH01", name="Cua Hang 01", address="123 Le Loi")
        prod = Product(sku="SP01", name="Sua Tuoi 1L", category_id=cat.id, unit_id=unit.id, base_price=100000)
        session.add_all([emp, wh, store, prod, DistributorProduct(distributor_sku="SP01", distributor_product_name="Sua Tuoi 1L", boxes_per_carton=1, unit="HOP", unit_price=100000, status="active")])
        session.flush()

        do_orig = DeliveryOrder(
            code="DO-TEST-001",
            is_master=False,
            store_id=store.id,
            customer_code=store.code,
            customer_name=store.name,
            employee_id=emp.id,
            employee_code=emp.code,
            employee_name=emp.name,
            status="DRAFT",
            variance_type="NORMAL",
            approval_status="APPROVED",
            total_qty=100,
            total_amount=10000000.0,
            planned_date=date.today(),
        )
        session.add(do_orig)
        session.flush()
        session.add(
            DeliveryOrderItem(
                delivery_order_id=do_orig.id,
                source_order_number="SO-100",
                product_id=prod.id,
                sku=prod.sku,
                product_name=prod.name,
                quantity=100,
                unit_price=100000.0,
                amount=10000000.0,
            )
        )
        session.commit()
        yield session, {"emp": emp, "wh": wh, "store": store, "prod": prod, "do_orig": do_orig}
    finally:
        session.close()


def test_split_negative_hold_blocks_dispatch_until_released(db_session):
    session, ctx = db_session
    do_orig = ctx["do_orig"]
    item_id = do_orig.items[0].id

    # 1. NVBH tách 40 thùng sang Âm kho (NEGATIVE_HOLD), giữ lại 60 thùng giao ngay
    orig_after, neg_do = split_delivery_order(
        session,
        do_id=do_orig.id,
        split_items=[{"item_id": item_id, "move_qty": 40}],
        variance_type="NEGATIVE_HOLD",
        performed_by="nv01",
    )
    assert orig_after.total_qty == 60
    assert orig_after.variance_type == "NORMAL"
    assert neg_do.total_qty == 40
    assert neg_do.variance_type == "NEGATIVE_HOLD"
    assert neg_do.employee_id == ctx["emp"].id

    # 2. Không được phép đẩy DO Âm kho xuống kho xuất hàng
    with pytest.raises(ValueError, match="Âm kho"):
        dispatch_dos_to_delivery_request(
            session,
            delivery_order_ids=[neg_do.id],
            warehouse_id=ctx["wh"].id,
            employee_id=ctx["emp"].id,
            submit_to_warehouse=False,
        )

    # 3. Kiểm tra Sổ Âm/Dương kho ghi nhận -40 cho NV01
    summary = get_stock_variance_summary(session, employee_id=ctx["emp"].id)
    assert summary["total_negative_hold_dos"] == 1
    assert summary["total_negative_hold_qty"] == 40
    assert summary["employees"][0]["net_variance_qty"] == -40

    # 4. Mở giao Âm kho -> chuyển về NORMAL, Sổ Âm/Dương kho về 0
    released = release_negative_hold_do(session, neg_do.id, performed_by="admin")
    assert released.variance_type == "NORMAL"
    summary_after = get_stock_variance_summary(session, employee_id=ctx["emp"].id)
    assert summary_after["total_negative_hold_dos"] == 0


def test_positive_advance_approval_and_offset_flow(db_session):
    session, ctx = db_session

    # 1. NVBH tạo Lệnh Xuất Dương kho (+40 thùng) -> PENDING_APPROVAL
    adv_do = create_positive_advance_do(
        session,
        employee_id=ctx["emp"].id,
        items=[{"product_id": ctx["prod"].id, "quantity": 40, "unit_price": 100000}],
        customer_name="Cua Hang B",
        auto_approve=False,
        created_by="nv01",
    )
    assert adv_do.variance_type == "POSITIVE_ADVANCE"
    assert adv_do.approval_status == "PENDING_APPROVAL"
    assert adv_do.total_qty == 40

    # 2. Chưa duyệt thì không được xuất kho
    with pytest.raises(ValueError, match="chưa được Admin duyệt"):
        dispatch_dos_to_delivery_request(
            session,
            delivery_order_ids=[adv_do.id],
            warehouse_id=ctx["wh"].id,
            employee_id=ctx["emp"].id,
            submit_to_warehouse=False,
        )

    # 3. Admin duyệt Lệnh Xuất Dương kho
    approved = approve_variance_do(session, adv_do.id, approve=True, performed_by="admin")
    assert approved.approval_status == "APPROVED"

    summary = get_stock_variance_summary(session, employee_id=ctx["emp"].id)
    assert summary["total_positive_advance_qty"] == 40
    assert summary["employees"][0]["net_variance_qty"] == 40

    # 4. Hôm sau có đơn bù 40 thùng sync về -> Bù Dương kho (POSITIVE_OFFSET)
    comp_do = DeliveryOrder(
        code="DO-COMP-40",
        is_master=False,
        employee_id=ctx["emp"].id,
        employee_code=ctx["emp"].code,
        employee_name=ctx["emp"].name,
        status="DRAFT",
        variance_type="NORMAL",
        approval_status="APPROVED",
        total_qty=40,
        total_amount=4000000.0,
    )
    session.add(comp_do)
    session.commit()

    offset_res = offset_positive_advance_do(
        session,
        do_id=comp_do.id,
        advance_do_id=adv_do.id,
        performed_by="admin",
    )
    assert offset_res.variance_type == "POSITIVE_OFFSET"
    assert offset_res.status == "OFFSET"
    assert offset_res.offset_target_do_id == adv_do.id

    # 5. Sau khi bù đủ 40 thùng, Sổ Âm/Dương kho không còn treo dương kho
    summary_final = get_stock_variance_summary(session, employee_id=ctx["emp"].id)
    assert summary_final["total_positive_advance_qty"] == 0


def test_report_negative_by_order_inside_merged_master_do(db_session):
    session, ctx = db_session
    # Tạo DO Tổng chứa 2 đơn của 2 hãng/NVBH khác nhau: SO-BRAND-A (100) và SO-BRAND-B (50)
    master = DeliveryOrder(
        code="DO-MASTER-01",
        is_master=True,
        store_id=ctx["store"].id,
        customer_code=ctx["store"].code,
        customer_name=ctx["store"].name,
        status="DRAFT",
        variance_type="NORMAL",
        approval_status="APPROVED",
        total_qty=150,
        total_amount=15000000.0,
    )
    session.add(master)
    session.flush()
    it_a = DeliveryOrderItem(
        delivery_order_id=master.id,
        source_order_number="SO-BRAND-A",
        product_id=ctx["prod"].id,
        sku=ctx["prod"].sku,
        product_name=ctx["prod"].name,
        quantity=100,
        unit_price=100000.0,
        amount=10000000.0,
    )
    it_b = DeliveryOrderItem(
        delivery_order_id=master.id,
        source_order_number="SO-BRAND-B",
        product_id=ctx["prod"].id,
        sku="SP-OTHER",
        product_name="Hang Hang B",
        quantity=50,
        unit_price=100000.0,
        amount=5000000.0,
    )
    session.add_all([it_a, it_b])
    session.commit()

    # NVBH hãng A chỉ thấy đúng dòng của SO-BRAND-A
    found = list_do_items_by_order_number(session, "SO-BRAND-A")
    assert len(found) == 1
    assert found[0]["item_id"] == it_a.id
    assert found[0]["is_master"] is True

    # NVBH hãng A báo Âm kho 40 thùng trên SO-BRAND-A
    neg_do = report_negative_hold_by_order(
        session,
        order_number="SO-BRAND-A",
        items=[{"item_id": it_a.id, "negative_qty": 40}],
        sales_employee_id=ctx["emp"].id,
        performed_by="nv01",
    )
    assert neg_do.variance_type == "NEGATIVE_HOLD"
    assert neg_do.total_qty == 40
    assert neg_do.sales_employee_id == ctx["emp"].id

    # DO Tổng còn đúng 60 (SO-BRAND-A) + 50 (SO-BRAND-B) = 110 thùng, hàng hãng B không bị ảnh hưởng
    session.refresh(master)
    assert master.total_qty == 110
    rem_b = [i for i in master.items if i.source_order_number == "SO-BRAND-B"]
    assert len(rem_b) == 1 and rem_b[0].quantity == 50

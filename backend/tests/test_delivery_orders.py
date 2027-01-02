from datetime import date, datetime, timedelta
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.crud.delivery_request import transition
from app.crud.debt_ledger import get_employee_balance, receive_delivery_return
from app.models.customer import Customer, Store
from app.models.employee import Employee
from app.models.finance import DeliveryReturn
from app.models.inventory import (
    DeliveryOrder,
    DeliveryRequestOrder,
    InventoryLot,
    Warehouse,
    WarehouseLocation,
)
from app.models.product import (
    DistributorProduct,
    InvoiceProduct,
    Product,
    ProductCategory,
    ProductGroup,
    ProductGroupItem,
    ProductUnit,
)
from app.models.vinamilk import VinamilkOrderSnapshot
from app.schemas.delivery_order import MergeSuggestionGroupOut
from app.services.delivery_order_service import (
    auto_create_dos_for_orders,
    bulk_assign_employee_to_dos,
    cancel_draft_dos_for_order,
    create_dos_from_orders,
    dispatch_dos_to_delivery_request,
    list_delivery_orders,
    list_merge_suggestions,
    merge_all_suggestions,
    merge_delivery_orders,
    preview_dispatch_dos,
    split_delivery_order,
    unmerge_delivery_order,
    update_delivery_order_status,
)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        wh = Warehouse(code="WH-DO", name="Kho Chinh", location="HCM")
        cat = ProductCategory(code="CAT1", name="Sua")
        unit = ProductUnit(code="HOP", name="Hop")
        store = Store(code="ST-01", name="Tap Hoa Minh Anh", address="123 Le Loi", route="ROUTE-01")
        emp = Employee(code="NV-GH1", name="Le Van Giao", position="Delivery", phone="0909999999", status="active")
        session.add_all([wh, cat, unit, store, emp])
        session.flush()

        loc = WarehouseLocation(warehouse_id=wh.id, code="A-01", name="Ke A1", is_active=True)
        cust = Customer(code="KH01", name="Tap Hoa Minh Anh", type="RETAIL", store_id=store.id, status="active")
        inv_p1 = InvoiceProduct(code="XHD-SP01", name="Sua Tuoi XHD 1L", unit_name="Hop", supplier="Vinamilk")
        inv_p2 = InvoiceProduct(code="XHD-SP02", name="Sua Chua XHD 100g", unit_name="Hop", supplier="Nazzy")
        session.add_all([inv_p1, inv_p2])
        session.flush()

        p1 = Product(sku="SP01", name="Sua Tuoi 1L", supplier="Vinamilk", category_id=cat.id, unit_id=unit.id, boxes_per_carton=12, invoice_product_id=inv_p1.id)
        p2 = Product(sku="SP02", name="Sua Chua 100g", supplier="Nazzy", category_id=cat.id, unit_id=unit.id, boxes_per_carton=48, invoice_product_id=inv_p2.id)
        session.add_all([loc, cust, p1, p2])
        session.flush()

        session.add(DistributorProduct(
            distributor_sku="SP01",
            distributor_product_name="Sua Tuoi 1L DMS",
            invoice_product_id=inv_p1.id,
            invoice_product_code=inv_p1.code,
            invoice_product_name=inv_p1.name,
            conversion_num=1,
            conversion_den=1,
            supplier="Vinamilk",
            boxes_per_carton=12,
        ))
        session.add(DistributorProduct(
            distributor_sku="SP02",
            distributor_product_name="Sua Chua 100g DMS",
            invoice_product_id=inv_p2.id,
            invoice_product_code=inv_p2.code,
            invoice_product_name=inv_p2.name,
            conversion_num=1,
            conversion_den=1,
            supplier="Nazzy",
            boxes_per_carton=48,
        ))

        g1 = ProductGroup(name="Sua Tuoi 1L", representative_product_id=p1.id)
        g2 = ProductGroup(name="Sua Chua 100g", representative_product_id=p2.id)
        session.add_all([g1, g2])
        session.flush()
        session.add_all([
            ProductGroupItem(product_group_id=g1.id, product_id=p1.id),
            ProductGroupItem(product_group_id=g2.id, product_id=p2.id),
            InventoryLot(
                warehouse_id=wh.id,
                location_id=loc.id,
                product_id=p1.id,
                lot_number="L1",
                expiry_date=datetime.utcnow() + timedelta(days=90),
                quantity_on_hand=200,
                locked_quantity=0,
            ),
            InventoryLot(
                warehouse_id=wh.id,
                location_id=loc.id,
                product_id=p2.id,
                lot_number="L2",
                expiry_date=datetime.utcnow() + timedelta(days=90),
                quantity_on_hand=200,
                locked_quantity=0,
            ),
        ])

        today = date.today()
        session.add_all([
            VinamilkOrderSnapshot(
                remote_key="so1-1",
                order_number="SO-001",
                customer_code="KH01",
                customer_name="Tap Hoa Minh Anh",
                product_code="SP01",
                product_name="Sua Tuoi 1L",
                order_created_date=today,
                synced_from=today,
                synced_to=today,
                raw_payload={"Số lượng": 12, "Giá trị": 120000},
            ),
            VinamilkOrderSnapshot(
                remote_key="so2-1",
                order_number="SO-002",
                customer_code="KH01",
                customer_name="Tap Hoa Minh Anh",
                product_code="SP02",
                product_name="Sua Chua 100g",
                order_created_date=today,
                synced_from=today,
                synced_to=today,
                raw_payload={"Số lượng": 20, "Giá trị": 100000},
            ),
        ])
        session.commit()
        yield session, {"wh": wh, "emp": emp, "store": store}


def test_create_merge_unmerge_split_and_dispatch_delivery_orders(db):
    session, ctx = db

    # 1. Tạo 2 DO lẻ cho cùng 1 cửa hàng
    dos = create_dos_from_orders(
        session,
        order_numbers=["SO-001", "SO-002"],
        auto_merge_by_store=False,
        created_by="admin",
    )
    assert len(dos) == 2
    assert all(not d.is_master for d in dos)

    # 2. Hệ thống tự phát hiện gợi ý gộp 2 DO cùng cửa hàng
    suggestions = list_merge_suggestions(session)
    assert len(suggestions) == 1
    assert suggestions[0]["order_count"] == 2
    assert suggestions[0]["total_amount"] == 220000.0

    # 3. Gộp thành 1 DO Tổng (Master DO)
    master = merge_delivery_orders(session, [d.id for d in dos], performed_by="admin")
    assert master.is_master is True
    assert master.order_count == 2
    assert master.total_qty == 32
    assert float(master.total_amount) == 220000.0
    assert len(master.sources) == 2

    # 4. Hủy gộp DO Tổng về lại 2 DO lẻ
    unmerged = unmerge_delivery_order(session, master.id, performed_by="admin")
    assert len(unmerged) == 2
    session.refresh(master)
    assert master.status == "CANCELLED"

    # 5. Tách DO đầu tiên (12 hộp SP01 -> 5 hộp & 7 hộp)
    do1 = unmerged[0]
    split_res = split_delivery_order(
        session,
        do1.id,
        split_items=[{"item_id": do1.items[0].id, "move_qty": 5}],
        performed_by="admin",
    )
    assert len(split_res) == 2
    assert sorted([split_res[0].total_qty, split_res[1].total_qty]) == [5, 7]

    # 6. Gán NVGH, kiểm tra Tồn kho + FEFO + Công nợ NVGH trước khi gửi yêu cầu tới Thủ kho
    do2 = unmerged[1]
    filtered_by_sup = list_delivery_orders(session, status="DRAFT", store_id=ctx["store"].id, supplier="Nazzy")
    assert len(filtered_by_sup) == 1
    assert filtered_by_sup[0].id == do2.id

    bulk_assign_employee_to_dos(
        session,
        delivery_order_ids=[do2.id],
        employee_id=ctx["emp"].id,
        performed_by="admin",
    )

    preview = preview_dispatch_dos(
        session,
        delivery_order_ids=[do2.id],
        warehouse_id=ctx["wh"].id,
        employee_id=ctx["emp"].id,
    )
    assert preview["can_submit"] is True
    assert len(preview["items"]) == 1
    assert preview["items"][0]["sku"] == "XHD-SP02"
    assert preview["items"][0]["product_name"] == "Sua Chua XHD 100g"
    assert preview["items"][0]["mapped_to_invoice_product"] is True
    assert preview["items"][0]["source_dms_skus"] == ["SP02"]
    assert preview["items"][0]["shortage_quantity"] == 0
    assert len(preview["items"][0]["picks"]) == 1
    assert preview["employee_debt"]["employee_code"] == "NV-GH1"

    # Gửi yêu cầu trực tiếp tới Thủ kho (submit_to_warehouse=True -> SUBMITTED & giữ lô FEFO)
    dispatched = dispatch_dos_to_delivery_request(
        session,
        delivery_order_ids=[do2.id],
        warehouse_id=ctx["wh"].id,
        employee_id=ctx["emp"].id,
        created_by="admin",
        submit_to_warehouse=True,
    )
    assert dispatched["assigned_do_count"] == 1
    assert dispatched["delivery_request_code"].startswith("DR-")
    assert dispatched["submitted_to_warehouse"] is True
    assert dispatched["delivery_request_status"] == "SUBMITTED"

    transition(session, dispatched["delivery_request_id"], "receive")
    transition(session, dispatched["delivery_request_id"], "complete")

    refreshed_do2 = session.get(DeliveryOrder, do2.id)
    assert refreshed_do2.status == "IN_TRANSIT"
    assert refreshed_do2.delivery_request_id == dispatched["delivery_request_id"]
    source_order = session.query(DeliveryRequestOrder).filter_by(
        delivery_request_id=dispatched["delivery_request_id"],
        order_number="SO-002",
    ).one()
    assert source_order.delivery_status == "IN_TRANSIT"

    # 7. Cập nhật trạng thái giao thành công
    done = update_delivery_order_status(session, do2.id, status="DELIVERED", performed_by="nv_gh1")
    assert done.status == "DELIVERED"
    assert done.delivered_at is not None
    session.refresh(source_order)
    assert source_order.delivery_status == "DELIVERED"


def test_failed_delivery_creates_idempotent_pending_warehouse_return(db):
    session, ctx = db
    do_obj = create_dos_from_orders(
        session,
        order_numbers=["SO-001"],
        auto_merge_by_store=False,
        created_by="admin",
    )[0]
    bulk_assign_employee_to_dos(
        session,
        delivery_order_ids=[do_obj.id],
        employee_id=ctx["emp"].id,
        performed_by="admin",
    )
    dispatch = dispatch_dos_to_delivery_request(
        session,
        delivery_order_ids=[do_obj.id],
        warehouse_id=ctx["wh"].id,
        employee_id=ctx["emp"].id,
        created_by="admin",
        submit_to_warehouse=True,
    )
    transition(session, dispatch["delivery_request_id"], "receive")
    transition(session, dispatch["delivery_request_id"], "complete")

    failed = update_delivery_order_status(
        session,
        do_obj.id,
        status="FAILED",
        fail_reason="Cua hang dong cua",
        performed_by="nv_gh1",
    )
    assert failed.status == "FAILED"

    returns = session.query(DeliveryReturn).filter_by(
        delivery_request_id=dispatch["delivery_request_id"],
        return_type="DELIVERY_FAILED",
    ).all()
    assert len(returns) == 1
    ret = returns[0]
    assert ret.status == "PENDING_WAREHOUSE"
    assert f"[DO-ID:{do_obj.id}]" in ret.note
    assert len(ret.items) == 1
    assert ret.items[0].quantity == 12
    assert ret.items[0].item_condition == "GOOD"

    balance_before_receive = get_employee_balance(session, ctx["emp"].id)
    update_delivery_order_status(
        session,
        do_obj.id,
        status="FAILED",
        fail_reason="Cua hang dong cua",
        performed_by="nv_gh1",
    )
    assert session.query(DeliveryReturn).filter_by(
        delivery_request_id=dispatch["delivery_request_id"],
        return_type="DELIVERY_FAILED",
    ).count() == 1
    assert get_employee_balance(session, ctx["emp"].id) == balance_before_receive

    receive_delivery_return(session, ret.id, received_by="thu_kho_1", restore_stock=True)
    assert get_employee_balance(session, ctx["emp"].id) == 0


def test_failed_master_delivery_creates_a_return_for_each_source_order(db):
    session, ctx = db
    leaf_dos = create_dos_from_orders(
        session,
        order_numbers=["SO-001", "SO-002"],
        auto_merge_by_store=False,
        created_by="admin",
    )
    master = merge_delivery_orders(
        session,
        [do_obj.id for do_obj in leaf_dos],
        performed_by="admin",
    )
    bulk_assign_employee_to_dos(
        session,
        delivery_order_ids=[master.id],
        employee_id=ctx["emp"].id,
        performed_by="admin",
    )
    dispatch = dispatch_dos_to_delivery_request(
        session,
        delivery_order_ids=[master.id],
        warehouse_id=ctx["wh"].id,
        employee_id=ctx["emp"].id,
        created_by="admin",
        submit_to_warehouse=True,
    )
    transition(session, dispatch["delivery_request_id"], "receive")
    transition(session, dispatch["delivery_request_id"], "complete")

    update_delivery_order_status(
        session,
        master.id,
        status="FAILED",
        fail_reason="Khach hang tu choi nhan",
        performed_by="nv_gh1",
    )

    failed_returns = session.query(DeliveryReturn).filter_by(
        delivery_request_id=dispatch["delivery_request_id"],
        return_type="DELIVERY_FAILED",
    ).all()
    assert len(failed_returns) == 2
    return_qty_by_order = {
        session.get(DeliveryRequestOrder, ret.order_id).order_number: sum(
            item.quantity for item in ret.items
        )
        for ret in failed_returns
    }
    assert return_qty_by_order == {"SO-001": 12, "SO-002": 20}


def test_merge_suggestions_include_product_details_per_delivery_order(db):
    session, _ = db
    create_dos_from_orders(
        session,
        order_numbers=["SO-001", "SO-002"],
        auto_merge_by_store=False,
        created_by="admin",
    )

    suggestions = list_merge_suggestions(session)

    assert len(suggestions) == 1
    suggested_dos = suggestions[0]["delivery_orders"]
    assert [do["items"][0]["sku"] for do in suggested_dos] == ["SP01", "SP02"]
    assert suggested_dos[1]["items"][0]["source_order_number"] == "SO-002"
    assert suggested_dos[1]["items"][0]["invoice_product_code"] == "XHD-SP02"
    assert suggested_dos[1]["items"][0]["quantity"] == 20
    response = MergeSuggestionGroupOut.model_validate(suggestions[0])
    assert response.delivery_orders[1].items[0].invoice_product_name == "Sua Chua XHD 100g"


@pytest.mark.parametrize("status", ["ASSIGNED", "IN_TRANSIT"])
def test_cannot_suggest_or_merge_assigned_or_in_transit_dos(db, status):
    session, _ = db
    store = session.query(Store).filter_by(code="ST-01").one()
    dos = [
        DeliveryOrder(
            code=f"DO-{status}-1",
            store_id=store.id,
            customer_code="KH01",
            customer_name=store.name,
            status=status,
            planned_date=date.today(),
        ),
        DeliveryOrder(
            code=f"DO-{status}-2",
            store_id=store.id,
            customer_code="KH01",
            customer_name=store.name,
            status="DRAFT",
            planned_date=date.today(),
        ),
    ]
    session.add_all(dos)
    session.commit()

    assert list_merge_suggestions(session) == []
    with pytest.raises(ValueError, match="chờ xếp xe"):
        merge_delivery_orders(session, [do.id for do in dos], performed_by="admin")

    assert session.query(DeliveryOrder).filter(DeliveryOrder.is_master.is_(True)).count() == 0


def test_draft_dos_remain_suggested_and_mergeable(db):
    session, _ = db
    store = session.query(Store).filter_by(code="ST-01").one()
    dos = [
        DeliveryOrder(
            code=f"DO-DRAFT-{index}",
            store_id=store.id,
            customer_code="KH01",
            customer_name=store.name,
            status="DRAFT",
            planned_date=date.today(),
        )
        for index in (1, 2)
    ]
    session.add_all(dos)
    session.commit()

    suggestions = list_merge_suggestions(session)
    assert len(suggestions) == 1
    assert set(suggestions[0]["delivery_order_ids"]) == {do.id for do in dos}
    master = merge_delivery_orders(session, [do.id for do in dos], performed_by="admin")
    assert master.is_master is True


def test_merge_selected_delivery_orders_leaves_other_suggested_orders_unchanged(db):
    session, _ = db
    today = date.today()
    session.add_all([
        VinamilkOrderSnapshot(
            remote_key="so3-1",
            order_number="SO-003",
            customer_code="KH01",
            customer_name="Tap Hoa Minh Anh",
            product_code="SP01",
            product_name="Sua Tuoi 1L",
            order_created_date=today,
            synced_from=today,
            synced_to=today,
            raw_payload={"Số lượng": 3, "Giá trị": 30000},
        ),
        VinamilkOrderSnapshot(
            remote_key="so4-1",
            order_number="SO-004",
            customer_code="KH01",
            customer_name="Tap Hoa Minh Anh",
            product_code="SP02",
            product_name="Sua Chua 100g",
            order_created_date=today,
            synced_from=today,
            synced_to=today,
            raw_payload={"Số lượng": 4, "Giá trị": 20000},
        ),
    ])
    session.commit()

    dos = create_dos_from_orders(
        session,
        order_numbers=["SO-001", "SO-002", "SO-003", "SO-004"],
        auto_merge_by_store=False,
        created_by="admin",
    )
    selected_ids = [dos[0].id, dos[1].id]
    master = merge_delivery_orders(session, selected_ids, performed_by="admin")

    assert len(master.sources) == 2
    remaining = list_merge_suggestions(session)
    assert len(remaining) == 1
    assert set(remaining[0]["delivery_order_ids"]) == {dos[2].id, dos[3].id}


def test_auto_create_do_guardrails_merge_all_and_cancel_draft(db):
    session, _ = db
    old_day = date.today() - timedelta(days=10)

    # Thêm 1 đơn lịch sử cũ (10 ngày trước) và 1 đơn có mã SKU chưa map
    session.add_all([
        VinamilkOrderSnapshot(
            remote_key="so-old-hist",
            order_number="SO-HIST-999",
            customer_code="KH01",
            customer_name="Tap Hoa Minh Anh",
            product_code="SP01",
            product_name="Sua Tuoi 1L",
            order_created_date=old_day,
            synced_from=old_day,
            synced_to=old_day,
            raw_payload={"Số lượng": 5, "Giá trị": 50000},
        ),
        VinamilkOrderSnapshot(
            remote_key="so-bad-sku",
            order_number="SO-UNKNOWN-SKU",
            customer_code="KH01",
            customer_name="Tap Hoa Minh Anh",
            product_code="SKU-KHONG-TON-TAI",
            product_name="SP La",
            order_created_date=date.today(),
            synced_from=date.today(),
            synced_to=date.today(),
            raw_payload={"Số lượng": 2, "Giá trị": 20000},
        ),
    ])
    session.commit()

    # 1. Auto-create chỉ tạo cho 2 đơn hôm nay hợp lệ, bỏ qua đơn lịch sử 10 ngày trước & bỏ qua mềm đơn thiếu SKU
    created = auto_create_dos_for_orders(
        session,
        order_numbers=["SO-001", "SO-002", "SO-HIST-999", "SO-UNKNOWN-SKU"],
        only_recent_days=2,
        performed_by="Hệ thống",
        commit=True,
    )
    assert len(created) == 2

    # 2. Chạy lại lần 2 -> idempotent (0 DO trùng)
    created_again = auto_create_dos_for_orders(
        session,
        order_numbers=["SO-001", "SO-002"],
        only_recent_days=2,
        performed_by="Hệ thống",
        commit=True,
    )
    assert len(created_again) == 0

    # 3. Hủy DO nháp của SO-002 (khi gán thay thế hoặc xóa đơn TC-)
    cancelled = cancel_draft_dos_for_order(session, "SO-002", reason="Test huy", commit=True)
    assert cancelled == 1

    # 4. Tạo lại DO cho SO-002 rồi test Gộp tất cả gợi ý 1-click
    create_dos_from_orders(session, ["SO-002"], auto_merge_by_store=False, created_by="admin")
    merged_list = merge_all_suggestions(session, performed_by="admin")
    assert len(merged_list) == 1
    assert merged_list[0].is_master is True
    assert merged_list[0].order_count == 2

    # 5. Kiểm tra đăng ký tuyến trên Cửa hàng & lọc DO theo tuyến
    store = session.get(Store, merged_list[0].store_id)
    assert store is not None
    store.route = "Tuyến 1 - Thứ 2"
    session.commit()

    dos_route_1 = list_delivery_orders(session, route="Tuyến 1 - Thứ 2")
    assert len(dos_route_1) >= 1
    assert all(d.store_route == "Tuyến 1 - Thứ 2" for d in dos_route_1)

    dos_other_route = list_delivery_orders(session, route="Tuyến Không Tồn Tại")
    assert len(dos_other_route) == 0


def test_dispatch_warns_about_product_without_packaging_specification(db):
    session, ctx = db
    product = session.query(DistributorProduct).filter(DistributorProduct.distributor_sku == "SP02").one()
    product.boxes_per_carton = 1
    session.commit()
    dos = create_dos_from_orders(
        session,
        order_numbers=["SO-002"],
        auto_merge_by_store=False,
        created_by="admin",
    )
    bulk_assign_employee_to_dos(
        session,
        delivery_order_ids=[dos[0].id],
        employee_id=ctx["emp"].id,
        performed_by="admin",
    )

    preview = preview_dispatch_dos(
        session,
        delivery_order_ids=[dos[0].id],
        warehouse_id=ctx["wh"].id,
        employee_id=ctx["emp"].id,
    )
    assert preview["can_submit"] is True
    assert any("quy cách" in warning for warning in preview["warnings"])

    result = dispatch_dos_to_delivery_request(
        session,
        delivery_order_ids=[dos[0].id],
        warehouse_id=ctx["wh"].id,
        employee_id=ctx["emp"].id,
    )
    assert result["assigned_do_count"] == 1


def test_dispatch_requires_assigned_delivery_employee(db):
    session, ctx = db
    dos = create_dos_from_orders(
        session,
        order_numbers=["SO-002"],
        auto_merge_by_store=False,
        created_by="admin",
    )
    assert dos[0].employee_id is None

    # 1. Chưa gán NVGH -> preview trả can_submit=False và báo lỗi
    preview_before = preview_dispatch_dos(
        session,
        delivery_order_ids=[dos[0].id],
        warehouse_id=ctx["wh"].id,
    )
    assert preview_before["can_submit"] is False
    assert any("chưa được gán nhân viên giao hàng" in err for err in preview_before["errors"])

    # 2. Chưa gán NVGH -> không cho phép tạo/gửi yêu cầu xuất kho
    with pytest.raises(ValueError, match="gán nhân viên giao hàng"):
        dispatch_dos_to_delivery_request(
            session,
            delivery_order_ids=[dos[0].id],
            warehouse_id=ctx["wh"].id,
            employee_id=ctx["emp"].id,
            created_by="admin",
            submit_to_warehouse=True,
        )

    # 3. Sau khi gán NVGH -> cho phép preview & gửi yêu cầu xuất kho tới thủ kho
    bulk_assign_employee_to_dos(
        session,
        delivery_order_ids=[dos[0].id],
        employee_id=ctx["emp"].id,
        performed_by="admin",
    )
    preview_after = preview_dispatch_dos(
        session,
        delivery_order_ids=[dos[0].id],
        warehouse_id=ctx["wh"].id,
    )
    assert preview_after["can_submit"] is True

    dispatched = dispatch_dos_to_delivery_request(
        session,
        delivery_order_ids=[dos[0].id],
        warehouse_id=ctx["wh"].id,
        created_by="admin",
        submit_to_warehouse=True,
    )
    assert dispatched["assigned_do_count"] == 1
    assert dispatched["submitted_to_warehouse"] is True
    assert dispatched["delivery_request_status"] == "SUBMITTED"


def test_dispatch_requires_store_route_and_splits_requests_by_route(db):
    session, ctx = db
    dos = create_dos_from_orders(
        session,
        order_numbers=["SO-001", "SO-002"],
        auto_merge_by_store=False,
        created_by="admin",
    )
    bulk_assign_employee_to_dos(
        session,
        delivery_order_ids=[do.id for do in dos],
        employee_id=ctx["emp"].id,
        performed_by="admin",
    )

    ctx["store"].route = None
    session.commit()
    preview = preview_dispatch_dos(
        session,
        delivery_order_ids=[dos[0].id],
        warehouse_id=ctx["wh"].id,
        employee_id=ctx["emp"].id,
    )
    assert preview["can_submit"] is False
    assert any("chưa có tuyến theo cửa hàng" in error for error in preview["errors"])
    with pytest.raises(ValueError, match="chưa có tuyến theo cửa hàng"):
        dispatch_dos_to_delivery_request(
            session,
            delivery_order_ids=[dos[0].id],
            warehouse_id=ctx["wh"].id,
            employee_id=ctx["emp"].id,
        )

    ctx["store"].route = "ROUTE-01"
    second_store = Store(
        code="ST-02",
        name="Cua hang thu hai",
        route="ROUTE-02",
    )
    session.add(second_store)
    session.flush()
    dos[1].store = second_store
    session.commit()
    with pytest.raises(ValueError, match="cùng một tuyến"):
        dispatch_dos_to_delivery_request(
            session,
            delivery_order_ids=[do.id for do in dos],
            warehouse_id=ctx["wh"].id,
            employee_id=ctx["emp"].id,
        )


def test_merge_delivery_orders_respects_date_filter_and_date_range(db):
    session, _ = db
    today = date.today()
    yesterday = today - timedelta(days=1)

    session.add_all([
        VinamilkOrderSnapshot(
            remote_key="so-y1",
            order_number="SO-YDAY-1",
            customer_code="KH01",
            customer_name="Tap Hoa Minh Anh",
            product_code="SP01",
            product_name="Sua Tuoi 1L",
            order_created_date=yesterday,
            synced_from=yesterday,
            synced_to=yesterday,
            raw_payload={"Số lượng": 6, "Giá trị": 60000},
        ),
        VinamilkOrderSnapshot(
            remote_key="so-y2",
            order_number="SO-YDAY-2",
            customer_code="KH01",
            customer_name="Tap Hoa Minh Anh",
            product_code="SP02",
            product_name="Sua Chua 100g",
            order_created_date=yesterday,
            synced_from=yesterday,
            synced_to=yesterday,
            raw_payload={"Số lượng": 8, "Giá trị": 40000},
        ),
    ])
    session.commit()

    # 1. Tạo DO lẻ cho 2 đơn hôm nay và 2 đơn hôm qua (cùng 1 cửa hàng KH01)
    today_dos = create_dos_from_orders(
        session,
        order_numbers=["SO-001", "SO-002"],
        auto_merge_by_store=False,
        planned_date=today,
        created_by="admin",
    )
    yday_dos = create_dos_from_orders(
        session,
        order_numbers=["SO-YDAY-1", "SO-YDAY-2"],
        auto_merge_by_store=False,
        planned_date=yesterday,
        created_by="admin",
    )

    # 2. Không lọc ngày -> gợi ý gộp tách thành 2 nhóm theo từng ngày (không gom chéo ngày)
    suggestions = list_merge_suggestions(session)
    assert len(suggestions) == 2
    by_date = {sg["merge_date"]: sg for sg in suggestions}
    assert set(by_date.keys()) == {today, yesterday}
    assert set(by_date[today]["delivery_order_ids"]) == {d.id for d in today_dos}
    assert set(by_date[yesterday]["delivery_order_ids"]) == {d.id for d in yday_dos}

    # 3. Lọc đúng 1 ngày (hôm nay) -> chỉ gợi ý 2 DO hôm nay
    today_only = list_merge_suggestions(session, date_from=today, date_to=today)
    assert len(today_only) == 1
    assert set(today_only[0]["delivery_order_ids"]) == {d.id for d in today_dos}

    # 4. Lọc theo khoảng ngày (hôm qua -> hôm nay) -> cho phép gợi ý gộp cả 4 DO cùng cửa hàng trong khoảng ngày đó
    range_suggestions = list_merge_suggestions(session, date_from=yesterday, date_to=today)
    assert len(range_suggestions) == 1
    assert set(range_suggestions[0]["delivery_order_ids"]) == {d.id for d in today_dos + yday_dos}

    # 5. Gộp tất cả gợi ý trong khoảng ngày (hôm qua -> hôm nay) -> tạo 1 DO Tổng gồm cả 4 đơn
    merged_range = merge_all_suggestions(
        session,
        performed_by="admin",
        date_from=yesterday,
        date_to=today,
    )
    assert len(merged_range) == 1
    assert merged_range[0].is_master is True
    assert merged_range[0].order_count == 4
    assert merged_range[0].planned_date == today
    assert list_merge_suggestions(session) == []


def test_create_dos_from_orders_auto_merge_splits_by_order_date(db):
    session, _ = db
    today = date.today()
    yesterday = today - timedelta(days=1)

    session.add(
        VinamilkOrderSnapshot(
            remote_key="so-y-auto",
            order_number="SO-YDAY-AUTO",
            customer_code="KH01",
            customer_name="Tap Hoa Minh Anh",
            product_code="SP01",
            product_name="Sua Tuoi 1L",
            order_created_date=yesterday,
            synced_from=yesterday,
            synced_to=yesterday,
            raw_payload={"Số lượng": 5, "Giá trị": 50000},
        )
    )
    session.commit()

    # Chọn 2 đơn hôm nay + 1 đơn hôm qua của cùng KH01 với auto_merge_by_store=True
    created = create_dos_from_orders(
        session,
        order_numbers=["SO-001", "SO-002", "SO-YDAY-AUTO"],
        auto_merge_by_store=True,
        created_by="admin",
    )
    # Phải tạo ra 2 DO tách theo ngày: 1 DO Tổng (2 đơn hôm nay) và 1 DO lẻ (1 đơn hôm qua)
    assert len(created) == 2
    by_planned = {d.planned_date: d for d in created}
    assert set(by_planned.keys()) == {today, yesterday}
    assert by_planned[today].is_master is True
    assert by_planned[today].order_count == 2
    assert by_planned[yesterday].is_master is False
    assert by_planned[yesterday].order_count == 1

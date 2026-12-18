from datetime import date
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.core.database import Base
from app.api.v1.endpoints.sync import (
    MergeOrdersRequest,
    SplitOrderItemAllocation,
    SplitOrderRequest,
    SplitOrderTarget,
    _apply_scoped_states,
    _approve_split_order_request,
    _create_split_order_request,
    _merge_vinamilk_orders,
    _order_numbers,
    _reject_split_order_request,
    _revert_split_or_merge_order,
    _save_snapshot,
    _split_vinamilk_order,
    _today_vn,
    _update_order_replacement,
    list_local_vinamilk_orders,
    list_vinamilk_split_order_requests,
)
from app.models.vinamilk import (
    VinamilkOrderReplacement,
    VinamilkOrderSnapshot,
)
from app.services.vinamilk_sales_summary import build_sales_summary


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def add_order(db: Session, order_number: str) -> None:
    db.add(VinamilkOrderSnapshot(
        remote_key=f"key-{order_number}",
        order_number=order_number,
        order_created_date=date(2026, 10, 1),
        synced_from=date(2026, 10, 1),
        synced_to=date(2026, 10, 1),
        raw_payload={"orderNumber": order_number},
    ))
    db.flush()


def test_order_numbers_reads_api_and_excel_columns():
    payload = [{"orderNumber": "A1"}, {"Số đơn hàng": "B2"}, {"productCode": "x"}]
    assert _order_numbers(payload) == {"A1", "B2"}


def test_warehouse_query_sets_only_warehouse_state_per_day(db):
    day = date(2026, 10, 1)
    for number in ("VM-1", "VM-2", "VM-3"):
        add_order(db, number)

    _apply_scoped_states(db, day, {"VM-1", "VM-2"})

    states = {s.order_number: (s.warehouse_updated, s.returned) for s in db.query(VinamilkOrderSnapshot)}
    assert states == {"VM-1": (True, None), "VM-2": (True, None), "VM-3": (False, None)}


def test_failed_scoped_query_keeps_previous_state(db):
    day = date(2026, 10, 1)
    add_order(db, "VM-1")
    snapshot = db.query(VinamilkOrderSnapshot).one()
    snapshot.returned = True
    db.flush()
    _apply_scoped_states(db, day, {"VM-1"})

    _apply_scoped_states(db, day, None)

    snapshot = db.query(VinamilkOrderSnapshot).one()
    assert snapshot.warehouse_updated is True
    assert snapshot.returned is True


def test_regular_sync_does_not_touch_scoped_states(db):
    row = {"orderNumber": "VM-100", "productCode": "SKU-1", "lineId": "line-1", "orderStatus": "Đã trả"}
    _save_snapshot(db, [row], date(2026, 10, 1), date(2026, 10, 1))
    snapshot = db.query(VinamilkOrderSnapshot).one()
    assert snapshot.warehouse_updated is None
    assert snapshot.returned is None


def test_successful_sync_adds_new_orders_without_removing_existing_or_synthetic_orders(db):
    day = date(2026, 10, 1)
    add_order(db, "VM-STALE")
    db.add(VinamilkOrderSnapshot(
        remote_key="synthetic-key",
        order_number="VM-SYNTHETIC",
        order_created_date=day,
        synced_from=day,
        synced_to=day,
        raw_payload={},
        is_synthetic=True,
    ))
    db.flush()

    _save_snapshot(
        db,
        [{"orderNumber": "VM-CURRENT", "productCode": "SKU-1", "lineId": "line-1"}],
        day,
        day,
    )

    order_numbers = {snapshot.order_number for snapshot in db.query(VinamilkOrderSnapshot).all()}
    assert order_numbers == {"VM-STALE", "VM-CURRENT", "VM-SYNTHETIC"}


def test_successful_empty_sync_keeps_previously_synced_orders(db):
    day = date(2026, 10, 1)
    add_order(db, "VM-STALE")

    assert _save_snapshot(db, [], day, day) == (0, set())

    assert [row.order_number for row in db.query(VinamilkOrderSnapshot).all()] == ["VM-STALE"]


def test_sync_does_not_update_existing_order_and_only_adds_new_order_lines(db):
    day = date(2026, 10, 1)
    existing = VinamilkOrderSnapshot(
        remote_key="key-VM-EXISTING",
        order_number="VM-EXISTING",
        status="Đã duyệt",
        order_created_date=day,
        synced_from=day,
        synced_to=day,
        warehouse_updated=False,
        raw_payload={"orderNumber": "VM-EXISTING", "customerName": "Tên cũ"},
    )
    db.add(existing)
    db.flush()
    original_synced_at = existing.synced_at

    saved, new_order_numbers = _save_snapshot(
        db,
        [
            {
                "orderNumber": "VM-EXISTING",
                "productCode": "SKU-UPDATED",
                "lineId": "new-remote-line",
                "orderStatus": "Đã giao",
                "customerName": "Tên mới",
            },
            {"orderNumber": "VM-NEW", "productCode": "SKU-1", "lineId": "line-1"},
            {"orderNumber": "VM-NEW", "productCode": "SKU-2", "lineId": "line-2"},
        ],
        day,
        day,
    )

    assert saved == 2
    assert new_order_numbers == {"VM-NEW"}
    assert existing.status == "Đã duyệt"
    assert existing.raw_payload == {"orderNumber": "VM-EXISTING", "customerName": "Tên cũ"}
    assert existing.synced_at == original_synced_at
    assert existing.warehouse_updated is False
    new_rows = db.query(VinamilkOrderSnapshot).filter_by(order_number="VM-NEW").all()
    assert {row.product_code for row in new_rows} == {"SKU-1", "SKU-2"}

    _apply_scoped_states(db, day, {"VM-EXISTING", "VM-NEW"}, new_order_numbers)
    assert existing.warehouse_updated is False
    assert all(row.warehouse_updated is True for row in new_rows)


def test_invalid_sync_payload_keeps_existing_orders(db):
    day = date(2026, 10, 1)
    add_order(db, "VM-EXISTING")

    with pytest.raises(ValueError):
        _save_snapshot(db, {"unexpected": []}, day, day)

    assert db.query(VinamilkOrderSnapshot).one().order_number == "VM-EXISTING"


def test_replacement_link_can_be_updated_and_cleared(db):
    add_order(db, "VM-OLD")
    add_order(db, "VM-NEW")

    _update_order_replacement(db, "VM-NEW", "VM-OLD")
    db.flush()
    assert db.get(VinamilkOrderReplacement, "VM-NEW").replaced_order_number == "VM-OLD"

    _update_order_replacement(db, "VM-NEW", None)
    db.flush()
    assert db.get(VinamilkOrderReplacement, "VM-NEW") is None


@pytest.mark.parametrize(
    ("new_order", "old_order", "expected_status"),
    [
        ("VM-OLD", "VM-OLD", 400),
        ("VM-MISSING", "VM-OLD", 404),
        ("VM-NEW", "VM-MISSING", 404),
    ],
)
def test_replacement_link_rejects_invalid_orders(db, new_order, old_order, expected_status):
    add_order(db, "VM-OLD")
    add_order(db, "VM-NEW")

    with pytest.raises(HTTPException) as exc_info:
        _update_order_replacement(db, new_order, old_order)

    assert exc_info.value.status_code == expected_status


def test_replacement_link_rejects_cycles(db):
    for order_number in ("VM-A", "VM-B", "VM-C"):
        add_order(db, order_number)
    _update_order_replacement(db, "VM-B", "VM-A")
    _update_order_replacement(db, "VM-C", "VM-B")
    db.flush()

    with pytest.raises(HTTPException) as exc_info:
        _update_order_replacement(db, "VM-A", "VM-C")

    assert exc_info.value.status_code == 400


def test_order_list_includes_replacement_metadata_on_both_orders(db):
    add_order(db, "VM-OLD")
    add_order(db, "VM-NEW")
    _update_order_replacement(db, "VM-NEW", "VM-OLD", performed_by="van.a")
    db.flush()

    response = list_local_vinamilk_orders(
        from_date=date(2026, 10, 1),
        to_date=date(2026, 10, 1),
        source="sync",
        search=None,
        status=None,
        skip=0,
        limit=2000,
        db=db,
    )

    rows_by_number = {row["orderNumber"]: row for row in response["rows"]}
    assert rows_by_number["VM-NEW"]["_replaced_order_number"] == "VM-OLD"
    assert rows_by_number["VM-NEW"]["_replacement_display"] == "TT: VM-OLD"
    assert rows_by_number["VM-NEW"]["_performed_by"] == "van.a"
    assert rows_by_number["VM-OLD"]["_replaced_by_order_numbers"] == ["VM-NEW"]
    assert rows_by_number["VM-OLD"]["_replacement_display"] == "BTT: VM-NEW"
    assert rows_by_number["VM-OLD"]["_performed_by"] == "Hệ thống"


def test_split_order_creates_td_orders_and_excludes_original_in_summary(db):
    line1 = VinamilkOrderSnapshot(
        remote_key="k-split-1",
        order_number="PO-100",
        customer_code="000101",
        customer_name="KH A",
        product_code="SP-01",
        product_name="Sữa Tươi",
        order_created_date=date(2026, 10, 1),
        delivery_date=date(2026, 10, 1),
        warehouse_updated=True,
        synced_from=date(2026, 10, 1),
        synced_to=date(2026, 10, 1),
        raw_payload={
            "orderNumber": "PO-100",
            "customerCode": "000101",
            "customerName": "KH A",
            "productCode": "SP-01",
            "productName": "Sữa Tươi",
            "quantity": 10,
            "promotionQuantity": 2,
            "totalValue": 100000,
            "totalDiscount": 10000,
            "voucherAmount": 0,
            "deliveryDate": "01/10/2026",
        },
    )
    db.add(line1)
    db.flush()

    res = _split_vinamilk_order(
        db,
        SplitOrderRequest(
            order_number="PO-100",
            splits=[
                SplitOrderTarget(
                    customer_code="000101",
                    customer_name="KH A - CN1",
                    customer_address="Địa chỉ 1",
                    items=[SplitOrderItemAllocation(snapshot_id=line1.id, quantity=4, promo_quantity=1)],
                ),
                SplitOrderTarget(
                    customer_code="000999",
                    customer_name="KH B - CN2",
                    customer_address="Địa chỉ 2",
                    items=[SplitOrderItemAllocation(snapshot_id=line1.id, quantity=6, promo_quantity=1)],
                ),
            ],
        ),
        performed_by="admin",
    )
    db.commit()

    assert res["new_order_numbers"] == ["TD-PO-100-01", "TD-PO-100-02"]
    assert res["performed_by"] == "admin"

    listed = list_local_vinamilk_orders(
        from_date=date(2026, 10, 1),
        to_date=date(2026, 10, 1),
        source="sync",
        search=None,
        status=None,
        skip=0,
        limit=2000,
        db=db,
    )
    by_order = {row["orderNumber"]: row for row in listed["rows"]}
    assert by_order["PO-100"]["_replacement_display"] == "BTT: TD-PO-100-01, TD-PO-100-02"
    assert by_order["PO-100"]["_processing_status"] == "Đã Hủy"
    assert by_order["PO-100"]["Tình trạng xuất kho"] == "Không áp dụng"
    assert by_order["PO-100"]["_performed_by"] == "Hệ thống"
    assert by_order["TD-PO-100-01"]["_processing_status"] == "Đơn Tách"
    assert by_order["TD-PO-100-01"]["_replacement_display"] == "TT: PO-100"
    assert by_order["TD-PO-100-01"]["_performed_by"] == "admin"
    assert by_order["TD-PO-100-01"]["customerCode"] == "000101"
    assert by_order["TD-PO-100-01"]["customerName"] == "KH A - CN1"
    assert by_order["TD-PO-100-01"]["totalValue"] == 40000.0
    assert by_order["TD-PO-100-01"]["totalDiscount"] == 4000.0
    assert by_order["TD-PO-100-02"]["customerCode"] == "000999"
    assert by_order["TD-PO-100-02"]["customerName"] == "KH B - CN2"
    assert by_order["TD-PO-100-02"]["address"] == "Địa chỉ 2"
    assert by_order["TD-PO-100-02"]["totalValue"] == 60000.0
    assert by_order["TD-PO-100-02"]["totalDiscount"] == 6000.0

    # Kiểm tra tổng hợp bán hàng không tính trùng đơn gốc
    summary = build_sales_summary(
        db=db,
        from_date=date(2026, 10, 1),
        to_date=date(2026, 10, 1),
    )
    assert summary["totals"]["net_value"] == 100000.0
    assert summary["totals"]["net_qty"] == 10.0

    # Hoàn tác tách đơn
    rev = _revert_split_or_merge_order(db, "PO-100")
    db.commit()
    assert rev["deleted_synthetic_orders"] == ["TD-PO-100-01", "TD-PO-100-02"]

    # Tách lại đơn với Giá trị và Số tiền CK chỉnh sửa thủ công (dồn sang Đơn tách 1 và Đơn tách 2)
    res_custom_disc = _split_vinamilk_order(
        db,
        SplitOrderRequest(
            order_number="PO-100",
            splits=[
                SplitOrderTarget(
                    items=[
                        SplitOrderItemAllocation(
                            snapshot_id=line1.id,
                            quantity=4,
                            promo_quantity=1,
                            value_amount=45000,
                            discount_amount=8500,
                        )
                    ]
                ),
                SplitOrderTarget(
                    items=[
                        SplitOrderItemAllocation(
                            snapshot_id=line1.id,
                            quantity=6,
                            promo_quantity=1,
                            value_amount=55000,
                            discount_amount=1500,
                        )
                    ]
                ),
            ],
        ),
    )
    db.commit()
    assert res_custom_disc["new_order_numbers"] == ["TD-PO-100-01", "TD-PO-100-02"]
    listed_after = list_local_vinamilk_orders(
        from_date=date(2026, 10, 1),
        to_date=date(2026, 10, 1),
        source="sync",
        search=None,
        status=None,
        skip=0,
        limit=2000,
        db=db,
    )
    by_order_after = {row["orderNumber"]: row for row in listed_after["rows"]}
    assert by_order_after["TD-PO-100-01"]["totalValue"] == 45000.0
    assert by_order_after["TD-PO-100-01"]["totalDiscount"] == 8500.0
    assert by_order_after["TD-PO-100-02"]["totalValue"] == 55000.0
    assert by_order_after["TD-PO-100-02"]["totalDiscount"] == 1500.0

    # Hoàn tác rồi kiểm tra tự động tách phần thiếu gắn Công nợ NVBH (auto_assign_remainder_to_staff=True)
    _revert_split_or_merge_order(db, "PO-100")
    db.commit()
    res_staff_shortage = _split_vinamilk_order(
        db,
        SplitOrderRequest(
            order_number="PO-100",
            auto_assign_remainder_to_staff=True,
            splits=[
                SplitOrderTarget(
                    customer_code="000102",
                    customer_name="KH Lẻ",
                    items=[
                        SplitOrderItemAllocation(
                            snapshot_id=line1.id,
                            quantity=7,
                            promo_quantity=1,
                        )
                    ],
                )
            ],
        ),
        performed_by="ketoan.01",
    )
    db.commit()
    assert res_staff_shortage["new_order_numbers"] == ["TD-PO-100-01", "TD-PO-100-02"]
    listed_shortage = list_local_vinamilk_orders(
        from_date=date(2026, 10, 1),
        to_date=date(2026, 10, 1),
        source="sync",
        search=None,
        status=None,
        skip=0,
        limit=2000,
        db=db,
    )
    by_order_shortage = {row["orderNumber"]: row for row in listed_shortage["rows"]}
    assert by_order_shortage["TD-PO-100-01"]["_processing_status"] == "Đơn Tách"
    assert by_order_shortage["TD-PO-100-01"]["quantity"] == 7.0
    assert by_order_shortage["TD-PO-100-01"]["promotionQuantity"] == 1.0
    assert by_order_shortage["TD-PO-100-02"]["_processing_status"] == "Đơn Tách (Nợ NVBH)"
    assert by_order_shortage["TD-PO-100-02"]["quantity"] == 3.0
    assert by_order_shortage["TD-PO-100-02"]["promotionQuantity"] == 1.0
    assert by_order_shortage["TD-PO-100-02"]["totalValue"] == 30000.0
    assert by_order_shortage["TD-PO-100-02"]["totalDiscount"] == 3000.0
    assert str(by_order_shortage["TD-PO-100-02"]["customerCode"]).startswith("NVBH")

    # Hoàn tác rồi kiểm tra quy trình 2 bước: Gửi yêu cầu tách đơn -> Kế toán xác nhận (approve / reject)
    _revert_split_or_merge_order(db, "PO-100")
    db.commit()
    split_req_payload = SplitOrderRequest(
        order_number="PO-100",
        auto_assign_remainder_to_staff=True,
        splits=[
            SplitOrderTarget(
                customer_code="000102",
                customer_name="KH Lẻ",
                items=[
                    SplitOrderItemAllocation(
                        snapshot_id=line1.id,
                        quantity=6,
                        promo_quantity=1,
                        value_amount=62000,
                        discount_amount=6000,
                    )
                ],
            )
        ],
    )
    created_req = _create_split_order_request(db, split_req_payload, requested_by="sale.admin")
    assert created_req["status"] == "PENDING"
    assert created_req["requested_by"] == "sale.admin"
    assert len(created_req["preview"]["splits"]) == 2

    # Khi đang PENDING thì đơn gốc hiển thị trạng thái "Chờ KT duyệt tách" và chưa tạo đơn TD-
    listed_pending = list_local_vinamilk_orders(
        from_date=date(2026, 10, 1),
        to_date=date(2026, 10, 1),
        source="sync",
        search=None,
        status=None,
        skip=0,
        limit=2000,
        db=db,
    )
    by_order_pending = {row["orderNumber"]: row for row in listed_pending["rows"]}
    assert "TD-PO-100-01" not in by_order_pending
    assert by_order_pending["PO-100"]["_processing_status"] == "Chờ KT duyệt tách"
    assert by_order_pending["PO-100"]["_pending_split_request_id"] == created_req["id"]

    # Thử từ chối yêu cầu trước -> đơn gốc trở lại bình thường
    rejected = _reject_split_order_request(
        db,
        created_req["id"],
        reason="Sai đơn giá chiết khấu",
        reviewed_by="ketoan.01",
    )
    assert rejected["status"] == "REJECTED"
    assert rejected["rejection_reason"] == "Sai đơn giá chiết khấu"

    # Tạo lại yêu cầu mới và Kế toán bấm Duyệt
    created_req_2 = _create_split_order_request(db, split_req_payload, requested_by="sale.admin")
    pending_list = list_vinamilk_split_order_requests(status="PENDING", limit=50, db=db)
    assert pending_list["pending_count"] == 1

    approved = _approve_split_order_request(db, created_req_2["id"], reviewed_by="ketoan.01")
    assert approved["status"] == "APPROVED"
    assert approved["new_order_numbers"] == ["TD-PO-100-01", "TD-PO-100-02"]
    assert approved["performed_by"] == "sale.admin (KT duyệt: ketoan.01)"

    listed_approved = list_local_vinamilk_orders(
        from_date=date(2026, 10, 1),
        to_date=date(2026, 10, 1),
        source="sync",
        search=None,
        status=None,
        skip=0,
        limit=2000,
        db=db,
    )
    by_order_approved = {row["orderNumber"]: row for row in listed_approved["rows"]}
    assert by_order_approved["TD-PO-100-01"]["totalValue"] == 62000.0
    assert by_order_approved["TD-PO-100-01"]["_performed_by"] == "sale.admin (KT duyệt: ketoan.01)"
    assert by_order_approved["TD-PO-100-02"]["_processing_status"] == "Đơn Tách (Nợ NVBH)"
    assert by_order_approved["TD-PO-100-02"]["totalValue"] == 38000.0

    # Hoàn tác rồi kiểm tra Tách thành 1 đơn duy nhất chỉ để đổi Mã KH sang khách hàng khác
    _revert_split_or_merge_order(db, "PO-100")
    db.commit()
    with pytest.raises(HTTPException) as exc_same_cust:
        _create_split_order_request(
            db,
            SplitOrderRequest(
                order_number="PO-100",
                splits=[
                    SplitOrderTarget(
                        customer_code="000101",
                        customer_name="KH A",
                        items=[
                            SplitOrderItemAllocation(
                                snapshot_id=line1.id,
                                quantity=10,
                                promo_quantity=2,
                            )
                        ],
                    )
                ],
            ),
            requested_by="sale.admin",
        )
    assert exc_same_cust.value.status_code == 400

    req_one_order = _create_split_order_request(
        db,
        SplitOrderRequest(
            order_number="PO-100",
            splits=[
                SplitOrderTarget(
                    customer_code="000888",
                    customer_name="KH Mới Đổi Tên",
                    customer_address="99 Nguyễn Huệ",
                    items=[
                        SplitOrderItemAllocation(
                            snapshot_id=line1.id,
                            quantity=10,
                            promo_quantity=2,
                        )
                    ],
                )
            ],
        ),
        requested_by="sale.admin",
    )
    approved_one = _approve_split_order_request(db, req_one_order["id"], reviewed_by="ketoan.01")
    assert approved_one["new_order_numbers"] == ["TD-PO-100-01"]
    listed_one = list_local_vinamilk_orders(
        from_date=date(2026, 10, 1),
        to_date=date(2026, 10, 1),
        source="sync",
        search=None,
        status=None,
        skip=0,
        limit=2000,
        db=db,
    )
    by_order_one = {row["orderNumber"]: row for row in listed_one["rows"]}
    assert by_order_one["PO-100"]["_replacement_display"] == "BTT: TD-PO-100-01"
    assert by_order_one["TD-PO-100-01"]["customerCode"] == "000888"
    assert by_order_one["TD-PO-100-01"]["customerName"] == "KH Mới Đổi Tên"
    assert by_order_one["TD-PO-100-01"]["address"] == "99 Nguyễn Huệ"
    assert by_order_one["TD-PO-100-01"]["quantity"] == 10.0
    assert by_order_one["TD-PO-100-01"]["promotionQuantity"] == 2.0
    assert by_order_one["TD-PO-100-01"]["totalValue"] == 100000.0


def test_merge_orders_creates_gd_order_and_aggregates_lines(db):
    for idx, (order_no, qty, promo, val) in enumerate([
        ("PO-201", 3.0, 1.0, 30000.0),
        ("PO-202", 7.0, 2.0, 70000.0),
    ]):
        db.add(
            VinamilkOrderSnapshot(
                remote_key=f"k-merge-{idx}",
                order_number=order_no,
                customer_code="000202",
                customer_name="KH B",
                product_code="SP-02",
                product_name="Sữa Chua",
                order_created_date=date(2026, 10, 1),
                delivery_date=date(2026, 10, 1),
                warehouse_updated=True,
                synced_from=date(2026, 10, 1),
                synced_to=date(2026, 10, 1),
                raw_payload={
                    "orderNumber": order_no,
                    "customerCode": "000202",
                    "customerName": "KH B",
                    "productCode": "SP-02",
                    "productName": "Sữa Chua",
                    "promotionCode": "KM-01",
                    "quantity": qty,
                    "promotionQuantity": promo,
                    "totalValue": val,
                    "totalDiscount": 0,
                    "voucherAmount": 0,
                    "deliveryDate": "01/10/2026",
                    "Mã NVGH": f"NV0{idx + 1}",
                    "Tên NVGH": "NVGH đơn gốc",
                },
            )
        )
    db.flush()

    res = _merge_vinamilk_orders(
        db,
        MergeOrdersRequest(
            order_numbers=["PO-201", "PO-202"],
            representative_order_number="PO-201",
        ),
        performed_by="van.a",
    )
    db.commit()

    new_order_no = res["new_order_number"]
    assert new_order_no == "GD-261001-001"
    assert res["performed_by"] == "van.a"

    listed = list_local_vinamilk_orders(
        from_date=date(2026, 10, 1),
        to_date=date(2026, 10, 1),
        source="sync",
        search=None,
        status=None,
        skip=0,
        limit=2000,
        db=db,
    )
    by_order = {row["orderNumber"]: row for row in listed["rows"]}
    assert by_order[new_order_no]["_processing_status"] == "Đơn Gộp"
    assert by_order["PO-201"]["_processing_status"] == "Đã Hủy"
    assert by_order["PO-202"]["_processing_status"] == "Đã Hủy"
    assert by_order["PO-201"]["Tình trạng xuất kho"] == "Không áp dụng"
    assert by_order["PO-202"]["Tình trạng xuất kho"] == "Không áp dụng"
    assert by_order[new_order_no]["_replacement_display"] == "TT: PO-201, PO-202"
    assert by_order[new_order_no]["_performed_by"] == "van.a"
    assert by_order[new_order_no]["quantity"] == 10.0
    assert by_order[new_order_no]["promotionQuantity"] == 3.0
    assert by_order[new_order_no]["totalValue"] == 100000.0
    assert by_order[new_order_no]["NVGH"] == ""
    assert by_order["PO-201"]["_replacement_display"] == f"BTT: {new_order_no}"
    assert by_order["PO-201"]["_performed_by"] == "Hệ thống"
    assert by_order["PO-202"]["_replacement_display"] == f"BTT: {new_order_no}"
    assert by_order["PO-202"]["_performed_by"] == "Hệ thống"

    # Hoàn tác gộp đơn và kiểm tra Gộp đơn với tùy chọn thay đổi KH & NVBH khác với các đơn gộp
    _revert_split_or_merge_order(db, new_order_no)
    db.commit()

    res_custom_rep = _merge_vinamilk_orders(
        db,
        MergeOrdersRequest(
            order_numbers=["PO-201", "PO-202"],
            representative_order_number="PO-201",
            customer_code="000777",
            customer_name="KH Đại Diện Mới",
            customer_address="123 Lê Lợi",
            staff_code="NV-99",
            staff_name="Nguyễn Văn Mới",
        ),
        performed_by="ketoan.02",
    )
    db.commit()

    custom_gd_no = res_custom_rep["new_order_number"]
    listed_custom = list_local_vinamilk_orders(
        from_date=date(2026, 10, 1),
        to_date=date(2026, 10, 1),
        source="sync",
        search=None,
        status=None,
        skip=0,
        limit=2000,
        db=db,
    )
    by_order_custom = {row["orderNumber"]: row for row in listed_custom["rows"]}
    assert by_order_custom[custom_gd_no]["customerCode"] == "000777"
    assert by_order_custom[custom_gd_no]["customerName"] == "KH Đại Diện Mới"
    assert by_order_custom[custom_gd_no]["address"] == "123 Lê Lợi"
    assert by_order_custom[custom_gd_no]["staffCode"] == "NV-99"
    assert by_order_custom[custom_gd_no]["staffName"] == "Nguyễn Văn Mới"
    assert by_order_custom[custom_gd_no]["_performed_by"] == "ketoan.02"

    # Kiểm tra tài khoản không phải Admin bị chặn hoàn tác/gộp/tách đơn ngày cũ (2026-10-01 != hôm nay)
    with pytest.raises(HTTPException) as exc_non_admin_revert:
        _revert_split_or_merge_order(db, custom_gd_no, is_admin=False)
    assert exc_non_admin_revert.value.status_code == 403

    # Admin được phép hoàn tác đơn ngày cũ
    _revert_split_or_merge_order(db, custom_gd_no, is_admin=True)
    db.commit()

    # Tài khoản thường bị chặn gộp đơn ngày cũ
    with pytest.raises(HTTPException) as exc_non_admin_merge:
        _merge_vinamilk_orders(
            db,
            MergeOrdersRequest(
                order_numbers=["PO-201", "PO-202"],
                representative_order_number="PO-201",
            ),
            performed_by="sale.01",
            is_admin=False,
        )
    assert exc_non_admin_merge.value.status_code == 403


def test_migration_leaves_existing_order_states_unknown():
    engine = create_engine("sqlite://")
    metadata = sa.MetaData()
    snapshots = sa.Table(
        "vinamilk_order_snapshots",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("status", sa.String(80)),
    )
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(snapshots.insert(), [
            {"status": "Đã cập nhật kho"},
            {"status": "Đã trả"},
            {"status": "Đang giao"},
        ])

    migration_path = (
        Path(__file__).resolve().parents[1]
        / "app"
        / "db"
        / "migrations"
        / "versions"
        / "20261006_vinamilk_order_replacements.py"
    )
    spec = spec_from_file_location("vinamilk_order_replacements_migration", migration_path)
    assert spec is not None and spec.loader is not None
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)

    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
        states = connection.execute(sa.text(
            "SELECT status, warehouse_updated, returned FROM vinamilk_order_snapshots ORDER BY id"
        )).all()

    assert states == [
        ("Đã cập nhật kho", None, None),
        ("Đã trả", None, None),
        ("Đang giao", None, None),
    ]
    engine.dispose()


def test_dms_order_default_status_and_split_merge_notes(db):
    day = date(2026, 10, 1)
    # 1. Đơn đồng bộ từ DMS Vinamilk (warehouse_updated=None) & Nazzy (processing_status="NCC:NAZZY")
    db.add_all([
        VinamilkOrderSnapshot(
            remote_key="k-dms-vnm",
            order_number="PO-SYNC-1",
            customer_code="KH01",
            customer_name="KH 01",
            product_code="SP01",
            product_name="Sữa 1",
            order_created_date=day,
            delivery_date=day,
            warehouse_updated=None,
            synced_from=day,
            synced_to=day,
            raw_payload={"orderNumber": "PO-SYNC-1", "quantity": 5, "totalValue": 50000},
        ),
        VinamilkOrderSnapshot(
            remote_key="k-dms-nzy",
            order_number="NZ-SYNC-1",
            customer_code="KH02",
            customer_name="KH 02",
            product_code="SP02",
            product_name="Bánh 1",
            processing_status="NCC:NAZZY",
            order_created_date=day,
            delivery_date=day,
            warehouse_updated=None,
            synced_from=day,
            synced_to=day,
            raw_payload={"orderNumber": "NZ-SYNC-1", "Nguồn đồng bộ": "NAZZY", "quantity": 4, "totalValue": 40000},
        ),
        VinamilkOrderSnapshot(
            remote_key="k-dms-m1",
            order_number="PO-M1",
            customer_code="KH01",
            customer_name="KH 01",
            product_code="SP01",
            product_name="Sữa 1",
            order_created_date=day,
            delivery_date=day,
            synced_from=day,
            synced_to=day,
            raw_payload={"orderNumber": "PO-M1", "quantity": 2, "totalValue": 20000},
        ),
        VinamilkOrderSnapshot(
            remote_key="k-dms-m2",
            order_number="PO-M2",
            customer_code="KH01",
            customer_name="KH 01",
            product_code="SP01",
            product_name="Sữa 1",
            order_created_date=day,
            delivery_date=day,
            synced_from=day,
            synced_to=day,
            raw_payload={"orderNumber": "PO-M2", "quantity": 3, "totalValue": 30000},
        ),
    ])
    db.flush()

    # Mặc định đơn đồng bộ từ DMS có trạng thái "Đã duyệt đơn" và không có ghi chú
    initial_res = list_local_vinamilk_orders(
        from_date=day, to_date=day, source="sync", search=None, status=None, skip=0, limit=2000, db=db
    )
    initial_by_num = {r["orderNumber"]: r for r in initial_res["rows"]}
    assert initial_by_num["PO-SYNC-1"]["_processing_status"] == "Đã duyệt đơn"
    assert initial_by_num["PO-SYNC-1"]["_order_note"] is None
    assert initial_by_num["NZ-SYNC-1"]["_processing_status"] == "Đã duyệt đơn"
    assert initial_by_num["NZ-SYNC-1"]["_order_note"] is None

    # Tách PO-SYNC-1 thành 2 đơn
    split_res = _split_vinamilk_order(
        db,
        SplitOrderRequest(
            order_number="PO-SYNC-1",
            splits=[
                SplitOrderTarget(
                    customer_code="KH01",
                    customer_name="KH 01",
                    items=[SplitOrderItemAllocation(snapshot_id=initial_by_num["PO-SYNC-1"]["_local_id"], quantity=2)],
                ),
                SplitOrderTarget(
                    customer_code="KH02",
                    customer_name="KH 02",
                    items=[SplitOrderItemAllocation(snapshot_id=initial_by_num["PO-SYNC-1"]["_local_id"], quantity=3)],
                ),
            ],
        ),
    )
    split_nums = split_res["new_order_numbers"]

    # Gộp PO-M1 và PO-M2 thành 1 đơn gộp
    merge_res = _merge_vinamilk_orders(
        db,
        MergeOrdersRequest(
            order_numbers=["PO-M1", "PO-M2"],
            representative_order_number="PO-M1",
        ),
    )
    merged_num = merge_res["new_order_number"]

    after_res = list_local_vinamilk_orders(
        from_date=day, to_date=day, source="sync", search=None, status=None, skip=0, limit=2000, db=db
    )
    after_by_num = {r["orderNumber"]: r for r in after_res["rows"]}

    # Đơn gốc bị tách -> Đã Hủy + Ghi chú liệt kê các đơn tách
    assert after_by_num["PO-SYNC-1"]["_processing_status"] == "Đã Hủy"
    assert after_by_num["PO-SYNC-1"]["_order_note"] == f"Đã tách thành: {', '.join(split_nums)}"
    for sn in split_nums:
        assert after_by_num[sn]["_processing_status"] == "Đơn Tách"
        assert after_by_num[sn]["_order_note"] == "Tách từ đơn: PO-SYNC-1"

    # Đơn gốc bị gộp -> Đã Hủy + Ghi chú trỏ tới đơn gộp; Đơn mới -> Đơn Gộp + Ghi chú liệt kê đơn gốc
    assert after_by_num["PO-M1"]["_processing_status"] == "Đã Hủy"
    assert after_by_num["PO-M1"]["_order_note"] == f"Đã gộp vào đơn: {merged_num}"
    assert after_by_num["PO-M2"]["_processing_status"] == "Đã Hủy"
    assert after_by_num["PO-M2"]["_order_note"] == f"Đã gộp vào đơn: {merged_num}"
    assert after_by_num[merged_num]["_processing_status"] == "Đơn Gộp"
    assert after_by_num[merged_num]["_order_note"] == "Gộp từ đơn: PO-M1, PO-M2"


def _add_mobile_manual_order(
    db: Session,
    order_number: str,
    *,
    customer_code: str = "KH-MOBILE",
    order_date: date = date(2026, 10, 1),
    product_code: str = "SKU-1",
    quantity: float = 10,
) -> VinamilkOrderSnapshot:
    row = VinamilkOrderSnapshot(
        remote_key=f"manual-{order_number}",
        order_number=order_number,
        customer_code=customer_code,
        customer_name="Khách hàng mobile",
        product_code=product_code,
        product_name=product_code,
        status="Đơn Tự Tạo",
        processing_status="Đơn Tự Tạo",
        is_synthetic=True,
        order_created_date=order_date,
        synced_from=order_date,
        synced_to=order_date,
        raw_payload={
            "_manual_order": True,
            "Mã NPP": "NPP01",
            "Trạng thái tạo đơn": "001-Xuất hàng",
            "Số lượng": quantity,
            "Số lượng KM": 0,
            "Giá trị": quantity * 100,
            "Số tiền CK": 0,
            "Giảm giá voucher": 0,
            "Mã KH": customer_code,
            "Tên KH": "Khách hàng mobile",
        },
    )
    db.add(row)
    db.flush()
    return row


def test_mobile_manual_order_can_be_split_and_generated_children_cannot_be_split_again(db):
    source = _add_mobile_manual_order(db, "TC-261001-001")

    result = _split_vinamilk_order(
        db,
        SplitOrderRequest(
            order_number=source.order_number,
            splits=[
                SplitOrderTarget(
                    customer_code=source.customer_code,
                    items=[SplitOrderItemAllocation(snapshot_id=source.id, quantity=4)],
                ),
                SplitOrderTarget(
                    customer_code=source.customer_code,
                    items=[SplitOrderItemAllocation(snapshot_id=source.id, quantity=6)],
                ),
            ],
        ),
    )

    children = db.query(VinamilkOrderSnapshot).filter(
        VinamilkOrderSnapshot.order_number.in_(result["new_order_numbers"])
    ).all()
    assert len(children) == 2
    assert all(row.raw_payload.get("_manual_order") is not True for row in children)
    assert all(row.raw_payload.get("_split_from_manual_order") is True for row in children)

    with pytest.raises(HTTPException) as exc_info:
        _split_vinamilk_order(
            db,
            SplitOrderRequest(
                order_number=result["new_order_numbers"][0],
                splits=[
                    SplitOrderTarget(
                        customer_code=source.customer_code,
                        items=[SplitOrderItemAllocation(snapshot_id=children[0].id, quantity=2)],
                    ),
                    SplitOrderTarget(
                        customer_code=source.customer_code,
                        items=[SplitOrderItemAllocation(snapshot_id=children[0].id, quantity=2)],
                    ),
                ],
            ),
        )
    assert exc_info.value.status_code == 400


def test_mobile_manual_split_request_can_be_approved(db):
    source = _add_mobile_manual_order(
        db,
        "TC-MOBILE-TODAY",
        order_date=_today_vn(),
    )
    request = _create_split_order_request(
        db,
        SplitOrderRequest(
            order_number=source.order_number,
            splits=[
                SplitOrderTarget(
                    customer_code=source.customer_code,
                    items=[SplitOrderItemAllocation(snapshot_id=source.id, quantity=4)],
                ),
                SplitOrderTarget(
                    customer_code=source.customer_code,
                    items=[SplitOrderItemAllocation(snapshot_id=source.id, quantity=6)],
                ),
            ],
        ),
        requested_by="mobile.sales",
        is_admin=False,
    )
    assert request["status"] == "PENDING"

    approved = _approve_split_order_request(
        db,
        request["id"],
        reviewed_by="accountant",
        is_admin=False,
    )
    assert approved["status"] == "APPROVED"
    assert len(approved["new_order_numbers"]) == 2


def test_mobile_manual_orders_can_merge_only_for_same_customer_date_and_order_type(db):
    first = _add_mobile_manual_order(db, "TC-261001-101", product_code="SKU-1")
    second = _add_mobile_manual_order(db, "TC-261001-102", product_code="SKU-2")

    result = _merge_vinamilk_orders(
        db,
        MergeOrdersRequest(
            order_numbers=[first.order_number, second.order_number],
            representative_order_number=first.order_number,
        ),
    )
    merged = db.query(VinamilkOrderSnapshot).filter_by(order_number=result["new_order_number"]).all()
    assert len(merged) == 2
    assert all(row.raw_payload.get("_manual_order") is not True for row in merged)
    assert all(row.raw_payload.get("_merged_from_manual_order") is True for row in merged)


def test_mobile_manual_merge_rejects_mixed_customer_and_external_orders(db):
    first = _add_mobile_manual_order(db, "TC-261001-201")
    other_customer = _add_mobile_manual_order(db, "TC-261001-202", customer_code="KH-OTHER")
    other_date = _add_mobile_manual_order(
        db,
        "TC-261002-203",
        order_date=date(2026, 10, 2),
    )
    other_type = _add_mobile_manual_order(db, "TC-261001-204")
    other_type.raw_payload["Trạng thái tạo đơn"] = "002-Dương Số"
    external = VinamilkOrderSnapshot(
        remote_key="external-mobile-merge",
        order_number="VM-EXTERNAL",
        customer_code=first.customer_code,
        product_code="SKU-3",
        order_created_date=first.order_created_date,
        synced_from=first.order_created_date,
        synced_to=first.order_created_date,
        raw_payload={"quantity": 1},
    )
    db.add(external)
    db.flush()

    with pytest.raises(HTTPException) as exc_info:
        _merge_vinamilk_orders(
            db,
            MergeOrdersRequest(order_numbers=[first.order_number, other_customer.order_number]),
        )
    assert exc_info.value.status_code == 400

    with pytest.raises(HTTPException) as exc_info:
        _merge_vinamilk_orders(
            db,
            MergeOrdersRequest(order_numbers=[first.order_number, external.order_number]),
        )
    assert exc_info.value.status_code == 400

    with pytest.raises(HTTPException) as exc_info:
        _merge_vinamilk_orders(
            db,
            MergeOrdersRequest(order_numbers=[first.order_number, other_date.order_number]),
        )
    assert exc_info.value.status_code == 400

    with pytest.raises(HTTPException) as exc_info:
        _merge_vinamilk_orders(
            db,
            MergeOrdersRequest(order_numbers=[first.order_number, other_type.order_number]),
        )
    assert exc_info.value.status_code == 400

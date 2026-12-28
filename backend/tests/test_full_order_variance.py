from datetime import date, datetime, timezone
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.v1.endpoints.sync import (
    FullOrderVarianceRequest,
    VarianceReturnLine,
    _full_order_variance,
    ReverseVarianceRequest,
    _revert_split_or_merge_order,
    list_open_negative_variance_orders,
    reverse_variance_order_endpoint,
    get_vinamilk_order_variance_summary,
)
from app.core.database import Base
from app.models.customer import Store
from app.models.inventory import DeliveryOrder
from app.models.product import DistributorProduct, Product, ProductCategory, ProductUnit
from app.models.user import AuditLog, User
from app.models.vinamilk import VinamilkOrderSnapshot
from app.services.delivery_order_service import create_dos_from_orders


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    cat = ProductCategory(code="CAT1", name="Sua")
    unit = ProductUnit(code="HOP", name="Hop")
    session.add_all([cat, unit])
    session.flush()

    store = Store(code="KH01", name="Cua Hang A", address="123 Duong A")
    prod = Product(sku="SP01", name="Sua Tuoi 1L", category_id=cat.id, unit_id=unit.id, boxes_per_carton=12)
    session.add_all([store, prod, DistributorProduct(distributor_sku="SP01", distributor_product_name="Sua Tuoi 1L", boxes_per_carton=12, unit="HOP", unit_price=100000, status="active")])
    session.flush()

    today = date.today()
    snap = VinamilkOrderSnapshot(
        remote_key="rk-so-100",
        order_number="SO-100",
        customer_code="KH01",
        customer_name="Cua Hang A",
        product_code="SP01",
        product_name="Sua Tuoi 1L",
        status="Đã duyệt kho",
        processing_status="Đã duyệt kho",
        order_created_date=today,
        delivery_date=today,
        synced_from=today,
        synced_to=today,
        synced_at=datetime.now(timezone.utc),
        raw_payload={
            "Số đơn hàng": "SO-100",
            "Mã KH": "KH01",
            "Tên KH": "Cua Hang A",
            "Địa chỉ": "123 Duong A",
            "Mã SP": "SP01",
            "Tên SP": "Sua Tuoi 1L",
            "Số lượng": "10",
            "Số lượng KM": "2",
            "Giá trị": "1000000",
            "Số tiền CK": "50000",
        },
    )
    session.add(snap)
    session.commit()

    yield session
    session.close()


def test_full_order_return_positive_then_return_negative_nets_to_zero(db):
    # Tạo DO DRAFT cho đơn gốc SO-100
    dos_initial = create_dos_from_orders(db, order_numbers=["SO-100"], auto_merge_by_store=False, created_by="admin")
    assert len(dos_initial) == 1
    assert dos_initial[0].status == "DRAFT"

    # 1. Trả Dương kho nguyên đơn (không xuất kho, hủy DO DRAFT, ghi -12 SP vào sổ NVBH)
    res_pos = _full_order_variance(
        db,
        FullOrderVarianceRequest(
            source_order_number="SO-100",
            mode="RETURN_POSITIVE",
            staff_code="NV01",
            staff_name="Nguyen Van A",
            note="Tra duong kho nguyen don",
        ),
        performed_by="admin",
        is_admin=True,
    )
    assert res_pos["mode"] == "RETURN_POSITIVE"
    assert res_pos["delivery_order_number"] is None
    assert res_pos["variance_order_number"] == "AD-SO-100"
    assert res_pos["total_variance_qty"] == -12.0
    assert res_pos["total_variance_amount"] == -950000.0

    # DO DRAFT cũ phải bị hủy
    db.expire_all()
    orig_do = db.get(DeliveryOrder, dos_initial[0].id)
    assert orig_do.status == "CANCELLED"

    # Kiểm tra Sổ Âm_Dương đang là -12 SP
    dummy_user = User(username="admin")
    summary1 = get_vinamilk_order_variance_summary(performed_by=None, date_from=None, date_to=None, db=db, current_user=dummy_user)
    assert summary1["total_net_variance_qty"] == -12.0
    assert summary1["total_net_variance_amount"] == -950000.0
    assert summary1["employees"][0]["history"][0]["is_returned"] is False

    # 2. Trả Âm kho nguyên đơn từ AD-SO-100 -> tạo DO xuất bù + ghi +12 SP để sổ về 0
    res_neg = _full_order_variance(
        db,
        FullOrderVarianceRequest(
            source_order_number="AD-SO-100",
            mode="RETURN_NEGATIVE",
            note="Xuat bu tra am kho nguyen don",
        ),
        performed_by="admin",
        is_admin=True,
    )
    assert res_neg["mode"] == "RETURN_NEGATIVE"
    assert res_neg["delivery_order_number"] == "TRA-AD-SO-100"
    assert res_neg["variance_order_number"] == "AD-TRA-AD-SO-100"
    assert res_neg["total_variance_qty"] == 12.0
    assert res_neg["total_variance_amount"] == 950000.0

    # Đã tự động tạo DO DRAFT cho đơn xuất bù TRA-AD-SO-100
    active_dos = db.scalars(select(DeliveryOrder).where(DeliveryOrder.status == "DRAFT")).all()
    assert len(active_dos) == 1
    assert active_dos[0].customer_code == "KH01"
    assert active_dos[0].total_qty == 12

    # Sổ Âm_Dương cấn trừ về đúng 0
    summary2 = get_vinamilk_order_variance_summary(performed_by=None, date_from=None, date_to=None, db=db, current_user=dummy_user)
    assert summary2["total_net_variance_qty"] == 0.0
    assert summary2["total_net_variance_amount"] == 0.0
    hist_ad = [h for h in summary2["employees"][0]["history"] if h["order_number"] == "AD-SO-100"][0]
    assert hist_ad["is_returned"] is True

    # Không cho bấm Trả Âm kho lần 2 trên cùng đơn AD-SO-100
    with pytest.raises(HTTPException) as exc_dup:
        _full_order_variance(
            db,
            FullOrderVarianceRequest(source_order_number="AD-SO-100", mode="RETURN_NEGATIVE"),
            performed_by="admin",
            is_admin=True,
        )
    assert exc_dup.value.status_code == 400

    # 3. Hoàn tác Trả Âm kho -> xóa TRA-AD-SO-100 & AD-TRA-AD-SO-100, hủy DO xuất bù, sổ quay lại -12
    undo_res = _revert_split_or_merge_order(db, "TRA-AD-SO-100", is_admin=True)
    assert "TRA-AD-SO-100" in undo_res["deleted_synthetic_orders"]
    assert "AD-TRA-AD-SO-100" in undo_res["deleted_synthetic_orders"]
    db.expire_all()
    summary3 = get_vinamilk_order_variance_summary(performed_by=None, date_from=None, date_to=None, db=db, current_user=dummy_user)
    assert summary3["total_net_variance_qty"] == -12.0
    active_dos_after_undo = db.scalars(select(DeliveryOrder).where(DeliveryOrder.status == "DRAFT")).all()
    assert len(active_dos_after_undo) == 0


def test_reverse_variance_requires_admin_and_writes_audit(db):
    _full_order_variance(
        db,
        FullOrderVarianceRequest(source_order_number="SO-100", mode="RETURN_POSITIVE", staff_code="NV01", staff_name="A"),
        performed_by="admin",
        is_admin=True,
    )
    staff = User(username="nvbh")
    admin = User(username="admin")

    assert list_open_negative_variance_orders(limit=50, db=db, current_user=staff)["can_reverse"] is False
    assert list_open_negative_variance_orders(limit=50, db=db, current_user=admin)["can_reverse"] is True

    with pytest.raises(HTTPException) as exc:
        reverse_variance_order_endpoint(
            ReverseVarianceRequest(variance_order_number="AD-SO-100"), db=db, current_user=staff
        )
    assert exc.value.status_code == 403

    res = reverse_variance_order_endpoint(
        ReverseVarianceRequest(variance_order_number="AD-SO-100", reason="nhap nham"), db=db, current_user=admin
    )
    assert res["reversed"] is True
    assert db.scalars(select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.order_number == "AD-SO-100")).all() == []
    log = db.scalars(select(AuditLog).where(AuditLog.resource == "variance_order")).one()
    assert log.resource_id == "AD-SO-100" and "nhap nham" in log.path


def test_partial_return_negative_tracks_remaining_and_reverses_only_its_pair(db):
    admin = User(username="admin")
    _full_order_variance(
        db,
        FullOrderVarianceRequest(source_order_number="SO-100", mode="RETURN_POSITIVE", staff_code="NV01", staff_name="A"),
        performed_by="admin",
        is_admin=True,
    )
    line = db.scalars(select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.order_number == "AD-SO-100")).one()

    with pytest.raises(HTTPException) as exc:
        _full_order_variance(
            db,
            FullOrderVarianceRequest(
                source_order_number="AD-SO-100",
                mode="RETURN_NEGATIVE",
                lines=[VarianceReturnLine(snapshot_id=line.id, quantity=11)],
            ),
            performed_by="admin",
            is_admin=True,
        )
    assert exc.value.status_code == 400

    r1 = _full_order_variance(
        db,
        FullOrderVarianceRequest(
            source_order_number="AD-SO-100",
            mode="RETURN_NEGATIVE",
            lines=[VarianceReturnLine(snapshot_id=line.id, quantity=4)],
        ),
        performed_by="admin",
        is_admin=True,
    )
    assert r1["total_variance_qty"] == 4.0
    assert r1["total_variance_amount"] == pytest.approx(950000.0 * 4 / 12, abs=0.01)

    info = list_open_negative_variance_orders(limit=50, db=db, current_user=admin)
    open_order = next(o for o in info["open_negative_orders"] if o["orderNumber"] == "AD-SO-100")
    assert open_order["items"][0]["remainingQuantity"] == 6.0
    assert open_order["items"][0]["remainingPromoQuantity"] == 2.0

    r2 = _full_order_variance(
        db,
        FullOrderVarianceRequest(source_order_number="AD-SO-100", mode="RETURN_NEGATIVE"),
        performed_by="admin",
        is_admin=True,
    )
    assert r2["total_variance_qty"] == 8.0
    assert r2["variance_order_number"] != r1["variance_order_number"]

    info = list_open_negative_variance_orders(limit=50, db=db, current_user=admin)
    assert all(o["orderNumber"] != "AD-SO-100" for o in info["open_negative_orders"])

    with pytest.raises(HTTPException):
        _full_order_variance(
            db,
            FullOrderVarianceRequest(source_order_number="AD-SO-100", mode="RETURN_NEGATIVE"),
            performed_by="admin",
            is_admin=True,
        )

    res = reverse_variance_order_endpoint(
        ReverseVarianceRequest(variance_order_number=r2["variance_order_number"]), db=db, current_user=admin
    )
    assert res["deleted_orders"] == [r2["variance_order_number"], r2["delivery_order_number"]]
    assert db.scalars(
        select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.order_number == r1["variance_order_number"])
    ).all()
    info = list_open_negative_variance_orders(limit=50, db=db, current_user=admin)
    assert any(o["orderNumber"] == "AD-SO-100" for o in info["open_negative_orders"])

from datetime import date, datetime
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.v1.endpoints.sync import (
    SplitOrderItemAllocation,
    SplitOrderRequest,
    SplitOrderTarget,
    _split_vinamilk_order,
    get_vinamilk_order_variance_summary,
)
from app.api.v1.endpoints.sync import _today_vn
from app.core.database import Base
from app.models.product import DistributorProduct
from app.models.inventory import DeliveryOrder, DeliveryOrderSource
from app.models.vinamilk import VinamilkOrderSnapshot


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    try:
        today_str = _today_vn().isoformat()
        snap1 = VinamilkOrderSnapshot(
            remote_key="TEST-SO-100",
            order_number="SO-100",
            customer_code="KH01",
            customer_name="Cua Hang 01",
            product_code="SP01",
            product_name="Sua Tuoi 1L",
            status="Mới tạo",
            order_created_date=_today_vn(),
            synced_from=_today_vn(),
            synced_to=_today_vn(),
            synced_at=datetime.utcnow(),
            raw_payload={
                "Số đơn hàng": "SO-100",
                "Mã KH": "KH01",
                "Tên KH": "Cua Hang 01",
                "Số lượng": "100",
                "Số lượng KM": "0",
                "Giá trị": "10000000",
                "Số tiền CK": "0",
                "Ngày đơn": today_str,
            },
        )
        snap2 = VinamilkOrderSnapshot(
            remote_key="TEST-SO-200",
            order_number="SO-200",
            customer_code="KH02",
            customer_name="Cua Hang 02",
            product_code="SP01",
            product_name="Sua Tuoi 1L",
            status="Mới tạo",
            order_created_date=_today_vn(),
            synced_from=_today_vn(),
            synced_to=_today_vn(),
            synced_at=datetime.utcnow(),
            raw_payload={
                "Số đơn hàng": "SO-200",
                "Mã KH": "KH02",
                "Tên KH": "Cua Hang 02",
                "Số lượng": "60",
                "Số lượng KM": "0",
                "Giá trị": "6000000",
                "Số tiền CK": "0",
                "Ngày đơn": today_str,
            },
        )
        session.add(DistributorProduct(distributor_sku="SP01", distributor_product_name="Sua Tuoi 1L", boxes_per_carton=1, unit="HOP", unit_price=100000, status="active"))
        session.add_all([snap1, snap2])
        session.commit()
        yield session, {"snap1": snap1, "snap2": snap2}
    finally:
        session.close()


def test_split_order_am_duong_accumulates_and_skips_do(db_session):
    session, ctx = db_session

    # 1. Đơn gốc 100 thùng, NVBH tách giao thực tế 60 thùng -> Âm -40 thùng
    res1 = _split_vinamilk_order(
        session,
        SplitOrderRequest(
            order_number="SO-100",
            allow_variance_remainder=True,
            splits=[
                SplitOrderTarget(
                    customer_code="KH01",
                    customer_name="Cua Hang 01",
                    items=[SplitOrderItemAllocation(snapshot_id=ctx["snap1"].id, quantity=60)],
                )
            ],
        ),
        performed_by="nvbh01",
        is_admin=False,
    )
    assert len(res1["new_order_numbers"]) == 2
    child_snaps_1 = session.scalars(
        select(VinamilkOrderSnapshot).where(
            VinamilkOrderSnapshot.order_number.in_(res1["new_order_numbers"])
        )
    ).all()
    statuses_1 = {s.status for s in child_snaps_1}
    assert "Đã duyệt kho" in statuses_1
    assert "Đơn Âm_Dương" in statuses_1

    var_order_1 = next(s for s in child_snaps_1 if s.status == "Đơn Âm_Dương")
    assert var_order_1.performed_by == "nvbh01"
    assert var_order_1.raw_payload["_variance_qty"] == -40.0
    assert float(var_order_1.raw_payload["Giá trị"]) == -4000000.0

    # Đơn Âm_Dương KHÔNG được tạo Lệnh Giao Hàng (DO)
    var_do_sources = session.scalars(
        select(DeliveryOrderSource).where(DeliveryOrderSource.order_number == var_order_1.order_number)
    ).all()
    assert len(var_do_sources) == 0

    # Kiểm tra sổ tích lũy NVBH nvbh01 đang là -40
    summary1 = get_vinamilk_order_variance_summary(performed_by="nvbh01", db=session)
    assert summary1["total_variance_orders"] == 1
    assert summary1["total_net_variance_qty"] == -40.0

    # 2. Đơn gốc 60 thùng, NVBH tách giao thực tế 100 thùng -> Dương +40 thùng
    res2 = _split_vinamilk_order(
        session,
        SplitOrderRequest(
            order_number="SO-200",
            allow_variance_remainder=True,
            splits=[
                SplitOrderTarget(
                    customer_code="KH02",
                    customer_name="Cua Hang 02",
                    items=[SplitOrderItemAllocation(snapshot_id=ctx["snap2"].id, quantity=100)],
                )
            ],
        ),
        performed_by="nvbh01",
        is_admin=False,
    )
    child_snaps_2 = session.scalars(
        select(VinamilkOrderSnapshot).where(
            VinamilkOrderSnapshot.order_number.in_(res2["new_order_numbers"])
        )
    ).all()
    var_order_2 = next(s for s in child_snaps_2 if s.status == "Đơn Âm_Dương")
    assert var_order_2.raw_payload["_variance_qty"] == 40.0

    # Kiểm tra sổ tích lũy NVBH nvbh01 tự động triệt tiêu: -40 + 40 = 0
    summary2 = get_vinamilk_order_variance_summary(performed_by="nvbh01", db=session)
    assert summary2["total_variance_orders"] == 2
    assert summary2["total_net_variance_qty"] == 0.0

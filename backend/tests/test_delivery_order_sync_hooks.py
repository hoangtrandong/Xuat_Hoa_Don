from datetime import date
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.inventory import DeliveryOrder
from app.models.product import Product, ProductCategory, ProductUnit
from app.models.vinamilk import VinamilkOrderSnapshot
from app.services.delivery_order_service import (
    auto_create_dos_for_orders,
    ensure_orders_not_dispatched_in_do,
    sync_dos_after_split_or_merge,
    sync_draft_dos_from_snapshots,
)


def _make_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return engine, SessionLocal()


def _seed_product(db, sku: str = "SP01", name: str = "Sữa tươi 180ml") -> Product:
    cat = ProductCategory(code="CAT1", name="Sữa")
    unit = ProductUnit(code="HOP", name="Hộp")
    db.add_all([cat, unit])
    db.flush()
    prod = Product(sku=sku, name=name, category_id=cat.id, unit_id=unit.id, boxes_per_carton=48)
    db.add(prod)
    db.flush()
    return prod


def test_resync_updates_and_cancels_draft_do_and_warns_assigned_do():
    engine, db = _make_db()
    try:
        _seed_product(db)

        today = date.today()
        snap = VinamilkOrderSnapshot(
            remote_key="ord-1-sp01",
            order_number="ORD-001",
            customer_code="KH01",
            customer_name="Tạp Hóa A",
            product_code="SP01",
            product_name="Sữa tươi 180ml",
            status="Đã duyệt",
            order_created_date=today,
            synced_from=today,
            synced_to=today,
            raw_payload={"Số lượng": 10, "Thành tiền": 100000, "Giá trị": 100000},
        )
        db.add(snap)
        db.commit()

        created = auto_create_dos_for_orders(db, ["ORD-001"], only_recent_days=2, commit=True)
        assert len(created) == 1
        do_id = created[0].id
        assert created[0].total_qty == 10
        assert created[0].total_amount == 100000.0

        # 1. Re-sync đổi SL từ 10 -> 25 và thành tiền -> 250000 => DO DRAFT tự cập nhật
        snap.raw_payload = {"Số lượng": 25, "Thành tiền": 250000, "Giá trị": 250000}
        db.commit()
        res = sync_draft_dos_from_snapshots(db, ["ORD-001"], commit=True)
        assert res["updated"] == 1
        do_obj = db.get(DeliveryOrder, do_id)
        assert do_obj.total_qty == 25
        assert do_obj.total_amount == 250000.0
        assert do_obj.status == "DRAFT"

        # 2. Chuyển DO sang ASSIGNED (đã gửi kho), sau đó DMS đổi SL -> không sửa ngầm mà gắn cảnh báo
        do_obj.status = "ASSIGNED"
        db.commit()
        snap.raw_payload = {"Số lượng": 30, "Thành tiền": 300000, "Giá trị": 300000}
        db.commit()
        res_warn = sync_draft_dos_from_snapshots(db, ["ORD-001"], commit=True)
        assert res_warn["warned"] == 1
        db.refresh(do_obj)
        assert do_obj.total_qty == 25  # giữ nguyên số lượng đã điều phối
        assert "Cảnh báo: Đơn DMS thay đổi sau khi điều phối" in (do_obj.note or "")

        # 3. Chặn tách/gộp đơn đã nằm trong DO ASSIGNED
        with pytest.raises(ValueError, match="đã được điều phối"):
            ensure_orders_not_dispatched_in_do(db, ["ORD-001"], action_label="tách/gộp đơn")

        # 4. Nếu DO quay lại DRAFT và đơn DMS bị hủy -> tự động hủy DO DRAFT
        do_obj.status = "DRAFT"
        snap.status = "Đã hủy"
        db.commit()
        res_cancel = sync_draft_dos_from_snapshots(db, ["ORD-001"], commit=True)
        assert res_cancel["cancelled"] == 1
        db.refresh(do_obj)
        assert do_obj.status == "CANCELLED"
    finally:
        db.close()
        engine.dispose()


def test_split_cancels_old_draft_do_and_creates_new_child_dos():
    engine, db = _make_db()
    try:
        _seed_product(db)

        today = date.today()
        db.add(VinamilkOrderSnapshot(
            remote_key="orig-1",
            order_number="ORD-100",
            customer_code="KH01",
            customer_name="Tạp Hóa A",
            product_code="SP01",
            product_name="Sữa tươi 180ml",
            status="Đã duyệt",
            order_created_date=today,
            synced_from=today,
            synced_to=today,
            raw_payload={"Số lượng": 20, "Thành tiền": 200000, "Giá trị": 200000},
        ))
        db.commit()

        orig_dos = auto_create_dos_for_orders(db, ["ORD-100"], only_recent_days=2, commit=True)
        assert len(orig_dos) == 1
        orig_do_id = orig_dos[0].id

        # Giả lập sau khi tách ORD-100 thành ORD-100-T1 (SL 12) và ORD-100-T2 (SL 8)
        db.add_all([
            VinamilkOrderSnapshot(
                remote_key="split-t1",
                order_number="ORD-100-T1",
                customer_code="KH01",
                customer_name="Tạp Hóa A",
                product_code="SP01",
                product_name="Sữa tươi 180ml",
                status="Đơn Tách",
                is_synthetic=True,
                order_created_date=today,
                synced_from=today,
                synced_to=today,
                raw_payload={"Số lượng": 12, "Thành tiền": 120000, "Giá trị": 120000},
            ),
            VinamilkOrderSnapshot(
                remote_key="split-t2",
                order_number="ORD-100-T2",
                customer_code="KH01",
                customer_name="Tạp Hóa A",
                product_code="SP01",
                product_name="Sữa tươi 180ml",
                status="Đơn Tách",
                is_synthetic=True,
                order_created_date=today,
                synced_from=today,
                synced_to=today,
                raw_payload={"Số lượng": 8, "Thành tiền": 80000, "Giá trị": 80000},
            ),
        ])
        db.commit()

        sync_res = sync_dos_after_split_or_merge(
            db,
            old_order_numbers=["ORD-100"],
            new_order_numbers=["ORD-100-T1", "ORD-100-T2"],
            reason="Tách đơn ORD-100",
            commit=True,
        )
        assert sync_res["cancelled_old"] == 1
        assert sync_res["created_new"] == 2
        assert db.get(DeliveryOrder, orig_do_id).status == "CANCELLED"

        active_dos = db.scalars(select(DeliveryOrder).where(DeliveryOrder.status == "DRAFT")).all()
        assert len(active_dos) == 2
        assert sorted(d.total_qty for d in active_dos) == [8, 12]
    finally:
        db.close()
        engine.dispose()

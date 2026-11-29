from datetime import date
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.auth import require_admin_or_accountant, require_super_admin
from app.core.database import Base
from app.models.multi_tenant_invoice import Distributor, DistributorSupplierConfig
from app.models.user import AuditLog
from app.models.vinamilk import VinamilkOrderSnapshot
from app.services.accounting_period_service import (
    ensure_period_not_locked,
    list_periods_for_year,
    lock_period,
    unlock_period,
)
from app.api.v1.endpoints.sync import list_local_vinamilk_orders


def _make_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return engine, SessionLocal()


def test_p0_1_sensitive_rbac_guards():
    staff_user = SimpleNamespace(
        id=1, username="nv01", distributor_id=1, roles=[SimpleNamespace(name="staff")]
    )
    accountant_user = SimpleNamespace(
        id=2, username="kt01", distributor_id=1, roles=[SimpleNamespace(name="accountant")]
    )
    super_admin = SimpleNamespace(
        id=3, username="admin", distributor_id=None, roles=[SimpleNamespace(name="admin")]
    )

    with pytest.raises(HTTPException) as exc1:
        require_admin_or_accountant(staff_user)
    assert exc1.value.status_code == 403

    assert require_admin_or_accountant(accountant_user) is accountant_user

    with pytest.raises(HTTPException) as exc2:
        require_super_admin(accountant_user)
    assert exc2.value.status_code == 403

    assert require_super_admin(super_admin) is super_admin


def test_p0_2_accounting_period_lock_unlock_and_audit_log():
    engine, db = _make_db()
    try:
        dist = Distributor(code="NPP-MAIGOLD", name="NPP Mai Gold", tax_code="0100000099")
        db.add(dist)
        db.commit()

        accountant = SimpleNamespace(
            id=2, username="ketoan_mg", distributor_id=dist.id, roles=[SimpleNamespace(name="accountant")]
        )
        super_admin = SimpleNamespace(
            id=1, username="admin", distributor_id=None, roles=[SimpleNamespace(name="admin")]
        )

        # Trước khi khóa -> thao tác bình thường
        ensure_period_not_locked(db, date(2026, 10, 15), distributor_id=dist.id)

        # Khóa kỳ 10/2026
        locked = lock_period(
            db,
            year=2026,
            month=10,
            distributor_id=dist.id,
            company_id=None,
            actor=accountant,
            note="Đã chốt tờ khai tháng 10",
        )
        assert locked.is_locked is True

        # Chứng từ trong tháng 10/2026 bị chặn HTTP 423 Locked
        with pytest.raises(HTTPException) as exc:
            ensure_period_not_locked(
                db, date(2026, 10, 20), distributor_id=dist.id, action_label="phát hành HĐĐT"
            )
        assert exc.value.status_code == 423

        # Tháng 11/2026 không bị ảnh hưởng
        ensure_period_not_locked(db, date(2026, 11, 5), distributor_id=dist.id)

        # Mở khóa bắt buộc lý do >= 5 ký tự
        with pytest.raises(HTTPException) as exc_short:
            unlock_period(
                db, year=2026, month=10, distributor_id=dist.id, company_id=None,
                actor=super_admin, unlock_reason="ok",
            )
        assert exc_short.value.status_code == 400

        unlocked = unlock_period(
            db, year=2026, month=10, distributor_id=dist.id, company_id=None,
            actor=super_admin, unlock_reason="Điều chỉnh hóa đơn sai MST theo yêu cầu KTT",
        )
        assert unlocked.is_locked is False

        # Đã ghi đủ 2 dòng AuditLog (lock + unlock)
        logs = db.scalars(select(AuditLog).where(AuditLog.resource == "accounting-periods")).all()
        assert len(logs) == 2
        assert {l.action for l in logs} == {"lock_period", "unlock_period"}

        # Kiểm tra API trả về 12 tháng
        year_data = list_periods_for_year(db, year=2026, distributor_id=dist.id)
        assert len(year_data["months"]) == 12
        assert year_data["months"][9]["unlocked_by"] == "admin"
    finally:
        db.close()
        engine.dispose()


def test_p0_3_indexed_distributor_code_and_sync_source_filtering():
    engine, db = _make_db()
    try:
        dist = Distributor(code="NPP-MAIGOLD", name="NPP Mai Gold", tax_code="0100000099")
        db.add(dist)
        db.flush()
        db.add(DistributorSupplierConfig(
            distributor_id=dist.id, supplier_code="GAUDO", supplier_name="Gấu Đỏ", connector_type="REST_API"
        ))
        db.add_all([
            VinamilkOrderSnapshot(
                remote_key="gd-indexed-1",
                order_number="GD-001",
                order_created_date=date(2026, 11, 29),
                synced_from=date(2026, 11, 29),
                synced_to=date(2026, 11, 29),
                distributor_code="NPP-MAIGOLD",
                sync_source="GAUDO",
                processing_status="NCC:GAUDO",
                raw_payload={"orderNumber": "GD-001"},
            ),
            VinamilkOrderSnapshot(
                remote_key="nz-deleted-1",
                order_number="NZ-001",
                order_created_date=date(2026, 11, 29),
                synced_from=date(2026, 11, 29),
                synced_to=date(2026, 11, 29),
                distributor_code="NPP-MAIGOLD",
                sync_source="NAZZY",
                processing_status="Đã duyệt đơn",
                raw_payload={"orderNumber": "NZ-001"},
            ),
        ])
        db.commit()

        admin_user = SimpleNamespace(
            id=1, username="admin", distributor_id=dist.id, roles=[SimpleNamespace(name="admin")]
        )
        res = list_local_vinamilk_orders(
            from_date=date(2026, 11, 29), to_date=date(2026, 11, 29), source="sync",
            search=None, status=None, skip=0, limit=100,
            distributor_code="NPP-MAIGOLD", db=db, current_user=admin_user,
        )
        assert {r["orderNumber"] for r in res["rows"]} == {"GD-001"}
    finally:
        db.close()
        engine.dispose()

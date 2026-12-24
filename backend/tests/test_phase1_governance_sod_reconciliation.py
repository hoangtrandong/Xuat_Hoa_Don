"""Phase 1 tests: SoD granular RBAC permissions & E-Invoice stale reconciliation."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.v1.endpoints.multi_tenant_einvoice import list_stale_einvoices_for_reconciliation
from app.core.auth import require_sod_permission
from app.core.database import Base
from app.models.multi_tenant_invoice import Distributor, IssuedInvoice


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _user_with_perms(username: str, role_name: str, perm_codes: list[str], dist_id: int | None = 1):
    perms = [SimpleNamespace(code=c) for c in perm_codes]
    return SimpleNamespace(
        id=10,
        username=username,
        distributor_id=dist_id,
        roles=[SimpleNamespace(name=role_name, permissions=perms)],
    )


def test_sod_permission_enforces_separation_of_duties():
    # 1. Kế toán lập bảng kê chỉ có einvoice:draft -> bị chặn khi ký số phát hành (einvoice:issue)
    drafter = _user_with_perms("kt_nhap", "accountant_draft", ["einvoice:read", "einvoice:write", "einvoice:draft"])
    with pytest.raises(HTTPException) as exc:
        require_sod_permission(drafter, "einvoice:issue", fallback_resource_write="einvoice:write")
    assert exc.value.status_code == 403

    # 2. Kế toán trưởng có einvoice:issue -> được phép
    issuer = _user_with_perms("kt_truong", "chief_accountant", ["einvoice:read", "einvoice:write", "einvoice:issue"])
    require_sod_permission(issuer, "einvoice:issue", fallback_resource_write="einvoice:write")

    # 3. Role cũ chưa bật SoD family (chỉ có einvoice:write) -> tương thích ngược, được phép
    legacy_role = _user_with_perms("kt_cu", "legacy_accountant", ["einvoice:read", "einvoice:write"])
    require_sod_permission(legacy_role, "einvoice:issue", fallback_resource_write="einvoice:write")

    # 4. Admin luôn được phép
    admin_user = _user_with_perms("admin", "admin", [], dist_id=None)
    require_sod_permission(admin_user, "einvoice:issue", fallback_resource_write="einvoice:write")


def test_einvoice_reconciliation_lists_stale_invoices_per_tenant(db_session):
    dist1 = Distributor(code="NPP1", name="NPP 1")
    dist2 = Distributor(code="NPP2", name="NPP 2")
    db_session.add_all([dist1, dist2])
    db_session.commit()

    now = datetime.utcnow()
    stale_npp1 = IssuedInvoice(
        distributor_id=dist1.id,
        provider="INTRUST",
        invoice_template_code="1",
        invoice_series="C26TAA",
        status="PENDING",
        buyer_name="KH 1",
        total_payment=100000,
        created_at=now - timedelta(minutes=30),
    )
    fresh_npp1 = IssuedInvoice(
        distributor_id=dist1.id,
        provider="INTRUST",
        invoice_template_code="1",
        invoice_series="C26TAA",
        status="PENDING",
        buyer_name="KH Fresh",
        total_payment=200000,
        created_at=now - timedelta(minutes=1),
    )
    stale_npp2 = IssuedInvoice(
        distributor_id=dist2.id,
        provider="INTRUST",
        invoice_template_code="1",
        invoice_series="C26TBB",
        status="PENDING",
        buyer_name="KH NPP2",
        total_payment=300000,
        created_at=now - timedelta(minutes=45),
    )
    db_session.add_all([stale_npp1, fresh_npp1, stale_npp2])
    db_session.commit()

    u1 = _user_with_perms("u1", "accountant", ["einvoice:read"], dist_id=dist1.id)
    res = list_stale_einvoices_for_reconciliation(
        distributor_id=None,
        older_than_minutes=10,
        limit=50,
        db=db_session,
        current_user=u1,
    )
    assert res["count"] == 1
    assert res["items"][0]["id"] == stale_npp1.id
    assert res["items"][0]["age_minutes"] >= 29

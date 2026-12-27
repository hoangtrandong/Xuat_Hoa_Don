from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import (
    get_current_user,
    require_admin_or_accountant,
    require_screen_write_permission,
    require_super_admin,
    resolve_distributor_scope,
)
from app.core.database import get_db
from app.models.user import User
from app.services import accounting_period_service as svc

router = APIRouter(
    prefix="/accounting-periods",
    tags=["accounting-periods"],
    dependencies=[Depends(require_screen_write_permission("einvoice.periods"))],
)


class LockPeriodPayload(BaseModel):
    year: int = Field(ge=2020, le=2100)
    month: int = Field(ge=1, le=12)
    distributor_id: int | None = None
    company_id: int | None = None
    note: str | None = Field(default=None, max_length=500)


class UnlockPeriodPayload(BaseModel):
    year: int = Field(ge=2020, le=2100)
    month: int = Field(ge=1, le=12)
    distributor_id: int | None = None
    company_id: int | None = None
    unlock_reason: str = Field(min_length=5, max_length=500)


@router.get("/")
def list_accounting_periods(
    year: int = Query(default_factory=lambda: date.today().year, ge=2020, le=2100),
    distributor_id: int | None = Query(default=None),
    company_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id, require_for_write=False)
    if effective_dist_id is None:
        from sqlalchemy import select
        from app.models.multi_tenant_invoice import Distributor

        first_dist = db.scalar(select(Distributor).order_by(Distributor.id.asc()))
        if first_dist is None:
            return {"year": year, "distributor_id": None, "company_id": company_id, "months": [], "history": []}
        effective_dist_id = first_dist.id
    return svc.list_periods_for_year(
        db,
        year=year,
        distributor_id=effective_dist_id,
        company_id=company_id,
    )


@router.post("/lock")
def lock_accounting_period(
    payload: LockPeriodPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_or_accountant),
) -> dict[str, Any]:
    effective_dist_id = resolve_distributor_scope(current_user, payload.distributor_id, require_for_write=True)
    if effective_dist_id is None:
        raise HTTPException(status_code=400, detail="Vui lòng chọn Nhà phân phối cần khóa kỳ.")
    period = svc.lock_period(
        db,
        year=payload.year,
        month=payload.month,
        distributor_id=effective_dist_id,
        company_id=payload.company_id,
        actor=current_user,
        note=payload.note,
    )
    return {
        "ok": True,
        "id": period.id,
        "year": period.year,
        "month": period.month,
        "is_locked": period.is_locked,
        "locked_at": period.locked_at.isoformat() if period.locked_at else None,
        "locked_by": period.locked_by,
    }


@router.post("/unlock")
def unlock_accounting_period(
    payload: UnlockPeriodPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_super_admin),
) -> dict[str, Any]:
    """Chỉ Super Admin mới được mở khóa kỳ kế toán đã chốt (bắt buộc ghi lý do vào AuditLog)."""
    if payload.distributor_id is None:
        raise HTTPException(status_code=400, detail="Vui lòng chỉ định Nhà phân phối cần mở khóa kỳ.")
    period = svc.unlock_period(
        db,
        year=payload.year,
        month=payload.month,
        distributor_id=payload.distributor_id,
        company_id=payload.company_id,
        actor=current_user,
        unlock_reason=payload.unlock_reason,
    )
    return {
        "ok": True,
        "id": period.id,
        "year": period.year,
        "month": period.month,
        "is_locked": period.is_locked,
        "unlocked_at": period.unlocked_at.isoformat() if period.unlocked_at else None,
        "unlocked_by": period.unlocked_by,
        "unlock_reason": period.unlock_reason,
    }

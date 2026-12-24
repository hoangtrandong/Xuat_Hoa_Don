import math
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.auth import get_current_user, resolve_distributor_scope
from app.crud import debt_ledger as crud
from app.models.customer import Store
from app.models.employee import Employee
from app.models.finance import CashReceipt
from app.models.user import User
from app.schemas.debt_ledger import CashReceiptCreate, CashReceiptOut

router = APIRouter(prefix="/cash-receipts", tags=["cash-receipts"])


class CashReceiptPageOut(BaseModel):
    items: List[CashReceiptOut]
    total: int
    page: int
    page_size: int
    total_pages: int


@router.get("/paginated", response_model=CashReceiptPageOut)
def get_cash_receipts_paginated(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    search: Optional[str] = None,
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lấy danh sách phiếu thu tiền mặt có phân trang phía server."""
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    base_stmt = select(CashReceipt)
    if effective_dist_id is not None:
        base_stmt = base_stmt.where(CashReceipt.distributor_id == effective_dist_id)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        base_stmt = base_stmt.where(
            or_(
                CashReceipt.code.ilike(pattern),
                CashReceipt.note.ilike(pattern),
                CashReceipt.created_by.ilike(pattern),
            )
        )

    total = db.scalar(select(func.count()).select_from(base_stmt.subquery())) or 0
    total_pages = max(1, math.ceil(total / page_size))
    offset = (page - 1) * page_size

    rows = db.scalars(
        base_stmt.order_by(CashReceipt.receipt_date.desc(), CashReceipt.id.desc())
        .offset(offset)
        .limit(page_size)
    ).all()

    emp_ids = [r.party_id for r in rows if r.party_type == "EMPLOYEE"]
    store_ids = [r.party_id for r in rows if r.party_type == "STORE"]
    emp_map = (
        {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(emp_ids))).all()}
        if emp_ids
        else {}
    )
    store_map = (
        {s.id: s for s in db.scalars(select(Store).where(Store.id.in_(store_ids))).all()}
        if store_ids
        else {}
    )

    items: List[CashReceiptOut] = []
    for r in rows:
        party_code = None
        party_name = None
        if r.party_type == "EMPLOYEE" and r.party_id in emp_map:
            party_code = emp_map[r.party_id].code
            party_name = emp_map[r.party_id].name
        elif r.party_type == "STORE" and r.party_id in store_map:
            party_code = store_map[r.party_id].code
            party_name = store_map[r.party_id].name
        items.append(
            CashReceiptOut(
                id=r.id,
                code=r.code,
                party_type=r.party_type,
                party_id=r.party_id,
                party_code=party_code,
                party_name=party_name,
                settlement_date=r.settlement_date,
                amount=float(r.amount),
                receipt_date=r.receipt_date,
                note=r.note,
                created_by=r.created_by,
                created_at=r.created_at,
            )
        )

    return CashReceiptPageOut(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.get("", response_model=List[CashReceiptOut])
def get_cash_receipts(
    limit: int = 50,
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return crud.list_cash_receipts(db, limit=limit, distributor_id=effective_dist_id)


@router.post("", response_model=CashReceiptOut)
def create_cash_receipt(
    payload: CashReceiptCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    effective_dist_id = resolve_distributor_scope(current_user, None)
    try:
        return crud.create_cash_receipt(
            db,
            party_type=payload.party_type,
            party_id=payload.party_id,
            amount=payload.amount,
            note=payload.note,
            created_by=current_user.username,
            settlement_date=payload.settlement_date,
            distributor_id=effective_dist_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

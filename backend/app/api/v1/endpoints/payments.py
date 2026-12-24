from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import List

from app.core.auth import get_current_user, resolve_distributor_scope
from app.core.database import get_db
from app.models.user import User
from app.schemas.finance import Payment, PaymentCreate
from app.crud import payment as crud

router = APIRouter(prefix="/payments", tags=["payments"])


@router.get("/", response_model=List[Payment])
def list_payments(
    skip: int = 0,
    limit: int = 100,
    customer_id: int | None = None,
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return crud.list_(db, skip=skip, limit=limit, customer_id=customer_id, distributor_id=effective_dist_id)


@router.post("/", response_model=Payment, status_code=201)
def create_payment(
    payload: PaymentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, None)
    try:
        return crud.create(db, payload, distributor_id=effective_dist_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

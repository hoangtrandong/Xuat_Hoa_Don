from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.auth import ensure_entity_in_distributor_scope, get_current_user, resolve_distributor_scope
from app.core.database import get_db
from app.crud import debt_ledger as crud
from app.models.customer import Store
from app.models.user import User
from app.schemas.debt_ledger import StoreDebtSummary, DebtLedgerEntryOut

router = APIRouter(prefix="/store-debts", tags=["store-debts"])


@router.get("", response_model=List[StoreDebtSummary])
def get_store_debts(
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return crud.list_store_debt_summaries(db, distributor_id=effective_dist_id)


@router.get("/{store_id}/ledger", response_model=List[DebtLedgerEntryOut])
def get_store_ledger(
    store_id: int,
    limit: int = 150,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    store = db.get(Store, store_id)
    if store is not None:
        ensure_entity_in_distributor_scope(current_user, store.distributor_id)
    elif current_user.distributor_id is not None:
        raise HTTPException(status_code=404, detail="Không tìm thấy cửa hàng.")
    return crud.get_party_ledger(db, party_type="STORE", party_id=store_id, limit=limit)

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.auth import (
    ensure_entity_in_distributor_scope,
    get_current_user,
    require_admin_or_accountant,
    resolve_distributor_scope,
)
from app.core.database import get_db
from app.crud import user as crud
from app.models.user import User
from app.schemas.user import RoleResponse, UserCreate, UserResponse, UserUpdate

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/", response_model=List[UserResponse])
def list_users(
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return [crud.user_response(user) for user in crud.list_users(db, distributor_id=effective_dist_id)]


@router.post("/", response_model=UserResponse, status_code=201)
def create_user(
    payload: UserCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_or_accountant),
):
    if current_user.distributor_id is not None:
        if payload.distributor_id is not None and payload.distributor_id != current_user.distributor_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền tạo tài khoản cho Nhà phân phối khác.",
            )
        payload = payload.model_copy(update={"distributor_id": current_user.distributor_id})
    try:
        user = crud.create_user(db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return crud.user_response(crud.get_user(db, user.id))


@router.patch("/{user_id}", response_model=UserResponse)
def update_user(
    user_id: int,
    payload: UserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_or_accountant),
):
    target_user = crud.get_user(db, user_id)
    if not target_user:
        raise HTTPException(status_code=404, detail="Không tìm thấy người dùng.")
    ensure_entity_in_distributor_scope(current_user, target_user.distributor_id)
    if current_user.distributor_id is not None and "distributor_id" in payload.model_fields_set:
        if payload.distributor_id != current_user.distributor_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền chuyển tài khoản sang Nhà phân phối khác hoặc gỡ phạm vi NPP.",
            )
    try:
        user = crud.update_user(db, user_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not user:
        raise HTTPException(status_code=404, detail="Không tìm thấy người dùng.")
    return crud.user_response(crud.get_user(db, user_id))


@router.get("/roles/", response_model=List[RoleResponse])
def list_roles(db: Session = Depends(get_db)):
    return crud.list_roles(db)

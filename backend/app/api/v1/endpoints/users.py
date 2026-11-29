from typing import List

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.auth import require_admin_or_accountant
from app.core.database import get_db
from app.crud import user as crud
from app.models.user import User
from app.schemas.user import RoleResponse, UserCreate, UserResponse, UserUpdate

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/", response_model=List[UserResponse])
def list_users(db: Session = Depends(get_db)):
    return [crud.user_response(user) for user in crud.list_users(db)]


@router.post("/", response_model=UserResponse, status_code=201)
def create_user(
    payload: UserCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin_or_accountant),
):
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
    _: User = Depends(require_admin_or_accountant),
):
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

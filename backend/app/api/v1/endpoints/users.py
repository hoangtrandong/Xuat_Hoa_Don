from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.auth import (
    ensure_entity_in_distributor_scope,
    get_current_user,
    require_admin_or_accountant,
    resolve_distributor_scope,
)
from app.core.database import get_db
from app.core.permissions import (
    ALL_PERMISSION_CODE_SET,
    ensure_default_roles_seeded,
    ensure_permissions_seeded,
    get_role_display_name,
    get_screen_registry_payload,
)
from app.crud import user as crud
from app.models.user import Role, User
from app.schemas.user import (
    RoleCreateIn,
    RoleDetailResponse,
    RoleMembersUpdateIn,
    RoleUpdateIn,
    UserCreate,
    UserResponse,
    UserUpdate,
)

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


def _normalize_permission_codes(raw_codes: List[str]) -> List[str]:
    """Chuẩn hóa danh sách mã quyền và tự động bổ sung `<screen>.view` khi có `create/update/delete`."""
    cleaned: set[str] = set()
    for code in raw_codes or []:
        c = (code or "").strip()
        if not c or c not in ALL_PERMISSION_CODE_SET:
            continue
        cleaned.add(c)
        if "." in c:
            screen_key, action = c.rsplit(".", 1)
            if action in ("create", "update", "delete"):
                view_code = f"{screen_key}.view"
                if view_code in ALL_PERMISSION_CODE_SET:
                    cleaned.add(view_code)
    return sorted(cleaned)


def _serialize_role_detail(role: Role, effective_dist_id: Optional[int]) -> RoleDetailResponse:
    scoped_users = [
        u
        for u in (role.users or [])
        if effective_dist_id is None or u.distributor_id == effective_dist_id
    ]
    return RoleDetailResponse(
        id=role.id,
        name=role.name,
        display_name=get_role_display_name(role.name),
        description=role.description,
        distributor_id=role.distributor_id,
        is_system=bool(getattr(role, "is_system", False)),
        permissions=sorted(
            {p.code for p in (role.permissions or []) if p and p.code in ALL_PERMISSION_CODE_SET}
        ),
        member_count=len(scoped_users),
        member_ids=[u.id for u in scoped_users],
    )


@router.get("/roles/registry")
def get_roles_permission_registry(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Trả về danh mục toàn bộ màn hình UI & 4 quyền Xem/Thêm/Sửa/Xóa để dựng Ma trận Phân quyền."""
    ensure_default_roles_seeded(db)
    return {"screens": get_screen_registry_payload()}


@router.get("/roles/", response_model=List[RoleDetailResponse])
def list_roles(
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ensure_default_roles_seeded(db)
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    stmt = (
        select(Role)
        .options(selectinload(Role.permissions), selectinload(Role.users))
        .order_by(Role.is_system.desc(), Role.id.asc())
    )
    if effective_dist_id is not None:
        stmt = stmt.where(
            or_(Role.distributor_id.is_(None), Role.distributor_id == effective_dist_id)
        )
    roles = db.scalars(stmt).unique().all()
    return [_serialize_role_detail(r, effective_dist_id) for r in roles]


@router.post("/roles/", response_model=RoleDetailResponse, status_code=201)
def create_role(
    payload: RoleCreateIn,
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_or_accountant),
):
    perm_by_code = ensure_permissions_seeded(db)
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    clean_name = payload.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Tên nhóm nhân viên không được để trống.")

    dup_stmt = select(Role.id).where(func.lower(func.trim(Role.name)) == clean_name.lower())
    if effective_dist_id is not None:
        dup_stmt = dup_stmt.where(
            or_(Role.distributor_id.is_(None), Role.distributor_id == effective_dist_id)
        )
    else:
        dup_stmt = dup_stmt.where(Role.distributor_id.is_(None))
    if db.scalar(dup_stmt):
        raise HTTPException(status_code=400, detail=f"Nhóm nhân viên '{clean_name}' đã tồn tại.")

    perm_codes = list(payload.permission_codes or [])
    if not perm_codes and payload.clone_from_role_id is not None:
        source_role = db.scalar(
            select(Role).options(selectinload(Role.permissions)).where(Role.id == payload.clone_from_role_id)
        )
        if source_role:
            perm_codes = [p.code for p in (source_role.permissions or []) if p and p.code]

    norm_codes = _normalize_permission_codes(perm_codes)
    role = Role(
        name=clean_name,
        description=(payload.description or "").strip() or None,
        distributor_id=effective_dist_id,
        is_system=False,
    )
    role.permissions = [perm_by_code[c] for c in norm_codes if c in perm_by_code]
    db.add(role)
    db.commit()
    role = db.scalar(
        select(Role)
        .options(selectinload(Role.permissions), selectinload(Role.users))
        .where(Role.id == role.id)
    )
    return _serialize_role_detail(role, effective_dist_id)


@router.put("/roles/{role_id}", response_model=RoleDetailResponse)
def update_role(
    role_id: int,
    payload: RoleUpdateIn,
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_or_accountant),
):
    perm_by_code = ensure_permissions_seeded(db)
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    role = db.scalar(
        select(Role)
        .options(selectinload(Role.permissions), selectinload(Role.users))
        .where(Role.id == role_id)
    )
    if not role:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhóm nhân viên.")
    if role.distributor_id is not None:
        ensure_entity_in_distributor_scope(current_user, role.distributor_id)
    elif current_user.distributor_id is not None and (role.name or "").strip().lower() == "admin":
        raise HTTPException(
            status_code=403,
            detail="Không thể chỉnh sửa quyền của nhóm Quản trị viên hệ thống.",
        )

    if payload.name is not None:
        clean_name = payload.name.strip()
        if not clean_name:
            raise HTTPException(status_code=400, detail="Tên nhóm nhân viên không được để trống.")
        if bool(getattr(role, "is_system", False)) and clean_name.lower() != (role.name or "").strip().lower():
            raise HTTPException(status_code=400, detail="Không thể đổi tên nhóm mặc định của hệ thống.")
        role.name = clean_name

    if payload.description is not None:
        role.description = payload.description.strip() or None

    if payload.permission_codes is not None:
        if (role.name or "").strip().lower() == "admin":
            raise HTTPException(status_code=400, detail="Nhóm Quản trị viên (admin) luôn có toàn quyền hệ thống.")
        norm_codes = _normalize_permission_codes(payload.permission_codes)
        # Bảo toàn các quyền legacy (resource:read/write, SoD) ngoài bộ quyền màn hình mới
        legacy_perms = [
            p for p in (role.permissions or []) if p and p.code not in ALL_PERMISSION_CODE_SET
        ]
        new_screen_perms = [perm_by_code[c] for c in norm_codes if c in perm_by_code]
        role.permissions = legacy_perms + new_screen_perms

    db.commit()
    db.refresh(role)
    return _serialize_role_detail(role, effective_dist_id)


@router.put("/roles/{role_id}/members", response_model=RoleDetailResponse)
def update_role_members(
    role_id: int,
    payload: RoleMembersUpdateIn,
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_or_accountant),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    role = db.scalar(
        select(Role)
        .options(selectinload(Role.permissions), selectinload(Role.users))
        .where(Role.id == role_id)
    )
    if not role:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhóm nhân viên.")
    if role.distributor_id is not None:
        ensure_entity_in_distributor_scope(current_user, role.distributor_id)

    target_ids = set(payload.user_ids or [])
    users_stmt = select(User)
    if effective_dist_id is not None:
        users_stmt = users_stmt.where(User.distributor_id == effective_dist_id)
    scoped_users = db.scalars(users_stmt).all()
    scoped_by_id = {u.id: u for u in scoped_users}

    # Giữ nguyên các thành viên thuộc NPP khác (đối với nhóm hệ thống dùng chung)
    other_dist_users = [
        u for u in (role.users or [])
        if effective_dist_id is not None and u.distributor_id != effective_dist_id
    ]
    new_scoped_users = [scoped_by_id[uid] for uid in target_ids if uid in scoped_by_id]
    role.users = other_dist_users + new_scoped_users
    db.commit()
    db.refresh(role)
    return _serialize_role_detail(role, effective_dist_id)


@router.delete("/roles/{role_id}", status_code=204)
def delete_role(
    role_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_or_accountant),
):
    role = db.get(Role, role_id)
    if not role:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhóm nhân viên.")
    if bool(getattr(role, "is_system", False)) or (role.name or "").strip().lower() == "admin":
        raise HTTPException(status_code=400, detail="Không thể xóa nhóm mặc định của hệ thống.")
    if role.distributor_id is not None:
        ensure_entity_in_distributor_scope(current_user, role.distributor_id)
    elif current_user.distributor_id is not None:
        raise HTTPException(status_code=403, detail="Bạn không có quyền xóa nhóm toàn hệ thống.")
    db.delete(role)
    db.commit()
    return None

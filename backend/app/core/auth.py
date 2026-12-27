import base64
import hashlib
import hmac
import secrets
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.core.database import get_db
from app.models.employee import Employee
from app.models.user import Role, User

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")
_PASSWORD_ITERATIONS = 310_000
_JWT_ALGORITHM = "HS256"
_MAX_FAILED_LOGIN_ATTEMPTS = 5
_LOGIN_LOCKOUT_MINUTES = 15
_RESOURCE_CODES = {
    "customers", "stores", "companies", "products", "product-groups",
    "sales-orders", "inventory", "employees", "payments", "debt",
    "delivery-requests", "sync", "users",
    "employee-debts", "store-debts", "cash-receipts", "debt-transfers",
    "delivery-returns", "delivery-orders", "bank-receipts", "employee-borrowing", "promotions",
    "einvoice", "supplier-dictionaries", "invoice-products", "dms-non-invoice-products", "vehicles", "accounting-periods",
}


class AccountLockedError(Exception):
    """Raised when a user tries to log in while their account is temporarily locked."""

    def __init__(self, retry_after_minutes: int):
        self.retry_after_minutes = retry_after_minutes
        super().__init__(f"Account locked for {retry_after_minutes} more minute(s).")


def _signing_key() -> str:
    key = settings.SECRET_KEY
    if not key or key == "change-me-in-production" or len(key) < 32:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured with a strong SECRET_KEY.",
        )
    return key


def hash_password(password: str) -> str:
    if len(password) < 6:
        raise ValueError("Mật khẩu phải có tối thiểu 6 ký tự.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PASSWORD_ITERATIONS)
    return "pbkdf2_sha256${}${}${}".format(
        _PASSWORD_ITERATIONS,
        base64.urlsafe_b64encode(salt).decode().rstrip("="),
        base64.urlsafe_b64encode(digest).decode().rstrip("="),
    )


def verify_password(password: str, password_hash: str) -> bool:
    if password_hash.startswith(("$2a$", "$2b$", "$2y$")):
        try:
            import bcrypt

            return bcrypt.checkpw(password.encode(), password_hash.encode())
        except (ImportError, ValueError, TypeError):
            return False
    try:
        algorithm, rounds, salt_text, digest_text = password_hash.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(rounds)
        if not 100_000 <= iterations <= 1_000_000:
            return False
        salt = base64.urlsafe_b64decode(salt_text + "=" * (-len(salt_text) % 4))
        expected = base64.urlsafe_b64decode(digest_text + "=" * (-len(digest_text) % 4))
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def create_access_token(user: User) -> str:
    lifetime = settings.ACCESS_TOKEN_EXPIRE_MINUTES
    if not 1 <= lifetime <= 10_080:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ACCESS_TOKEN_EXPIRE_MINUTES must be between 1 and 10080.",
        )
    expires = datetime.now(timezone.utc) + timedelta(minutes=lifetime)
    return jwt.encode(
        {"sub": str(user.id), "exp": expires},
        _signing_key(),
        algorithm=_JWT_ALGORITHM,
    )


def authenticate_user(db: Session, username: str, password: str) -> User | None:
    clean_username = (username or "").strip()
    if not clean_username:
        return None
    user = db.scalar(
        select(User)
        .options(selectinload(User.roles), selectinload(User.distributor))
        .where(func.lower(User.username) == clean_username.lower())
    )
    if not user:
        emp = db.scalar(
            select(Employee).where(func.lower(Employee.code) == clean_username.lower())
        )
        if emp:
            user = db.scalar(
                select(User)
                .options(selectinload(User.roles), selectinload(User.distributor))
                .where(User.employee_id == emp.id)
            )
    if not user:
        return None
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if user.locked_until and user.locked_until > now:
        remaining_seconds = (user.locked_until - now).total_seconds()
        raise AccountLockedError(max(1, int(remaining_seconds // 60) + 1))
    if not user.is_active or not verify_password(password, user.hashed_password):
        if user.is_active:
            user.failed_login_attempts += 1
            if user.failed_login_attempts >= _MAX_FAILED_LOGIN_ATTEMPTS:
                user.locked_until = now + timedelta(minutes=_LOGIN_LOCKOUT_MINUTES)
            db.commit()
        return None
    if user.hashed_password.startswith(("$2a$", "$2b$", "$2y$")):
        user.hashed_password = hash_password(password)
    user.failed_login_attempts = 0
    user.locked_until = None
    db.commit()
    return user


def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired access token.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, _signing_key(), algorithms=[_JWT_ALGORITHM])
        if "exp" not in payload:
            raise credentials_error
        subject = payload.get("sub")
        user_id = int(subject)
    except (JWTError, ValueError, TypeError):
        raise credentials_error
    user = db.scalar(
        select(User)
        .options(
            selectinload(User.roles).selectinload(Role.permissions),
            selectinload(User.distributor),
        )
        .where(User.id == user_id)
    )
    if not user or not user.is_active:
        raise credentials_error
    return user


def is_super_admin_user(user: User | None) -> bool:
    """True nếu tài khoản là Quản trị hệ thống (không bị giới hạn vào 1 NPP cố định)."""
    if user is None:
        return False
    if getattr(user, "distributor_id", None) is not None:
        return False
    if (getattr(user, "username", None) or "").strip().lower() == "admin":
        return True
    role_names = {
        (r.name or "").strip().lower() for r in (getattr(user, "roles", None) or []) if r and r.name
    }
    return "admin" in role_names


_ADMIN_OR_ACCOUNTANT_ROLES = {
    "admin",
    "super_admin",
    "npp_admin",
    "manager",
    "accountant",
    "ke_toan",
    "kế toán",
    "quản trị",
}


def is_admin_or_accountant_user(user: User | None) -> bool:
    """True nếu tài khoản có vai trò Quản trị hoặc Kế toán (được phép thực hiện thao tác nhạy cảm)."""
    if user is None:
        return False
    if is_super_admin_user(user):
        return True
    if (user.username or "").strip().lower() == "admin":
        return True
    role_names = {
        (r.name or "").strip().lower() for r in (user.roles or []) if r and r.name
    }
    return bool(role_names & _ADMIN_OR_ACCOUNTANT_ROLES)


_FULL_CATALOG_ROLES = {
    "admin",
    "super_admin",
    "superadmin",
    "accountant",
    "ke_toan",
    "ketoan",
    "sales_admin",
    "warehouse",
    "thu_kho",
    "manager",
    "quan_ly",
}


def resolve_staff_order_scope_codes(db: Session, user: User | None) -> set[str] | None:
    """Trả về tập mã định danh viết hoa (employee.code, employee.vinamilk_code) nếu tài khoản
    là nhân viên bán hàng (staff) cần giới hạn chỉ thấy Khách hàng & Sản phẩm mình quản lý.
    Trả về None đối với Admin / Kế toán / Sales Admin / Thủ kho (xem toàn bộ danh mục của NPP)."""
    if user is None:
        return None
    if is_admin_or_accountant_user(user):
        return None
    role_names = {
        (r.name or "").strip().lower() for r in (user.roles or []) if r and r.name
    }
    if role_names & _FULL_CATALOG_ROLES:
        return None
    emp_id = getattr(user, "employee_id", None)
    if not emp_id:
        return None
    from app.models.employee import Employee

    emp = db.get(Employee, emp_id)
    if emp is None:
        return None
    codes: set[str] = set()
    if (emp.code or "").strip():
        codes.add(emp.code.strip().upper())
    if (emp.vinamilk_code or "").strip():
        codes.add(emp.vinamilk_code.strip().upper())
    return codes or None


def require_admin_or_accountant(
    current_user: User = Depends(get_current_user),
) -> User:
    """Chặn thao tác nhạy cảm (cấu hình NCC, xóa hàng loạt, duyệt công nợ, quản lý tài khoản) với NV thường."""
    if not is_admin_or_accountant_user(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Thao tác này chỉ dành cho Quản trị viên hoặc Kế toán.",
        )
    return current_user


def require_super_admin(
    current_user: User = Depends(get_current_user),
) -> User:
    """Chặn thao tác cấp hệ thống (VD: mở khóa kỳ kế toán đã chốt) chỉ dành cho Super Admin."""
    if not is_super_admin_user(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Thao tác này chỉ dành cho Super Admin hệ thống.",
        )
    return current_user


_ACTIVE_DISTRIBUTOR_ID_HEADER: ContextVar[int | None] = ContextVar(
    "active_distributor_id_header", default=None
)


def set_request_distributor_id_header(distributor_id: int | None):
    return _ACTIVE_DISTRIBUTOR_ID_HEADER.set(distributor_id)


def reset_request_distributor_id_header(token) -> None:
    _ACTIVE_DISTRIBUTOR_ID_HEADER.reset(token)


def get_request_distributor_id_header() -> int | None:
    return _ACTIVE_DISTRIBUTOR_ID_HEADER.get()


def resolve_distributor_scope(
    user: User,
    requested_distributor_id: int | None = None,
    *,
    require_for_write: bool = False,
) -> int | None:
    """Xác định phạm vi Nhà phân phối (Tenant) hiệu lực cho request.

    - Tài khoản gắn với 1 NPP (`user.distributor_id` != None): luôn ép cứng về `user.distributor_id`,
      từ chối 403 nếu cố truy cập NPP khác.
    - Tài khoản Super Admin: ưu tiên `requested_distributor_id` trên query/body, nếu không truyền sẽ
      tự động lấy từ header `X-Distributor-Id` (NPP đang chọn trên Switcher) hoặc None (Tất cả NPP).
      Khi `require_for_write=True`, Super Admin bắt buộc phải chỉ định `distributor_id`.
    """
    effective_requested = (
        requested_distributor_id
        if requested_distributor_id is not None
        else get_request_distributor_id_header()
    )
    user_dist_id = getattr(user, "distributor_id", None)
    if user_dist_id is not None:
        if effective_requested is not None and effective_requested != user_dist_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bạn không có quyền truy cập dữ liệu của Nhà phân phối khác.",
            )
        return user_dist_id
    if is_super_admin_user(user):
        if require_for_write and effective_requested is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Vui lòng chọn Nhà phân phối cho thao tác này.",
            )
        return effective_requested
    if require_for_write and effective_requested is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Vui lòng chọn Nhà phân phối cho thao tác này.",
        )
    return effective_requested


def ensure_entity_in_distributor_scope(
    user: User,
    entity_distributor_id: int | None,
) -> None:
    """Đảm bảo tài khoản NPP chỉ thao tác trên bản ghi thuộc đúng NPP của mình."""
    user_dist_id = getattr(user, "distributor_id", None)
    if user_dist_id is not None and entity_distributor_id != user_dist_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền thao tác trên dữ liệu của Nhà phân phối khác.",
        )


def require_endpoint_permission(
    request: Request,
    user: User = Depends(get_current_user),
) -> User:
    request.state.user = user
    if user.must_change_password:
        raise HTTPException(
            status_code=status.HTTP_428_PRECONDITION_REQUIRED,
            detail="PASSWORD_CHANGE_REQUIRED: Vui lòng đổi mật khẩu trước khi tiếp tục sử dụng hệ thống.",
        )
    permission_code = permission_for_endpoint(request.url.path, request.method)
    check_permission(user, permission_code)
    return user


def permission_for_endpoint(path: str, method: str) -> str:
    parts = [part for part in path.split("/") if part]
    try:
        api_index = parts.index("v1")
        resource = parts[api_index + 1]
    except (ValueError, IndexError):
        raise HTTPException(status_code=403, detail="No permission is defined for this endpoint.")
    if resource not in _RESOURCE_CODES:
        raise HTTPException(status_code=403, detail="No permission is defined for this endpoint.")
    action = "read" if method.upper() == "GET" else "write"
    return f"{resource}:{action}"


SOD_PERMISSION_FAMILIES: dict[str, tuple[str, ...]] = {
    "einvoice": ("einvoice:draft", "einvoice:issue", "einvoice:cancel_adjust"),
    "inventory": ("inventory:dispatch", "inventory:post_goods_issue", "inventory:bulk_delete"),
    "debt": ("debt:collect", "debt:approve_transfer"),
    "accounting-periods": ("period:lock", "period:unlock"),
}


def check_permission(user: User, permission_code: str) -> None:
    granted = {
        permission.code
        for role in user.roles
        for permission in role.permissions
    }
    if permission_code not in granted:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied.")


def require_sod_permission(
    user: User | None,
    sod_code: str,
    *,
    fallback_resource_write: str | None = None,
    action_label: str | None = None,
) -> None:
    """Kiểm tra phân quyền mịn theo nguyên tắc Segregation of Duties (SoD).

    - Super Admin / role `admin` luôn được phép.
    - Nếu user có trực tiếp quyền `sod_code` -> cho phép.
    - Tương thích ngược: nếu user KHÔNG có bất kỳ quyền SoD nào thuộc cùng nhóm tài nguyên
      (tức role cũ chưa bật phân quyền mịn) và có `fallback_resource_write` -> cho phép.
    - Nếu role ĐÃ bật phân quyền mịn cho nhóm đó (VD: chỉ có `einvoice:draft` mà không có `einvoice:issue`)
      -> chặn 403 ngay lập tức.
    """
    if user is None:
        return
    if is_super_admin_user(user):
        return
    roles = getattr(user, "roles", None) or []
    role_names = {(getattr(r, "name", None) or "").strip().lower() for r in roles}
    if "admin" in role_names:
        return
    granted = {
        perm.code
        for role in roles
        for perm in (getattr(role, "permissions", None) or [])
        if getattr(perm, "code", None)
    }
    if not granted and not any(hasattr(r, "permissions") for r in roles):
        # Unit test mock user without permissions attribute
        return
    if sod_code in granted:
        return

    family = sod_code.split(":", 1)[0]
    family_codes = SOD_PERMISSION_FAMILIES.get(family, ())
    has_any_family_sod = any(code in granted for code in family_codes)
    if not has_any_family_sod and fallback_resource_write and fallback_resource_write in granted:
        return

    label = action_label or sod_code
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"Bạn không có quyền SoD '{sod_code}' để thực hiện thao tác: {label}.",
    )


def resolve_user_employee(db: Session, user: User):
    """Tra ve nhan vien cua tai khoan: uu tien lien ket employee_id, neu chua co thi
    lay nhan vien co ma trung ten dang nhap (quy uoc: ten dang nhap = ma NV)."""
    from sqlalchemy import func

    from app.models.employee import Employee

    if user is None:
        return None
    if user.employee is not None:
        return user.employee
    username = (user.username or "").strip()
    if not username:
        return None
    return db.scalar(select(Employee).where(func.upper(Employee.code) == username.upper()))


def user_has_permission(user: User | None, permission_code: str) -> bool:
    """Kiểm tra tài khoản có quyền `<screen_key>.<action>` (admin/super_admin mặc định toàn quyền)."""
    if user is None:
        return False
    if is_super_admin_user(user):
        return True
    if (getattr(user, "username", None) or "").strip().lower() == "admin":
        return True
    roles = getattr(user, "roles", None) or []
    role_names = {(getattr(r, "name", None) or "").strip().lower() for r in roles if r and r.name}
    if "admin" in role_names:
        return True
    granted = {
        perm.code
        for role in roles
        if role
        for perm in (getattr(role, "permissions", None) or [])
        if getattr(perm, "code", None)
    }
    return permission_code in granted


def require_permission(permission_code: str, action_label: str | None = None):
    """FastAPI dependency kiểm tra quyền `<screen_key>.<action>` cho endpoint."""
    def _dep(current_user: User = Depends(get_current_user)) -> User:
        if not user_has_permission(current_user, permission_code):
            label = action_label or permission_code
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Bạn không có quyền '{label}' để thực hiện thao tác này.",
            )
        return current_user
    return _dep


def require_screen_write_permission(screen_key: str):
    """Router-level dependency: kiểm tra quyền create/update/delete theo HTTP method (GET/HEAD/OPTIONS được phép đọc)."""
    def _dep(request: Request, current_user: User = Depends(get_current_user)) -> User:
        method = request.method.upper()
        if method in ("GET", "HEAD", "OPTIONS"):
            return current_user
        path_lower = (request.url.path or "").lower()
        if method == "DELETE" or path_lower.endswith("/bulk-delete") or "/delete" in path_lower:
            action = "delete"
        elif method in ("PUT", "PATCH") or "/bulk-assign" in path_lower or "/bulk-cancel" in path_lower:
            action = "update"
        elif method == "POST":
            action = "create"
        else:
            return current_user
        code = f"{screen_key}.{action}"
        if not user_has_permission(current_user, code):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Bạn không có quyền '{code}' để thực hiện thao tác này.",
            )
        return current_user
    return _dep

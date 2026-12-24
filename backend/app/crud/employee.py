from math import isfinite

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload
from typing import List, Optional

from app.models.employee import Employee, EmployeeDebtLimitChange
from app.models.customer import Customer
from app.models.user import User
from app.schemas.employee import EmployeeCreate, EmployeeUpdate


def get(db: Session, employee_id: int) -> Optional[Employee]:
    return db.scalar(
        select(Employee).options(selectinload(Employee.user)).where(Employee.id == employee_id)
    )


def list_(
    db: Session,
    skip: int = 0,
    limit: int = 100,
    status: Optional[str] = None,
    distributor_id: Optional[int] = None,
) -> List[Employee]:
    stmt = select(Employee).options(selectinload(Employee.user)).order_by(Employee.code.asc()).offset(skip).limit(limit)
    if distributor_id is not None:
        stmt = stmt.where(Employee.distributor_id == distributor_id)
    if status:
        stmt = stmt.where(Employee.status == status)
    return list(db.execute(stmt).scalars().unique().all())


def get_by_code(db: Session, code: str) -> Optional[Employee]:
    return db.scalar(select(Employee).where(func.upper(Employee.code) == code.strip().upper()))


def usage_summary(db: Session, employee_id: int, ignore_linked_user: bool = False) -> List[str]:
    """Liệt kê các dữ liệu đang tham chiếu tới nhân viên (rỗng = có thể xóa)."""
    from app.core.database import Base
    from app.models.finance import DebtLedgerEntry

    used: List[str] = []
    for table in Base.metadata.sorted_tables:
        if ignore_linked_user and table.name == "users":
            continue
        for fk in table.foreign_keys:
            if fk.column.table.name != "employees":
                continue
            if fk.ondelete and fk.ondelete.upper() in ("SET NULL", "CASCADE"):
                continue
            col = fk.parent
            count = db.scalar(select(func.count()).select_from(table).where(col == employee_id)) or 0
            if count:
                used.append(f"{table.name} ({count})")
    ledger = db.scalar(
        select(func.count()).select_from(DebtLedgerEntry)
        .where(DebtLedgerEntry.party_type == "EMPLOYEE", DebtLedgerEntry.party_id == employee_id)
    ) or 0
    if ledger:
        used.append(f"debt_ledger_entries ({ledger})")
    return used


def delete(db: Session, employee: Employee, delete_linked_users: bool = False) -> None:
    if delete_linked_users:
        linked_users = list(
            db.scalars(
                select(User).options(selectinload(User.roles)).where(User.employee_id == employee.id)
            ).all()
        )
        for u in linked_users:
            is_admin = (u.username or "").strip().lower() == "admin" or any(
                (r.name or "").strip().lower() == "admin" for r in (u.roles or [])
            )
            if is_admin:
                raise ValueError("Không thể xóa nhân viên đang gắn tài khoản quản trị (Admin). Hãy chuyển sang trạng thái 'Đã nghỉ'.")
        for u in linked_users:
            u.roles.clear()
            db.delete(u)
        if linked_users:
            db.flush()
    db.delete(employee)
    db.commit()


def create(db: Session, obj_in: EmployeeCreate, distributor_id: Optional[int] = None) -> Employee:
    data = obj_in.model_dump()
    if distributor_id is not None:
        data["distributor_id"] = distributor_id
    employee = Employee(**data)
    db.add(employee)
    db.commit()
    db.refresh(employee)
    return employee


def record_debt_limit_change(
    db: Session,
    employee: Employee,
    new_limit: float,
    reason: str,
    changed_by: str | None,
) -> None:
    old_limit = float(employee.debt_limit if employee.debt_limit is not None else 500000000)
    if old_limit == new_limit:
        return
    normalized_reason = reason.strip()
    if not normalized_reason:
        raise ValueError("Cần ghi lý do khi thay đổi hạn mức công nợ.")
    if not isfinite(new_limit) or new_limit < 0 or new_limit > 999999999999.99:
        raise ValueError("Hạn mức công nợ phải từ 0 đến 999.999.999.999,99 đồng.")
    db.add(EmployeeDebtLimitChange(
        employee_id=employee.id,
        employee_code=employee.code,
        old_limit=old_limit,
        new_limit=new_limit,
        reason=normalized_reason,
        changed_by=changed_by,
    ))


def list_debt_limit_changes(db: Session, employee_id: int, limit: int = 100):
    return db.scalars(
        select(EmployeeDebtLimitChange)
        .where(EmployeeDebtLimitChange.employee_id == employee_id)
        .order_by(EmployeeDebtLimitChange.changed_at.desc(), EmployeeDebtLimitChange.id.desc())
        .limit(max(1, min(limit, 500)))
    ).all()


def update(
    db: Session,
    employee_id: int,
    obj_in: EmployeeUpdate,
    changed_by: str | None = None,
) -> Optional[Employee]:
    employee = db.get(Employee, employee_id)
    if not employee:
        return None
    update_data = obj_in.model_dump(exclude_unset=True)
    new_limit = update_data.pop("debt_limit", None)
    reason = update_data.pop("debt_limit_reason", None)
    if new_limit is not None:
        record_debt_limit_change(
            db, employee, new_limit, reason or "", changed_by
        )
        employee.debt_limit = new_limit
    was_active = employee.status == "active"
    old_code = (employee.code or "").strip()
    if "code" in update_data and update_data["code"] is not None:
        new_code = str(update_data["code"]).strip()
        if not new_code:
            raise ValueError("Mã nhân viên không được để trống.")
        update_data["code"] = new_code
        if new_code.upper() != old_code.upper():
            dup_emp = db.scalar(
                select(Employee.id).where(
                    func.upper(Employee.code) == new_code.upper(),
                    Employee.id != employee.id,
                )
            )
            if dup_emp is not None:
                raise ValueError(f"Mã nhân viên '{new_code}' đã tồn tại.")
    for field, value in update_data.items():
        setattr(employee, field, value)

    new_code_final = (employee.code or "").strip()
    linked_users = list(db.scalars(select(User).where(User.employee_id == employee.id)).all())
    for linked_user in linked_users:
        # Đồng bộ tên đăng nhập (username) khớp với Mã nhân viên khi thay đổi Mã NV (trừ tài khoản admin)
        if (linked_user.username or "").strip().lower() != "admin" and new_code_final:
            if (linked_user.username or "").strip() != new_code_final:
                if len(new_code_final) < 3:
                    raise ValueError("Mã nhân viên phải có ít nhất 3 ký tự để đồng bộ tên đăng nhập tài khoản.")
                dup_user = db.scalar(
                    select(User.id).where(
                        func.lower(User.username) == new_code_final.lower(),
                        User.id != linked_user.id,
                    )
                )
                if dup_user is not None:
                    raise ValueError(f"Tên đăng nhập '{new_code_final}' đã tồn tại ở tài khoản khác.")
                linked_user.username = new_code_final
        if "name" in update_data and employee.name:
            linked_user.full_name = employee.name
        # Nhân viên nghỉ việc/chuyển trạng thái khác "active" thì tự khóa luôn tài khoản đăng nhập liên kết,
        # tránh trường hợp tài khoản vẫn đăng nhập được sau khi hồ sơ nhân sự đã đóng.
        if was_active and employee.status != "active":
            linked_user.is_active = False

    # NVQL của khách hàng được lưu dạng dữ liệu giải mã để hiển thị nhanh.
    # Khi thay đổi mã/tên/trạng thái nhân viên, đồng bộ lại các khách hàng đang gắn mã cũ.
    if old_code:
        matching_customers = list(
            db.scalars(
                select(Customer).where(func.upper(Customer.manager_code) == old_code.upper())
            ).all()
        )
        new_status = (employee.status or "").strip().lower()
        new_code = (employee.code or "").strip()
        new_name = (employee.name or "").strip()
        for customer in matching_customers:
            if new_status != "active":
                customer.manager_code = None
                customer.manager_name = None
            else:
                customer.manager_code = new_code or None
                customer.manager_name = new_name or None
    db.commit()
    return get(db, employee_id)


class EmployeeCRUD:
    get = staticmethod(get)
    list_ = staticmethod(list_)
    create = staticmethod(create)
    update = staticmethod(update)
    list_debt_limit_changes = staticmethod(list_debt_limit_changes)
    record_debt_limit_change = staticmethod(record_debt_limit_change)
    delete = staticmethod(delete)
    get_by_code = staticmethod(get_by_code)
    usage_summary = staticmethod(usage_summary)


employee = EmployeeCRUD()
import asyncio
import hashlib
import json
import logging
import re
import unicodedata
from collections import defaultdict

logger = logging.getLogger(__name__)
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import StreamingResponse
from io import BytesIO
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from zipfile import BadZipFile
from pydantic import BaseModel, Field
import httpx
from dotenv import dotenv_values
from sqlalchemy import and_, delete, func, or_, select, text
from sqlalchemy.orm import Session, joinedload, selectinload
from app.api.v1.endpoints.promotions import promotion_matches_customer
from app.core.auth import get_current_user, require_permission, resolve_user_employee
from app.core.config import settings
from app.core.database import get_db
from app.services.vinamilk_sales_summary import build_sales_summary
from app.models.customer import Company, Customer, Store
from app.models.employee import Employee
from app.models.finance import DebtLedgerEntry
from app.models.inventory import (
    DeliveryOrder,
    DeliveryOrderItem,
    DeliveryOrderSource,
    DeliveryRequest,
    DeliveryRequestOrder,
)
from app.models.multi_tenant_invoice import Distributor, DistributorSupplierConfig
from app.models.product import DistributorProduct, PriceList, PriceListItem
from app.models.promotion import Promotion, PromotionRule
from app.models.user import AuditLog, User
from app.models.vinamilk import (
    VinamilkOrderReplacement,
    VinamilkOrderLineEdit,
    VinamilkOrderSnapshot,
    VinamilkOrderSplitRequest,
    VinamilkSyncRun,
)
from app.models.vinamilk_allocation import VinamilkOrderAllocation
from app.services.vinamilk_credentials import (
    get_credentials_status,
    load_db_credentials,
    load_db_session_cookie,
    save_db_session_cookie,
    upsert_db_credentials,
)
from app.services.vinamilk_dates import iter_inclusive_dates
from scripts.vinamilk_login import configure_playwright_browser_path, login_and_get_cookie

router = APIRouter()
_cookie_refresh_lock = asyncio.Lock()
_runtime_cookie = ""
_ENV_LOCAL = Path(__file__).resolve().parents[4] / ".env.local"
_PLAYWRIGHT_LAUNCH_ARGS = [
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
]

VINAMILK_URL = "https://vinamilk.dmsone.vn/sale-product/search-sale/search"


def _iso_utc(value: datetime | None) -> str | None:
    """Mốc thời gian trong DB lưu UTC naive -> gắn +00:00 để client quy đổi đúng giờ VN."""
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _today_vn() -> date:
    """Ngày hiện tại theo múi giờ Việt Nam (UTC+7)."""
    return datetime.now(timezone(timedelta(hours=7))).date()


def _is_admin_user(user: User | None) -> bool:
    if user is None:
        return True
    username = (getattr(user, "username", None) or "").strip().lower()
    if username == "admin":
        return True
    roles = getattr(user, "roles", None) or []
    return any((getattr(r, "name", None) or "").strip().lower() == "admin" for r in roles)


def _is_approver_user(user: User | None) -> bool:
    if _is_admin_user(user):
        return True
    roles = getattr(user, "roles", None) or []
    allowed = {"admin", "superadmin", "accountant", "ketoan", "ke_toan", "manager"}
    return any((getattr(r, "name", None) or "").strip().lower() in allowed for r in roles)


def _enforce_today_only_for_non_admin(
    rows: list[VinamilkOrderSnapshot],
    is_admin: bool = True,
    action_label: str = "Tách/Gộp đơn",
    today_date: date | None = None,
) -> None:
    if is_admin:
        return
    today = today_date or _today_vn()
    past_orders: list[str] = []
    for row in rows:
        order_date = row.order_created_date or row.synced_from
        if order_date is not None and order_date != today:
            label = f"{row.order_number} ({order_date:%d/%m/%Y})"
            if label not in past_orders:
                past_orders.append(label)
    if past_orders:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Chỉ tài khoản Admin mới được phép {action_label} đối với đơn hàng khác ngày hôm nay "
                f"({today:%d/%m/%Y}). Đơn bị chặn: {', '.join(past_orders)}."
            ),
        )


class VinamilkSearchRequest(BaseModel):
    orderNumber: str = ""
    refOrderNumber: str = ""
    fromDate: str
    toDate: str
    deliveryDate: str = ""
    customerCode: str = ""
    customerName: str = ""
    orderSource: str = "0"
    priorityCode: str = "-1"
    csvStatus: str = ""
    xmlStatus: str = ""
    saleStaff: str = ""
    deliveryStaff: str = ""
    orderType: str = "IN"
    saleOrderType: str = "-1"
    page: int = Field(default=1, ge=1)
    rows: int = Field(default=500, ge=1, le=500)


class AllocationUpdateRequest(BaseModel):
    """Các trường cho phép chỉnh sửa trên một dòng cân đối upload thủ công."""

    allocated_quantity: int | None = Field(default=None, ge=0)
    company_code: str | None = None
    distributor_sku: str | None = None
    note: str | None = None


class AllocationBulkDeleteRequest(BaseModel):
    """Danh sách id dòng cân đối cần xóa (hỗ trợ chọn nhiều hoặc chọn tất cả)."""

    allocation_ids: list[int] = Field(default_factory=list)
    delete_all: bool = False
    from_date: date | None = None
    to_date: date | None = None


class OrderReplacementUpdateRequest(BaseModel):
    replaced_order_number: str | None = Field(default=None, max_length=120)


class SplitOrderItemAllocation(BaseModel):
    snapshot_id: int
    quantity: float = Field(default=0, ge=0)
    promo_quantity: float = Field(default=0, ge=0)
    value_amount: float | None = Field(default=None, ge=0)
    discount_amount: float | None = Field(default=None, ge=0)


class SplitOrderTarget(BaseModel):
    customer_code: str | None = None
    customer_name: str | None = None
    customer_address: str | None = None
    is_staff_debt: bool = False
    staff_code: str | None = None
    staff_name: str | None = None
    delivery_employee_code: str | None = Field(default=None, max_length=20)
    debt_target: str | None = Field(default=None, pattern="^DELIVERY$")
    delivery_recipient: bool = False
    is_variance_order: bool = False
    items: list[SplitOrderItemAllocation] = Field(default_factory=list)


class SplitOrderRequest(BaseModel):
    source_order_number: str | None = None
    order_number: str | None = None
    splits: list[SplitOrderTarget]
    auto_assign_remainder_to_staff: bool = False
    auto_assign_remainder_to_delivery: bool = False
    auto_assign_remainder_to_delivery_customer: bool = False
    allow_variance_remainder: bool = False
    remainder_delivery_employee_code: str | None = Field(default=None, max_length=20)


class RejectSplitOrderRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class MergeOrdersRequest(BaseModel):
    source_order_numbers: list[str] = Field(default_factory=list)
    order_numbers: list[str] = Field(default_factory=list)
    representative_order_number: str | None = None
    customer_code: str | None = None
    customer_name: str | None = None
    customer_address: str | None = None
    staff_code: str | None = None
    staff_name: str | None = None
    delivery_employee_code: str | None = Field(default=None, max_length=20)


class DeliveryRequestFormOrder(BaseModel):
    order_number: str = Field(min_length=1, max_length=120)
    delivery_employee_code: str = Field(min_length=1, max_length=20)
    status: str = Field(
        default="001-Xuất hàng",
        pattern="^(?:(?:001|002|003).*$|(?:Xuất Hàng|Trả Số|Gửi Số)$)",
    )


class DeliveryRequestFormRequest(BaseModel):
    orders: list[DeliveryRequestFormOrder] = Field(min_length=1, max_length=500)


class VinamilkCredentialUpdateRequest(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    password: str | None = Field(default=None, max_length=255)
    verify_login: bool = True


def _order_numbers(payload: Any) -> set[str]:
    numbers = (
        _field(row, ("orderNumber", "saleOrderNumber", "saleOrderCode", "orderCode", "Số đơn hàng"))
        for row in _row_list(payload)
    )
    return {number for number in numbers if number}


def _build_delivery_request_form(
    orders: list[dict[str, Any]],
    template_path: Path | None = None,
) -> bytes:
    source_path = template_path or (
        Path(__file__).resolve().parents[3] / "templates" / "delivery_request_form.xlsx"
    )
    workbook = load_workbook(source_path)
    if "DSDonHang" not in workbook.sheetnames:
        raise RuntimeError("Mẫu phiếu xuất hàng không có sheet DSDonHang.")
    worksheet = workbook["DSDonHang"]
    expected_headers = [
        "Ngày đơn hàng",
        "Số đơn hàng",
        "Mã NVGH",
        "Tên NVGH",
        "Mã Khách hàng",
        "Tên Khách hàng",
        "Trạng Thái",
    ]
    actual_headers = [worksheet.cell(4, column).value for column in range(1, 8)]
    if actual_headers != expected_headers:
        raise RuntimeError("Cấu trúc mẫu phiếu xuất hàng không đúng định dạng DSDonHang.")

    for row in worksheet.iter_rows(min_row=5, max_col=7):
        for cell in row:
            cell.value = None

    for row_number, order in enumerate(orders, start=5):
        if row_number > worksheet.max_row:
            worksheet.row_dimensions[row_number].height = worksheet.row_dimensions[5].height
            for column in range(1, 8):
                source_cell = worksheet.cell(5, column)
                target_cell = worksheet.cell(row_number, column)
                if source_cell.has_style:
                    target_cell._style = source_cell._style
        values = (
            order["order_date"],
            order["order_number"],
            order["employee_code"],
            order["employee_name"],
            order["customer_code"],
            order["customer_name"],
            order["status"],
        )
        for column, value in enumerate(values, start=1):
            worksheet.cell(row=row_number, column=column, value=value)

    worksheet.auto_filter.ref = f"A4:G{max(4, len(orders) + 4)}"
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _apply_scoped_states(
    db: Session,
    day: date,
    warehouse_orders: set[str] | None,
    order_numbers_to_update: set[str] | None = None,
) -> None:
    """Đặt true/false theo kết quả truy vấn đã lọc; truy vấn lỗi (None) thì giữ nguyên giá trị cũ."""
    if warehouse_orders is None or order_numbers_to_update == set():
        return
    query = select(VinamilkOrderSnapshot).where(
        VinamilkOrderSnapshot.synced_from == day,
        VinamilkOrderSnapshot.synced_to == day,
        VinamilkOrderSnapshot.order_number.is_not(None),
    )
    if order_numbers_to_update is not None:
        query = query.where(VinamilkOrderSnapshot.order_number.in_(order_numbers_to_update))
    snapshots = db.scalars(query).all()
    synthetic_snapshots: list[VinamilkOrderSnapshot] = []
    for snapshot in snapshots:
        if getattr(snapshot, "is_synthetic", False):
            synthetic_snapshots.append(snapshot)
            continue
        snapshot.warehouse_updated = snapshot.order_number in warehouse_orders

    if synthetic_snapshots:
        replacements = {
            item.new_order_number: item.replaced_order_number
            for item in db.scalars(select(VinamilkOrderReplacement)).all()
            if getattr(item, "replacement_type", "MANUAL") in ("SPLIT", "MERGE")
        }
        for snapshot in synthetic_snapshots:
            replaced_str = replacements.get(snapshot.order_number or "", "")
            old_nums = [part.strip() for part in replaced_str.split(",") if part.strip()]
            if old_nums and any(old in warehouse_orders for old in old_nums):
                snapshot.warehouse_updated = True


def _is_cancelled_status_text(val: str | None) -> bool:
    s = (val or "").strip().lower()
    if not s:
        return False
    return "hủy" in s or "huy" in s or "cancel" in s


def _is_delivered_status_text(val: str | None) -> bool:
    s = (val or "").strip().lower()
    if not s:
        return False
    if "1 phần" in s or "một phần" in s or "partial" in s or "thất bại" in s or "fail" in s:
        return False
    return s in ("đã giao", "đã giao hàng", "đã giao thành công", "delivered") or "giao thành công" in s


def _get_order_replacement_block_reason(db: Session, order_number: str) -> str | None:
    """Kiểm tra đơn hàng có thuộc diện cấm thay thế (đã giao thành công hoặc đã hủy) hay không."""
    clean_num = (order_number or "").strip()
    if not clean_num:
        return None
    upper_num = clean_num.upper()

    # 1. Kiểm tra trạng thái giao hàng trên DeliveryRequestOrder (Phiếu xuất kho)
    has_delivered_dro = db.scalar(
        select(DeliveryRequestOrder.id)
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
        .where(
            func.upper(func.trim(DeliveryRequestOrder.order_number)) == upper_num,
            DeliveryRequest.status == "COMPLETED",
            DeliveryRequestOrder.delivery_status == "DELIVERED",
        )
        .limit(1)
    )
    if has_delivered_dro is not None:
        return f"Không thể gán thay thế cho đơn {clean_num} vì đơn này đã giao thành công."

    # 2. Kiểm tra trạng thái giao hàng trên DeliveryOrder (Lệnh giao hàng DO)
    has_delivered_do = db.scalar(
        select(DeliveryOrder.id)
        .join(DeliveryOrderSource, DeliveryOrderSource.delivery_order_id == DeliveryOrder.id)
        .where(
            func.upper(func.trim(DeliveryOrderSource.order_number)) == upper_num,
            DeliveryOrder.status == "DELIVERED",
        )
        .limit(1)
    )
    if has_delivered_do is not None:
        return f"Không thể gán thay thế cho đơn {clean_num} vì đơn này đã giao thành công."

    # 3. Kiểm tra đơn gốc đã bị hủy do gộp đơn (MERGE)
    merge_reps = db.scalars(
        select(VinamilkOrderReplacement.replaced_order_number).where(
            VinamilkOrderReplacement.replacement_type == "MERGE"
        )
    ).all()
    for rep_old in merge_reps:
        parts = [p.strip().upper() for p in (rep_old or "").split(",") if p.strip()]
        if upper_num in parts:
            return f"Không thể gán thay thế cho đơn {clean_num} vì đơn này đã bị hủy (đã gộp đơn)."

    # 4. Kiểm tra trạng thái trên VinamilkOrderSnapshot (DMS)
    snap_statuses = db.execute(
        select(VinamilkOrderSnapshot.status, VinamilkOrderSnapshot.processing_status).where(
            func.upper(func.trim(VinamilkOrderSnapshot.order_number)) == upper_num
        )
    ).all()
    for st, proc_st in snap_statuses:
        if _is_cancelled_status_text(st) or _is_cancelled_status_text(proc_st):
            return f"Không thể gán thay thế cho đơn {clean_num} vì đơn này đã bị hủy."
        if _is_delivered_status_text(st) or _is_delivered_status_text(proc_st):
            return f"Không thể gán thay thế cho đơn {clean_num} vì đơn này đã giao thành công."

    return None


def _get_non_replaceable_order_numbers(db: Session, candidate_numbers: list[str]) -> set[str]:
    """Trả về tập các mã đơn (UPPER) đang ở trạng thái Đã giao thành công hoặc Đã hủy để lọc khỏi dropdown chọn đơn thay thế."""
    upper_candidates = [c.strip().upper() for c in candidate_numbers if (c or "").strip()]
    if not upper_candidates:
        return set()
    blocked: set[str] = set()

    # 1. Đã giao thành công trên DeliveryRequestOrder
    delivered_dros = db.scalars(
        select(DeliveryRequestOrder.order_number)
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
        .where(
            func.upper(func.trim(DeliveryRequestOrder.order_number)).in_(upper_candidates),
            DeliveryRequest.status == "COMPLETED",
            DeliveryRequestOrder.delivery_status == "DELIVERED",
        )
    ).all()
    blocked.update((n or "").strip().upper() for n in delivered_dros if n)

    # 2. Đã giao thành công trên DeliveryOrder (DO)
    delivered_dos = db.scalars(
        select(DeliveryOrderSource.order_number)
        .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
        .where(
            func.upper(func.trim(DeliveryOrderSource.order_number)).in_(upper_candidates),
            DeliveryOrder.status == "DELIVERED",
        )
    ).all()
    blocked.update((n or "").strip().upper() for n in delivered_dos if n)

    # 3. Đơn gốc bị hủy do gộp đơn (MERGE)
    merge_reps = db.scalars(
        select(VinamilkOrderReplacement.replaced_order_number).where(
            VinamilkOrderReplacement.replacement_type == "MERGE"
        )
    ).all()
    cand_set = set(upper_candidates)
    for rep_old in merge_reps:
        for p in (rep_old or "").split(","):
            pu = p.strip().upper()
            if pu and pu in cand_set:
                blocked.add(pu)

    # 4. Đơn đã hủy hoặc đã giao thành công trên VinamilkOrderSnapshot
    snap_rows = db.execute(
        select(
            VinamilkOrderSnapshot.order_number,
            VinamilkOrderSnapshot.status,
            VinamilkOrderSnapshot.processing_status,
        ).where(func.upper(func.trim(VinamilkOrderSnapshot.order_number)).in_(upper_candidates))
    ).all()
    for o_num, st, proc_st in snap_rows:
        if not o_num:
            continue
        if (
            _is_cancelled_status_text(st)
            or _is_cancelled_status_text(proc_st)
            or _is_delivered_status_text(st)
            or _is_delivered_status_text(proc_st)
        ):
            blocked.add(o_num.strip().upper())

    return blocked


def _update_order_replacement(
    db: Session,
    new_order_number: str,
    replaced_order_number: str | None,
    performed_by: str | None = None,
) -> None:
    new_order_number = new_order_number.strip()
    replaced_order_number = replaced_order_number.strip() if replaced_order_number is not None else None
    replaced_order_number = replaced_order_number or None
    actor = (performed_by or "").strip() or None
    if not new_order_number:
        raise HTTPException(status_code=400, detail="Số đơn hàng mới không hợp lệ.")
    if replaced_order_number == new_order_number:
        raise HTTPException(status_code=400, detail="Một đơn hàng không thể thay thế chính nó.")

    order_exists = db.scalar(
        select(VinamilkOrderSnapshot.id).where(VinamilkOrderSnapshot.order_number == new_order_number).limit(1)
    )
    if order_exists is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng mới trong dữ liệu đã đồng bộ.")

    current = db.get(VinamilkOrderReplacement, new_order_number)
    if replaced_order_number is None:
        if current is not None:
            curr_rtype = getattr(current, "replacement_type", "MANUAL")
            if curr_rtype in ("SPLIT", "MERGE"):
                raise HTTPException(
                    status_code=400,
                    detail="Đơn Tách/Gộp không thể xóa liên kết thủ công. Hãy dùng chức năng Hoàn tác Tách/Gộp.",
                )
            if curr_rtype == "PARTIAL_RETURN":
                raise HTTPException(
                    status_code=400,
                    detail="Đơn Thay thế giao 1 phần có gắn phiếu trả kho, không thể xóa liên kết thủ công.",
                )
            if curr_rtype == "RECONCILE_REPLACED":
                raise HTTPException(
                    status_code=400,
                    detail="Đơn Đã khớp đơn giao không thể xóa liên kết thủ công. Hãy dùng chức năng Hoàn tác khớp đơn.",
                )
            db.delete(current)
        return

    replaced_exists = db.scalar(
        select(VinamilkOrderSnapshot.id).where(VinamilkOrderSnapshot.order_number == replaced_order_number).limit(1)
    )
    if replaced_exists is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng được thay thế trong dữ liệu đã đồng bộ.")

    block_reason = _get_order_replacement_block_reason(db, replaced_order_number)
    if block_reason:
        raise HTTPException(status_code=400, detail=block_reason)

    relationships = {
        order: replaced
        for order, replaced in db.execute(
            select(VinamilkOrderReplacement.new_order_number, VinamilkOrderReplacement.replaced_order_number)
        )
    }
    relationships[new_order_number] = replaced_order_number
    visited: set[str] = set()
    cursor = replaced_order_number
    while cursor in relationships:
        if cursor == new_order_number or cursor in visited:
            raise HTTPException(status_code=400, detail="Liên kết này tạo thành vòng thay thế đơn hàng.")
        visited.add(cursor)
        cursor = relationships[cursor]

    if current is None:
        db.add(VinamilkOrderReplacement(
            new_order_number=new_order_number,
            replaced_order_number=replaced_order_number,
            replacement_type="MANUAL",
            performed_by=actor,
        ))
    else:
        current.replaced_order_number = replaced_order_number
        if actor:
            current.performed_by = actor
        current.updated_at = datetime.utcnow()


def _float_from_payload(payload: dict[str, Any], keys: tuple[str, ...]) -> float:
    for key in keys:
        value = payload.get(key)
        if value is not None and str(value).strip() != "":
            try:
                return float(str(value).replace(",", "").strip())
            except ValueError:
                continue
    return 0.0


def _format_qty_value(value: float) -> int | float:
    if abs(value - round(value)) < 1e-6:
        return int(round(value))
    return round(value, 2)


def _split_request_kind(req: VinamilkOrderSplitRequest) -> str:
    payload = req.request_payload if isinstance(req.request_payload, dict) else {}
    return "MERGE" if payload.get("request_kind") == "MERGE" else "SPLIT"


def _split_request_order_numbers(req: VinamilkOrderSplitRequest) -> list[str]:
    """Các số đơn bị khóa bởi yêu cầu chờ duyệt (đơn tách: 1 đơn nguồn; đơn gộp: toàn bộ đơn nguồn)."""
    if _split_request_kind(req) == "MERGE":
        payload = req.request_payload or {}
        nums = payload.get("source_order_numbers") or payload.get("order_numbers") or []
        cleaned = [str(n).strip() for n in nums if str(n).strip()]
        if cleaned:
            return cleaned
    src = (req.source_order_number or "").strip()
    return [src] if src else []


def _check_orders_available_for_split_merge(
    db: Session,
    order_numbers: list[str],
    ignore_split_request_id: int | None = None,
) -> None:
    all_replacements = db.scalars(select(VinamilkOrderReplacement)).all()
    busy_orders: set[str] = set()
    for item in all_replacements:
        busy_orders.add(item.new_order_number.strip())
        for old_part in (item.replaced_order_number or "").split(","):
            if old_part.strip():
                busy_orders.add(old_part.strip())
    conflicts = [num for num in order_numbers if num in busy_orders]
    if conflicts:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Đơn hàng {', '.join(conflicts)} đã tham gia tách/gộp hoặc thay thế. "
                "Vui lòng hoàn tác trước khi thực hiện lại."
            ),
        )
    pending_stmt = select(VinamilkOrderSplitRequest.source_order_number).where(
        VinamilkOrderSplitRequest.source_order_number.in_(order_numbers),
        VinamilkOrderSplitRequest.status == "PENDING",
    )
    if ignore_split_request_id is not None:
        pending_stmt = pending_stmt.where(VinamilkOrderSplitRequest.id != ignore_split_request_id)
    pending_orders = list(dict.fromkeys(db.scalars(pending_stmt).all()))
    wanted = set(order_numbers)
    merge_stmt = select(VinamilkOrderSplitRequest).where(VinamilkOrderSplitRequest.status == "PENDING")
    if ignore_split_request_id is not None:
        merge_stmt = merge_stmt.where(VinamilkOrderSplitRequest.id != ignore_split_request_id)
    for pending_req in db.scalars(merge_stmt).all():
        if _split_request_kind(pending_req) == "MERGE":
            pending_orders.extend(n for n in _split_request_order_numbers(pending_req) if n in wanted)
    pending_orders = list(dict.fromkeys(pending_orders))
    if pending_orders:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Đơn hàng {', '.join(pending_orders)} đang có yêu cầu tách đơn chờ Kế toán xác nhận. "
                "Vui lòng duyệt hoặc từ chối/hủy yêu cầu trước khi thực hiện lại."
            ),
        )
    try:
        from app.services.delivery_order_service import ensure_orders_not_dispatched_in_do
        ensure_orders_not_dispatched_in_do(db, order_numbers, action_label="tách/gộp đơn")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    from app.services.accounting_period_service import ensure_period_not_locked
    _ensure_snapshot_orders_period_open(db, order_numbers, action_label="tách/gộp đơn hàng")


def _resolve_distributor_id_by_code(db: Session, distributor_code: str | None) -> int | None:
    clean = (distributor_code or "").strip().upper()
    if not clean:
        return None
    from app.models.multi_tenant_invoice import Distributor
    return db.scalar(
        select(Distributor.id).where(func.upper(func.trim(Distributor.code)) == clean)
    )


def _ensure_snapshot_orders_period_open(
    db: Session,
    order_numbers: list[str] | set[str],
    *,
    action_label: str,
) -> None:
    clean_orders = [o.strip() for o in order_numbers if o and o.strip()]
    if not clean_orders:
        return
    from app.services.accounting_period_service import ensure_period_not_locked

    rows = db.execute(
        select(
            VinamilkOrderSnapshot.order_created_date,
            VinamilkOrderSnapshot.distributor_code,
        )
        .where(VinamilkOrderSnapshot.order_number.in_(clean_orders))
        .distinct()
    ).all()
    dist_cache: dict[str, int | None] = {}
    for doc_date, dist_code in rows:
        if doc_date is None:
            continue
        code_key = (dist_code or "").strip().upper()
        if code_key not in dist_cache:
            dist_cache[code_key] = _resolve_distributor_id_by_code(db, code_key)
        ensure_period_not_locked(
            db,
            doc_date,
            distributor_id=dist_cache[code_key],
            action_label=action_label,
        )


def _prepare_split_vinamilk_order(
    db: Session,
    payload: SplitOrderRequest,
    ignore_split_request_id: int | None = None,
    is_admin: bool = True,
    actor_username: str | None = None,
) -> dict[str, Any]:
    source_order_number = (payload.source_order_number or payload.order_number or "").strip()
    if not source_order_number:
        raise HTTPException(status_code=400, detail="Mã đơn hàng gốc không được để trống.")
    if not payload.splits and not payload.auto_assign_remainder_to_delivery_customer:
        raise HTTPException(status_code=400, detail="Cần có ít nhất 1 đơn nhận tách.")

    source_rows = db.scalars(
        select(VinamilkOrderSnapshot)
        .where(
            VinamilkOrderSnapshot.order_number == source_order_number,
            VinamilkOrderSnapshot.product_code.is_not(None),
        )
        .order_by(VinamilkOrderSnapshot.id)
    ).all()
    if not source_rows:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy đơn hàng {source_order_number}.")
    manual_order_rows = [
        row
        for row in source_rows
        if isinstance(row.raw_payload, dict) and row.raw_payload.get("_manual_order") is True
    ]
    is_manual_order = len(manual_order_rows) == len(source_rows)
    if any(getattr(row, "is_synthetic", False) for row in source_rows) and not is_manual_order:
        raise HTTPException(status_code=400, detail=f"Đơn {source_order_number} là đơn Tách/Gộp, không thể tách tiếp.")
    if manual_order_rows and not is_manual_order:
        raise HTTPException(status_code=400, detail="Không thể tách đơn Bấm đơn đã ghép từ nhiều nguồn.")
    if is_manual_order and _manual_order_in_active_delivery(db, source_order_number):
        raise HTTPException(status_code=409, detail=f"Đơn {source_order_number} đã nằm trong yêu cầu xuất hàng, không thể tách.")

    _enforce_today_only_for_non_admin(source_rows, is_admin=is_admin, action_label="tách đơn")

    _check_orders_available_for_split_merge(
        db,
        [source_order_number],
        ignore_split_request_id=ignore_split_request_id,
    )

    source_by_id = {row.id: row for row in source_rows}
    effective_splits: list[SplitOrderTarget] = list(payload.splits)
    delivery_codes = {
        target.delivery_employee_code.strip().upper()
        for target in effective_splits
        if target.delivery_employee_code and target.delivery_employee_code.strip()
    }
    if payload.auto_assign_remainder_to_delivery or payload.auto_assign_remainder_to_delivery_customer:
        remainder_code = (payload.remainder_delivery_employee_code or "").strip().upper()
        if not remainder_code:
            raise HTTPException(status_code=400, detail="Vui lòng chọn NVGH nhận phần thiếu.")
        delivery_codes.add(remainder_code)
    if sum((payload.auto_assign_remainder_to_staff, payload.auto_assign_remainder_to_delivery,
            payload.auto_assign_remainder_to_delivery_customer)) > 1:
        raise HTTPException(status_code=400, detail="Chỉ được chọn một cách phân bổ phần thiếu.")
    for target in effective_splits:
        if target.delivery_recipient and (target.is_staff_debt or target.debt_target or not (target.delivery_employee_code or "").strip()):
            raise HTTPException(status_code=400, detail="Vui lòng chọn NVGH hợp lệ cho đơn nhận phần thiếu.")
        if target.debt_target == "DELIVERY" and (
            not target.is_staff_debt or not (target.delivery_employee_code or "").strip()
        ):
            raise HTTPException(status_code=400, detail="Vui lòng chọn NVGH nhận phần thiếu.")
    delivery_employees = {
        employee.code.strip().upper(): employee
        for employee in db.scalars(select(Employee).where(func.upper(func.trim(Employee.code)).in_(delivery_codes))).all()
    } if delivery_codes else {}
    for code in delivery_codes:
        employee = delivery_employees.get(code)
        if employee is None or (employee.status or "").strip().lower() != "active":
            raise HTTPException(status_code=400, detail=f"Không tìm thấy NVGH đang hoạt động {code}.")
    alloc_by_split: list[dict[int, tuple[float, float]]] = []
    custom_val_by_split_item: dict[tuple[int, int], float] = {}
    custom_disc_by_split_item: dict[tuple[int, int], float] = {}
    sum_qty: dict[int, float] = defaultdict(float)
    sum_promo: dict[int, float] = defaultdict(float)

    for split_idx, split_target in enumerate(effective_splits):
        split_map: dict[int, tuple[float, float]] = {}
        has_positive = False
        for item in split_target.items:
            if item.snapshot_id not in source_by_id:
                raise HTTPException(
                    status_code=400,
                    detail=f"Dòng sản phẩm #{item.snapshot_id} không thuộc đơn {source_order_number}.",
                )
            qty = float(item.quantity or 0)
            promo = float(item.promo_quantity or 0)
            if qty < 0 or promo < 0:
                raise HTTPException(status_code=400, detail="Số lượng tách không được âm.")
            if qty > 0 or promo > 0:
                has_positive = True
            prev_q, prev_p = split_map.get(item.snapshot_id, (0.0, 0.0))
            split_map[item.snapshot_id] = (prev_q + qty, prev_p + promo)
            if item.value_amount is not None and not payload.allow_variance_remainder:
                if item.value_amount < 0:
                    raise HTTPException(status_code=400, detail="Giá trị không được âm.")
                custom_val_by_split_item[(split_idx, item.snapshot_id)] = (
                    custom_val_by_split_item.get((split_idx, item.snapshot_id), 0.0)
                    + float(item.value_amount)
                )
            if item.discount_amount is not None:
                if item.discount_amount < 0:
                    raise HTTPException(status_code=400, detail="Số tiền CK không được âm.")
                custom_disc_by_split_item[(split_idx, item.snapshot_id)] = (
                    custom_disc_by_split_item.get((split_idx, item.snapshot_id), 0.0)
                    + float(item.discount_amount)
                )
            sum_qty[item.snapshot_id] += qty
            sum_promo[item.snapshot_id] += promo
        if not has_positive:
            raise HTTPException(
                status_code=400,
                detail=f"Đơn tách #{split_idx + 1} phải có ít nhất 1 sản phẩm có số lượng lớn hơn 0.",
            )
        alloc_by_split.append(split_map)

    remainder_map: dict[int, tuple[float, float]] = {}
    variance_map: dict[int, tuple[float, float]] = {}
    for s_id, s_row in source_by_id.items():
        raw = s_row.raw_payload if isinstance(s_row.raw_payload, dict) else {}
        orig_qty = _float_from_payload(raw, ("Số lượng", "quantity", "qty"))
        orig_promo = _float_from_payload(raw, ("Số lượng KM", "promotionQuantity", "freeQuantity", "giftQuantity"))
        got_qty = sum_qty.get(s_id, 0.0)
        got_promo = sum_promo.get(s_id, 0.0)
        if payload.allow_variance_remainder:
            # Công thức chuẩn: Lượng Âm_Dương = Tổng SL các đơn con thực giao - SL đơn gốc
            # (> 0 là Dương kho, < 0 là Âm kho)
            delta_q = round(got_qty - orig_qty, 4)
            delta_p = round(got_promo - orig_promo, 4)
            if abs(delta_q) > 1e-6 or abs(delta_p) > 1e-6:
                variance_map[s_id] = (delta_q, delta_p)
            continue
        if got_qty - orig_qty > 1e-6:
            raise HTTPException(
                status_code=400,
                detail=f"Sản phẩm {s_row.product_code}: tổng SL tách ({got_qty:g}) vượt quá SL đơn gốc ({orig_qty:g}).",
            )
        if got_promo - orig_promo > 1e-6:
            raise HTTPException(
                status_code=400,
                detail=f"Sản phẩm {s_row.product_code}: tổng SL KM tách ({got_promo:g}) vượt quá SL KM đơn gốc ({orig_promo:g}).",
            )
        rem_q = max(0.0, round(orig_qty - got_qty, 4))
        rem_p = max(0.0, round(orig_promo - got_promo, 4))
        if rem_q > 1e-6 or rem_p > 1e-6:
            if not (payload.auto_assign_remainder_to_staff or payload.auto_assign_remainder_to_delivery or payload.auto_assign_remainder_to_delivery_customer):
                if abs(got_qty - orig_qty) > 1e-6:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Sản phẩm {s_row.product_code}: tổng SL tách ({got_qty:g}) phải bằng SL đơn gốc ({orig_qty:g}).",
                    )
                if abs(got_promo - orig_promo) > 1e-6:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Sản phẩm {s_row.product_code}: tổng SL KM tách ({got_promo:g}) phải bằng SL KM đơn gốc ({orig_promo:g}).",
                    )
            else:
                remainder_map[s_id] = (rem_q, rem_p)

    if payload.allow_variance_remainder:
        # Khóa thành tiền cố định theo đơn giá gốc (orig_val / orig_qty) & bảo toàn Thực thu (Thành tiền - CK):
        # - Nếu có lệch SL hoặc lệch Thực thu (do NVBH chỉnh CK linh hoạt):
        #   Đơn Âm_Dương ghi nhận đúng phần chênh lệch Thực thu (sum_normal_net - orig_net) để NPP luôn thu đủ 100%.
        normal_split_count = len(effective_splits)
        for s_id, s_row in source_by_id.items():
            raw = s_row.raw_payload if isinstance(s_row.raw_payload, dict) else {}
            orig_qty = _float_from_payload(raw, ("Số lượng", "quantity", "qty"))
            orig_val = _float_from_payload(raw, ("Giá trị", "totalValue", "total", "amount"))
            orig_disc = _float_from_payload(raw, ("Số tiền CK", "totalDiscount", "discountAmount"))
            orig_net = orig_val - orig_disc
            unit_val = (orig_val / orig_qty) if orig_qty > 0 else 0.0
            active_indices = [
                idx for idx in range(normal_split_count)
                if alloc_by_split[idx].get(s_id, (0.0, 0.0))[0] > 0
            ]
            sum_normal_val = 0.0
            sum_normal_disc = 0.0
            for pos, idx in enumerate(active_indices):
                if s_id not in variance_map and pos == len(active_indices) - 1:
                    v_i = round(orig_val - sum_normal_val)
                else:
                    q_i = alloc_by_split[idx][s_id][0]
                    v_i = round(unit_val * q_i)
                custom_val_by_split_item[(idx, s_id)] = v_i
                sum_normal_val += v_i
                sum_normal_disc += float(custom_disc_by_split_item.get((idx, s_id), 0.0))

            val_diff = round(sum_normal_val - orig_val)
            disc_diff = round(sum_normal_disc - orig_disc)
            if s_id in variance_map or abs(val_diff) >= 1 or abs(disc_diff) >= 1:
                if s_id not in variance_map:
                    variance_map[s_id] = (0.0, 0.0)
                custom_val_by_split_item[(normal_split_count, s_id)] = val_diff
                custom_disc_by_split_item[(normal_split_count, s_id)] = disc_diff

    if variance_map:
        effective_splits.append(
            SplitOrderTarget(
                is_variance_order=True,
                staff_code=(actor_username or "").strip() or None,
                staff_name=(actor_username or "").strip() or None,
                items=[],
            )
        )
        alloc_by_split.append(variance_map)

    if remainder_map:
        staff_split_idx = len(effective_splits)
        remainder_items: list[SplitOrderItemAllocation] = []
        for s_id, (rem_q, rem_p) in remainder_map.items():
            s_row = source_by_id[s_id]
            raw = s_row.raw_payload if isinstance(s_row.raw_payload, dict) else {}
            orig_val = _float_from_payload(raw, ("Giá trị", "totalValue", "total", "amount"))
            orig_disc = _float_from_payload(raw, ("Số tiền CK", "totalDiscount", "discountAmount"))
            has_line_custom_val = any(k[1] == s_id for k in custom_val_by_split_item)
            rem_val: float | None = None
            if has_line_custom_val:
                used_custom_val = sum(
                    val for (idx, sid), val in custom_val_by_split_item.items() if sid == s_id
                )
                rem_val = max(0.0, round(orig_val - used_custom_val))
                custom_val_by_split_item[(staff_split_idx, s_id)] = rem_val
            has_line_custom_disc = any(k[1] == s_id for k in custom_disc_by_split_item)
            rem_disc: float | None = None
            if has_line_custom_disc:
                used_custom_disc = sum(
                    val for (idx, sid), val in custom_disc_by_split_item.items() if sid == s_id
                )
                rem_disc = max(0.0, round(orig_disc - used_custom_disc))
                custom_disc_by_split_item[(staff_split_idx, s_id)] = rem_disc
            remainder_items.append(
                SplitOrderItemAllocation(
                    snapshot_id=s_id,
                    quantity=rem_q,
                    promo_quantity=rem_p,
                    value_amount=rem_val,
                    discount_amount=rem_disc,
                )
            )
            sum_qty[s_id] += rem_q
            sum_promo[s_id] += rem_p
        effective_splits.append(
            SplitOrderTarget(
                is_staff_debt=not payload.auto_assign_remainder_to_delivery_customer,
                debt_target="DELIVERY" if payload.auto_assign_remainder_to_delivery else None,
                delivery_recipient=payload.auto_assign_remainder_to_delivery_customer,
                delivery_employee_code=payload.remainder_delivery_employee_code if (payload.auto_assign_remainder_to_delivery or payload.auto_assign_remainder_to_delivery_customer) else None,
                items=remainder_items,
            )
        )
        alloc_by_split.append(remainder_map)

    if len(effective_splits) < 1:
        raise HTTPException(
            status_code=400,
            detail="Cần có ít nhất 1 đơn nhận tách.",
        )

    first_raw_check = source_rows[0].raw_payload if isinstance(source_rows[0].raw_payload, dict) else {}
    orig_cust_code_check = (
        source_rows[0].customer_code
        or _field(first_raw_check, ("customerCode", "shopCode", "Mã KH"))
        or ""
    ).strip()
    if len(effective_splits) == 1:
        only_target = effective_splits[0]
        target_code = (only_target.customer_code or "").strip()
        if not only_target.is_staff_debt and not only_target.delivery_recipient and (
            not target_code or target_code.upper() == orig_cust_code_check.upper()
        ):
            raise HTTPException(
                status_code=400,
                detail="Khi tách thành 1 đơn, vui lòng chọn Mã khách hàng mới khác với khách hàng của đơn gốc (hoặc gắn Công nợ NVBH).",
            )

    new_order_numbers: list[str] = []
    for idx in range(1, len(effective_splits) + 1):
        candidate = f"TD-{source_order_number}-{idx:02d}"
        suffix = idx
        while candidate in new_order_numbers or db.scalar(
            select(VinamilkOrderSnapshot.id).where(VinamilkOrderSnapshot.order_number == candidate).limit(1)
        ) is not None:
            suffix += 1
            candidate = f"TD-{source_order_number}-{suffix:02d}"
        new_order_numbers.append(candidate)

    line_financials: dict[tuple[int, int], tuple[float, float, float]] = {}
    total_orig_qty = 0.0
    total_orig_promo = 0.0
    total_orig_val = 0.0
    total_orig_disc = 0.0
    for s_id, s_row in source_by_id.items():
        raw = s_row.raw_payload if isinstance(s_row.raw_payload, dict) else {}
        orig_qty = _float_from_payload(raw, ("Số lượng", "quantity", "qty"))
        orig_promo = _float_from_payload(raw, ("Số lượng KM", "promotionQuantity", "freeQuantity", "giftQuantity"))
        orig_val = _float_from_payload(raw, ("Giá trị", "totalValue", "total", "amount"))
        orig_disc = _float_from_payload(raw, ("Số tiền CK", "totalDiscount", "discountAmount"))
        orig_voucher = _float_from_payload(raw, ("Giảm giá voucher", "voucherAmount", "voucherDiscount"))
        total_orig_qty += orig_qty
        total_orig_promo += orig_promo
        total_orig_val += orig_val
        total_orig_disc += orig_disc

        active_indices = [
            idx for idx, split_map in enumerate(alloc_by_split)
            if (split_map.get(s_id, (0.0, 0.0))[0] > 0 or split_map.get(s_id, (0.0, 0.0))[1] > 0)
        ]
        qty_positive_indices = [
            idx for idx in active_indices if alloc_by_split[idx].get(s_id, (0.0, 0.0))[0] > 0
        ]
        weight_indices = qty_positive_indices if qty_positive_indices else active_indices
        used_val = 0.0
        used_disc = 0.0
        used_voucher = 0.0
        for pos, idx in enumerate(active_indices):
            q, p = alloc_by_split[idx].get(s_id, (0.0, 0.0))
            if idx not in weight_indices:
                auto_val = 0.0
                auto_disc = 0.0
                if (idx, s_id) in custom_val_by_split_item:
                    auto_val = round(custom_val_by_split_item[(idx, s_id)])
                if (idx, s_id) in custom_disc_by_split_item:
                    auto_disc = round(custom_disc_by_split_item[(idx, s_id)])
                line_financials[(idx, s_id)] = (auto_val, auto_disc, 0.0)
                continue
            if idx == weight_indices[-1]:
                val = round(orig_val - used_val)
                disc = round(orig_disc - used_disc)
                voucher = round(orig_voucher - used_voucher)
            else:
                denom = orig_qty if orig_qty > 0 else (orig_promo if orig_promo > 0 else 1.0)
                num = q if orig_qty > 0 else p
                ratio = num / denom
                val = round(orig_val * ratio)
                disc = round(orig_disc * ratio)
                voucher = round(orig_voucher * ratio)
                used_val += val
                used_disc += disc
                used_voucher += voucher
            if (idx, s_id) in custom_val_by_split_item:
                val = round(custom_val_by_split_item[(idx, s_id)])
            if (idx, s_id) in custom_disc_by_split_item:
                disc = round(custom_disc_by_split_item[(idx, s_id)])
            line_financials[(idx, s_id)] = (val, disc, voucher)

        # Đảm bảo các dòng Đơn Âm_Dương (có SL âm như -48 hoặc SL = 0 nhưng lệch CK) vẫn nhận đúng Giá trị & CK âm/dương
        for idx, split_target in enumerate(effective_splits):
            if split_target.is_variance_order and (
                (idx, s_id) in custom_val_by_split_item or (idx, s_id) in custom_disc_by_split_item
            ):
                line_financials[(idx, s_id)] = (
                    round(custom_val_by_split_item.get((idx, s_id), 0.0)),
                    round(custom_disc_by_split_item.get((idx, s_id), 0.0)),
                    0.0,
                )

    if custom_disc_by_split_item and not payload.allow_variance_remainder:
        total_split_disc = sum(fin[1] for fin in line_financials.values())
        if abs(total_split_disc - round(total_orig_disc)) > max(1.0, float(len(source_by_id))):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Tổng Số tiền CK của các đơn tách ({total_split_disc:,.0f}) "
                    f"phải khớp với Tổng Số tiền CK đơn gốc ({round(total_orig_disc):,.0f})."
                ),
            )

    first_raw = source_rows[0].raw_payload if isinstance(source_rows[0].raw_payload, dict) else {}
    default_staff_code = (_field(first_raw, ("staffCode", "salesStaffCode", "Mã NVBH")) or "").strip()
    default_staff_name = (_field(first_raw, ("staffName", "salesStaffName", "Tên NVBH")) or "").strip()
    orig_cust_code = (source_rows[0].customer_code or _field(first_raw, ("customerCode", "shopCode", "Mã KH")) or "").strip()
    orig_cust_name = (source_rows[0].customer_name or _field(first_raw, ("customerName", "shopName", "Tên KH")) or "").strip()

    resolved_targets: list[dict[str, Any]] = []
    preview_splits: list[dict[str, Any]] = []

    for split_idx, new_order_num in enumerate(new_order_numbers):
        split_map = alloc_by_split[split_idx]
        split_target = effective_splits[split_idx]
        is_staff_debt = bool(split_target.is_staff_debt)
        is_variance_order = bool(split_target.is_variance_order)
        chosen_cust_code = (split_target.customer_code or "").strip()
        chosen_cust_name = (split_target.customer_name or "").strip()
        chosen_cust_addr = (split_target.customer_address or "").strip()
        delivery_employee = delivery_employees.get((split_target.delivery_employee_code or "").strip().upper())

        if is_variance_order:
            staff_code_val = (split_target.staff_code or actor_username or default_staff_code or "").strip()
            staff_name_val = (split_target.staff_name or actor_username or default_staff_name or "").strip()
            chosen_cust_code = f"AMDUONG-{staff_code_val}" if staff_code_val else "AMDUONG"
            staff_label = staff_name_val or staff_code_val or "NVBH"
            chosen_cust_name = f"NVBH: {staff_label} — Đơn Âm_Dương"
            chosen_cust_addr = "Đơn Âm_Dương (Không tạo Lệnh Giao Hàng)"
        elif split_target.delivery_recipient:
            if delivery_employee is None:
                raise HTTPException(status_code=400, detail="Vui lòng chọn NVGH nhận phần thiếu.")
            chosen_cust_code = f"NVGH-{delivery_employee.code}"
            chosen_cust_name = f"NVGH: {delivery_employee.name} ({delivery_employee.code})"
            chosen_cust_addr = "Đơn tách giao NVGH"
        elif is_staff_debt:
            if split_target.debt_target == "DELIVERY":
                if delivery_employee is None:
                    raise HTTPException(status_code=400, detail="Vui lòng chọn NVGH nhận phần thiếu.")
                chosen_cust_code = f"NVGH-{delivery_employee.code}"
                chosen_cust_name = f"NVGH: {delivery_employee.name} ({delivery_employee.code}) — Công nợ tách thiếu"
                chosen_cust_addr = "Đơn tách phần thiếu gắn công nợ NVGH"
            else:
                staff_code_val = (split_target.staff_code or default_staff_code).strip()
                staff_name_val = (split_target.staff_name or default_staff_name).strip()
                if not chosen_cust_code:
                    chosen_cust_code = f"NVBH-{staff_code_val}" if staff_code_val else "NVBH"
                if not chosen_cust_name:
                    staff_label = f"{staff_name_val} ({staff_code_val})" if staff_name_val and staff_code_val else (staff_name_val or staff_code_val or "Nhân viên")
                    chosen_cust_name = f"NVBH: {staff_label} — Công nợ tách thiếu"
                if not chosen_cust_addr:
                    chosen_cust_addr = "Đơn tách phần thiếu gắn công nợ NVBH"
        elif chosen_cust_code and not chosen_cust_name:
            snap_cust = db.scalar(
                select(VinamilkOrderSnapshot)
                .where(VinamilkOrderSnapshot.customer_code == chosen_cust_code)
                .order_by(VinamilkOrderSnapshot.id.desc())
                .limit(1)
            )
            if snap_cust:
                chosen_cust_name = (snap_cust.customer_name or "").strip()
                if not chosen_cust_addr and isinstance(snap_cust.raw_payload, dict):
                    chosen_cust_addr = (
                        _field(snap_cust.raw_payload, ("address", "customerAddress", "shipTo", "Địa chỉ")) or ""
                    ).strip()

        final_cust_code = chosen_cust_code or orig_cust_code
        final_cust_name = chosen_cust_name or orig_cust_name
        if is_variance_order:
            status_label = "Đơn Âm_Dương"
        elif is_staff_debt:
            status_label = "Đơn Tách (Nợ NVGH)" if split_target.debt_target == "DELIVERY" else "Đơn Tách (Nợ NVBH)"
        elif payload.allow_variance_remainder:
            status_label = "Đã duyệt kho"
        else:
            status_label = "Đơn Tách"

        resolved_targets.append({
            "new_order_number": new_order_num,
            "customer_code": final_cust_code,
            "customer_name": final_cust_name,
            "customer_address": chosen_cust_addr,
            "is_staff_debt": is_staff_debt,
            "is_variance_order": is_variance_order,
            "delivery_recipient": split_target.delivery_recipient,
            "status_label": status_label,
            "delivery_employee_code": delivery_employee.code if delivery_employee else "",
            "delivery_employee_name": delivery_employee.name if delivery_employee else "",
        })

        split_items_preview: list[dict[str, Any]] = []
        split_qty_sum = 0.0
        split_promo_sum = 0.0
        split_val_sum = 0.0
        split_disc_sum = 0.0
        for s_id, s_row in source_by_id.items():
            q, p = split_map.get(s_id, (0.0, 0.0))
            if q <= 0 and p <= 0:
                continue
            val, disc, voucher = line_financials.get((split_idx, s_id), (0.0, 0.0, 0.0))
            raw_line = s_row.raw_payload if isinstance(s_row.raw_payload, dict) else {}
            unit_str = (_field(raw_line, ("ĐVT", "unit", "unitName")) or "").strip()
            promo_code_str = (_field(raw_line, ("Mã CTKM", "promotionCode", "campaignCode", "ctkmCode")) or "").strip()
            split_qty_sum += q
            split_promo_sum += p
            split_val_sum += val
            split_disc_sum += disc
            split_items_preview.append({
                "snapshot_id": s_id,
                "product_code": s_row.product_code or "",
                "product_name": s_row.product_name or "",
                "promo_code": promo_code_str,
                "unit": unit_str,
                "quantity": _format_qty_value(q),
                "promo_quantity": _format_qty_value(p),
                "value_amount": _format_qty_value(val),
                "discount_amount": _format_qty_value(disc),
            })

        preview_splits.append({
            "new_order_number": new_order_num,
            "customer_code": final_cust_code,
            "customer_name": final_cust_name,
            "customer_address": chosen_cust_addr,
            "is_staff_debt": is_staff_debt,
            "delivery_recipient": split_target.delivery_recipient,
            "status_label": status_label,
            "delivery_employee_code": delivery_employee.code if delivery_employee else "",
            "delivery_employee_name": delivery_employee.name if delivery_employee else "",
            "total_qty": _format_qty_value(split_qty_sum),
            "total_promo_qty": _format_qty_value(split_promo_sum),
            "total_value": _format_qty_value(split_val_sum),
            "total_discount": _format_qty_value(split_disc_sum),
            "items": split_items_preview,
        })

    preview_data = {
        "source_order_number": source_order_number,
        "customer_code": orig_cust_code,
        "customer_name": orig_cust_name,
        "staff_code": default_staff_code,
        "staff_name": default_staff_name,
        "order_created_date": source_rows[0].order_created_date.isoformat() if source_rows[0].order_created_date else None,
        "total_qty": _format_qty_value(total_orig_qty),
        "total_promo_qty": _format_qty_value(total_orig_promo),
        "total_value": _format_qty_value(total_orig_val),
        "total_discount": _format_qty_value(total_orig_disc),
        "splits": preview_splits,
    }

    return {
        "source_order_number": source_order_number,
        "source_rows": source_rows,
        "is_manual_order": is_manual_order,
        "source_by_id": source_by_id,
        "effective_splits": effective_splits,
        "alloc_by_split": alloc_by_split,
        "new_order_numbers": new_order_numbers,
        "line_financials": line_financials,
        "resolved_targets": resolved_targets,
        "preview_data": preview_data,
    }


def _split_vinamilk_order(
    db: Session,
    payload: SplitOrderRequest,
    performed_by: str | None = None,
    ignore_split_request_id: int | None = None,
    is_admin: bool = True,
) -> dict[str, Any]:
    actor = (performed_by or "").strip() or "Hệ thống"
    prepared = _prepare_split_vinamilk_order(
        db,
        payload,
        ignore_split_request_id=ignore_split_request_id,
        is_admin=is_admin,
        actor_username=actor,
    )
    source_order_number: str = prepared["source_order_number"]
    is_manual_order: bool = prepared["is_manual_order"]
    source_by_id: dict[int, VinamilkOrderSnapshot] = prepared["source_by_id"]
    alloc_by_split: list[dict[int, tuple[float, float]]] = prepared["alloc_by_split"]
    new_order_numbers: list[str] = prepared["new_order_numbers"]
    line_financials: dict[tuple[int, int], tuple[float, float, float]] = prepared["line_financials"]
    resolved_targets: list[dict[str, Any]] = prepared["resolved_targets"]
    now = datetime.utcnow()

    for split_idx, target_info in enumerate(resolved_targets):
        new_order_num = target_info["new_order_number"]
        split_map = alloc_by_split[split_idx]
        is_staff_debt = bool(target_info["is_staff_debt"])
        is_variance_order = bool(target_info.get("is_variance_order", False))
        final_cust_code = target_info["customer_code"]
        final_cust_name = target_info["customer_name"]
        chosen_cust_addr = target_info["customer_address"]
        status_label = target_info["status_label"]

        for s_id, s_row in source_by_id.items():
            q, p = split_map.get(s_id, (0.0, 0.0))
            val, disc, voucher = line_financials.get((split_idx, s_id), (0.0, 0.0, 0.0))
            if is_variance_order:
                if abs(q) <= 1e-6 and abs(p) <= 1e-6 and abs(val) < 1 and abs(disc) < 1:
                    continue
            else:
                if q <= 0 and p <= 0:
                    continue
            base_raw = dict(s_row.raw_payload) if isinstance(s_row.raw_payload, dict) else {}
            base_raw.pop("_manual_order", None)
            if is_manual_order:
                base_raw["_split_from_manual_order"] = True
            fmt_q = _format_qty_value(q)
            fmt_p = _format_qty_value(p)
            fmt_val = _format_qty_value(val)
            fmt_disc = _format_qty_value(disc)
            fmt_voucher = _format_qty_value(voucher)

            cust_code = final_cust_code or s_row.customer_code
            cust_name = final_cust_name or s_row.customer_name

            base_raw["Số đơn hàng"] = new_order_num
            base_raw["orderNumber"] = new_order_num
            if cust_code:
                base_raw["Mã KH"] = cust_code
                base_raw["customerCode"] = cust_code
                base_raw["shopCode"] = cust_code
            if cust_name:
                base_raw["Tên KH"] = cust_name
                base_raw["customerName"] = cust_name
                base_raw["shopName"] = cust_name
            if chosen_cust_addr:
                base_raw["Địa chỉ"] = chosen_cust_addr
                base_raw["address"] = chosen_cust_addr
                base_raw["customerAddress"] = chosen_cust_addr
                base_raw["shipTo"] = chosen_cust_addr
            base_raw["Số lượng"] = fmt_q
            base_raw["quantity"] = fmt_q
            base_raw["qty"] = fmt_q
            base_raw["Số lượng KM"] = fmt_p
            base_raw["promotionQuantity"] = fmt_p
            base_raw["Giá trị"] = fmt_val
            base_raw["totalValue"] = fmt_val
            base_raw["Số tiền CK"] = fmt_disc
            base_raw["totalDiscount"] = fmt_disc
            base_raw["Giảm giá voucher"] = fmt_voucher
            base_raw["voucherAmount"] = fmt_voucher
            base_raw["orderStatus"] = status_label
            base_raw["status"] = status_label
            base_raw["Mã NVGH"] = target_info["delivery_employee_code"]
            base_raw["Tên NVGH"] = target_info["delivery_employee_name"]
            base_raw["_is_staff_debt"] = is_staff_debt
            if is_variance_order:
                base_raw["_is_variance_order"] = True
                base_raw["_variance_qty"] = q
                base_raw["_variance_promo_qty"] = p
                base_raw["_variance_amount"] = round(val - disc, 2)
                base_raw["Lượng Âm_Dương"] = q
            if target_info["delivery_recipient"]:
                base_raw["_delivery_recipient"] = True
                base_raw["_order_type"] = "001-Xuất hàng"
                base_raw["Trạng thái tạo đơn"] = "001-Xuất hàng"
                base_raw["orderType"] = "001-Xuất hàng"
            base_raw["Người thực hiện"] = actor
            base_raw["performedBy"] = actor

            remote_key = hashlib.sha256(f"SPLIT|{new_order_num}|{s_id}".encode()).hexdigest()
            db.add(VinamilkOrderSnapshot(
                remote_key=remote_key,
                order_number=new_order_num,
                original_order_number=source_order_number,
                customer_code=cust_code,
                customer_name=cust_name,
                product_code=s_row.product_code,
                product_name=s_row.product_name,
                status=status_label,
                processing_status=status_label,
                performed_by=actor,
                distributor_code=s_row.distributor_code,
                sync_source=s_row.sync_source,
                is_synthetic=True,
                warehouse_updated=s_row.warehouse_updated,
                returned=s_row.returned,
                order_created_date=s_row.order_created_date,
                delivery_date=s_row.delivery_date,
                synced_from=s_row.synced_from,
                synced_to=s_row.synced_to,
                synced_at=now,
                raw_payload=base_raw,
            ))
        db.add(VinamilkOrderReplacement(
            new_order_number=new_order_num,
            replaced_order_number=source_order_number,
            replacement_type="SPLIT",
            performed_by=actor,
            updated_at=now,
        ))

    db.commit()
    try:
        from app.services.delivery_order_service import sync_dos_after_split_or_merge
        do_eligible_order_numbers = [
            t["new_order_number"]
            for t in resolved_targets
            if not t.get("is_variance_order")
        ]
        sync_dos_after_split_or_merge(
            db,
            old_order_numbers=[source_order_number],
            new_order_numbers=do_eligible_order_numbers,
            reason=f"Đơn {source_order_number} đã tách thành {', '.join(new_order_numbers)}",
            performed_by=actor,
            commit=True,
        )
    except Exception:
        db.rollback()
    return {
        "source_order_number": source_order_number,
        "replaced_order_number": source_order_number,
        "new_order_numbers": new_order_numbers,
        "replacement_type": "SPLIT",
        "performed_by": actor,
    }


def _serialize_split_order_request(req: VinamilkOrderSplitRequest) -> dict[str, Any]:
    preview = req.preview_data if isinstance(req.preview_data, dict) else {}
    return {
        "id": req.id,
        "source_order_number": req.source_order_number,
        "status": req.status,
        "requested_by": req.requested_by or "Hệ thống",
        "requested_at": _iso_utc(req.requested_at),
        "reviewed_by": req.reviewed_by,
        "reviewed_at": _iso_utc(req.reviewed_at),
        "rejection_reason": req.rejection_reason,
        "result_order_numbers": req.result_order_numbers or [],
        "preview": preview,
        "kind": _split_request_kind(req),
    }


def _create_split_order_request(
    db: Session,
    payload: SplitOrderRequest,
    requested_by: str | None = None,
    is_admin: bool = True,
) -> dict[str, Any]:
    actor = (requested_by or "").strip() or "Hệ thống"
    prepared = _prepare_split_vinamilk_order(db, payload, is_admin=is_admin)
    req_row = VinamilkOrderSplitRequest(
        source_order_number=prepared["source_order_number"],
        status="PENDING",
        requested_by=actor,
        requested_at=datetime.utcnow(),
        request_payload=payload.model_dump(mode="json"),
        preview_data=prepared["preview_data"],
    )
    db.add(req_row)
    db.commit()
    db.refresh(req_row)
    return _serialize_split_order_request(req_row)


def _create_merge_order_request(
    db: Session,
    payload: MergeOrdersRequest,
    requested_by: str | None = None,
    is_admin: bool = True,
) -> dict[str, Any]:
    actor = (requested_by or "").strip() or "Hệ thống"
    order_nums = list(dict.fromkeys(
        n.strip() for n in (payload.source_order_numbers or payload.order_numbers or []) if n and n.strip()
    ))
    if len(order_nums) < 2:
        raise HTTPException(status_code=400, detail="Cần chọn ít nhất 2 đơn hàng để gộp.")
    rows = db.scalars(
        select(VinamilkOrderSnapshot).where(
            VinamilkOrderSnapshot.order_number.in_(order_nums),
            VinamilkOrderSnapshot.product_code.is_not(None),
        )
    ).all()
    found = {r.order_number for r in rows}
    missing = [n for n in order_nums if n not in found]
    if missing:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy đơn hàng: {', '.join(missing)}.")
    _enforce_today_only_for_non_admin(rows, is_admin=is_admin, action_label="gộp đơn")
    _check_orders_available_for_split_merge(db, order_nums)

    rep_num = (payload.representative_order_number or "").strip()
    if rep_num not in order_nums:
        rep_num = order_nums[0]
    rep_row = next(r for r in rows if r.order_number == rep_num)
    lines_by_order: dict[str, int] = defaultdict(int)
    for r in rows:
        lines_by_order[r.order_number] += 1
    request_payload = payload.model_dump(mode="json")
    request_payload.update({"request_kind": "MERGE", "source_order_numbers": order_nums})
    preview = {
        "kind": "MERGE",
        "source_order_number": rep_num,
        "order_numbers": order_nums,
        "orders": [
            {
                "order_number": n,
                "customer_code": next((r.customer_code for r in rows if r.order_number == n), None),
                "customer_name": next((r.customer_name for r in rows if r.order_number == n), None),
                "line_count": lines_by_order[n],
            }
            for n in order_nums
        ],
        "customer_code": (payload.customer_code or rep_row.customer_code or "").strip() or None,
        "customer_name": (payload.customer_name or rep_row.customer_name or "").strip() or None,
        "staff_code": payload.staff_code,
        "staff_name": payload.staff_name,
    }
    req_row = VinamilkOrderSplitRequest(
        source_order_number=rep_num,
        status="PENDING",
        requested_by=actor,
        requested_at=datetime.utcnow(),
        request_payload=request_payload,
        preview_data=preview,
    )
    db.add(req_row)
    db.commit()
    db.refresh(req_row)
    return _serialize_split_order_request(req_row)


def _approve_split_order_request(
    db: Session,
    request_id: int,
    reviewed_by: str | None = None,
    is_admin: bool = True,
) -> dict[str, Any]:
    req_row = db.get(VinamilkOrderSplitRequest, request_id)
    if not req_row:
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu tách đơn.")
    if req_row.status != "PENDING":
        raise HTTPException(
            status_code=400,
            detail=f"Yêu cầu tách đơn #{request_id} đã được xử lý ({req_row.status}).",
        )
    reviewer = (reviewed_by or "").strip() or "Kế toán"
    requester = (req_row.requested_by or "").strip()
    if requester and reviewer and requester != reviewer:
        actor_label = f"{requester} (KT duyệt: {reviewer})"
    else:
        actor_label = reviewer or requester or "Hệ thống"

    if _split_request_kind(req_row) == "MERGE":
        merge_payload = MergeOrdersRequest.model_validate(
            {k: v for k, v in (req_row.request_payload or {}).items() if k != "request_kind"}
        )
        merge_res = _merge_vinamilk_orders(
            db,
            merge_payload,
            performed_by=actor_label,
            is_admin=is_admin,
            ignore_split_request_id=req_row.id,
        )
        req_row.status = "APPROVED"
        req_row.reviewed_by = reviewer
        req_row.reviewed_at = datetime.utcnow()
        req_row.result_order_numbers = [merge_res["new_order_number"]]
        db.commit()
        db.refresh(req_row)
        return {
            **_serialize_split_order_request(req_row),
            "new_order_numbers": [merge_res["new_order_number"]],
            "replaced_order_number": ", ".join(merge_res["merged_order_numbers"]),
            "performed_by": actor_label,
        }

    payload_obj = SplitOrderRequest.model_validate(req_row.request_payload)
    split_res = _split_vinamilk_order(
        db,
        payload_obj,
        performed_by=actor_label,
        ignore_split_request_id=req_row.id,
        is_admin=is_admin,
    )
    req_row.status = "APPROVED"
    req_row.reviewed_by = reviewer
    req_row.reviewed_at = datetime.utcnow()
    req_row.result_order_numbers = split_res["new_order_numbers"]
    db.commit()
    db.refresh(req_row)
    return {
        **_serialize_split_order_request(req_row),
        "new_order_numbers": split_res["new_order_numbers"],
        "replaced_order_number": split_res["replaced_order_number"],
        "performed_by": actor_label,
    }


def _reject_split_order_request(
    db: Session,
    request_id: int,
    reason: str | None = None,
    reviewed_by: str | None = None,
) -> dict[str, Any]:
    req_row = db.get(VinamilkOrderSplitRequest, request_id)
    if not req_row:
        raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu tách đơn.")
    if req_row.status != "PENDING":
        raise HTTPException(
            status_code=400,
            detail=f"Yêu cầu tách đơn #{request_id} đã được xử lý ({req_row.status}).",
        )
    req_row.status = "REJECTED"
    req_row.reviewed_by = (reviewed_by or "").strip() or "Kế toán"
    req_row.reviewed_at = datetime.utcnow()
    req_row.rejection_reason = (reason or "").strip() or None
    db.commit()
    db.refresh(req_row)
    return _serialize_split_order_request(req_row)


def _merge_vinamilk_orders(
    db: Session,
    payload: MergeOrdersRequest,
    performed_by: str | None = None,
    is_admin: bool = True,
    ignore_split_request_id: int | None = None,
) -> dict[str, Any]:
    actor = (performed_by or "").strip() or "Hệ thống"
    raw_nums = payload.source_order_numbers or payload.order_numbers or []
    order_nums = list(dict.fromkeys(num.strip() for num in raw_nums if num and num.strip()))
    if len(order_nums) < 2:
        raise HTTPException(status_code=400, detail="Cần chọn ít nhất 2 đơn hàng để gộp.")

    source_rows = db.scalars(
        select(VinamilkOrderSnapshot)
        .where(
            VinamilkOrderSnapshot.order_number.in_(order_nums),
            VinamilkOrderSnapshot.product_code.is_not(None),
        )
        .order_by(VinamilkOrderSnapshot.id)
    ).all()
    found_orders = {row.order_number for row in source_rows if row.order_number}
    missing = [num for num in order_nums if num not in found_orders]
    if missing:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy đơn hàng: {', '.join(missing)}.")
    manual_order_rows = [
        row
        for row in source_rows
        if isinstance(row.raw_payload, dict) and row.raw_payload.get("_manual_order") is True
    ]
    is_manual_order_merge = len(manual_order_rows) == len(source_rows)
    if any(getattr(row, "is_synthetic", False) for row in source_rows) and not is_manual_order_merge:
        raise HTTPException(status_code=400, detail="Không thể gộp các đơn đã là Đơn Tách hoặc Đơn Gộp.")
    if manual_order_rows and not is_manual_order_merge:
        raise HTTPException(status_code=400, detail="Chỉ có thể gộp các đơn Bấm đơn cùng loại.")
    if is_manual_order_merge:
        customer_codes = {(row.customer_code or "").strip().upper() for row in source_rows}
        order_dates = {row.order_created_date for row in source_rows}
        distributor_codes = {
            str((row.raw_payload or {}).get("Mã NPP") or "").strip().upper()
            for row in source_rows
        }
        order_types = {
            str(
                (row.raw_payload or {}).get("Trạng thái tạo đơn")
                or (row.raw_payload or {}).get("orderType")
                or "001-Xuất hàng"
            ).strip().upper()
            for row in source_rows
        }
        if len(customer_codes) != 1 or len(order_dates) != 1 or len(distributor_codes) != 1 or len(order_types) != 1:
            raise HTTPException(
                status_code=400,
                detail="Chỉ gộp được đơn Bấm đơn cùng khách hàng, ngày, loại đơn và Nhà phân phối.",
            )
        active_delivery_orders = [
            row.order_number
            for row in source_rows
            if row.order_number and _manual_order_in_active_delivery(db, row.order_number)
        ]
        if active_delivery_orders:
            raise HTTPException(
                status_code=409,
                detail=f"Đơn đã nằm trong yêu cầu xuất hàng, không thể gộp: {', '.join(active_delivery_orders)}.",
            )

    _enforce_today_only_for_non_admin(source_rows, is_admin=is_admin, action_label="gộp đơn")

    _check_orders_available_for_split_merge(db, order_nums, ignore_split_request_id=ignore_split_request_id)

    rep_order_num = (payload.representative_order_number or "").strip()
    if rep_order_num not in order_nums:
        rep_order_num = order_nums[0]
    rep_row = next((r for r in source_rows if r.order_number == rep_order_num), source_rows[0])
    rep_raw = dict(rep_row.raw_payload) if isinstance(rep_row.raw_payload, dict) else {}

    custom_cust_code = (payload.customer_code or "").strip()
    custom_cust_name = (payload.customer_name or "").strip()
    custom_cust_addr = (payload.customer_address or "").strip()
    custom_staff_code = (payload.staff_code or "").strip()
    custom_staff_name = (payload.staff_name or "").strip()
    delivery_code = (payload.delivery_employee_code or "").strip().upper()
    delivery_employee = None
    if delivery_code:
        delivery_employee = db.scalar(select(Employee).where(func.upper(func.trim(Employee.code)) == delivery_code))
        if delivery_employee is None or (delivery_employee.status or "").strip().lower() != "active":
            raise HTTPException(status_code=400, detail=f"Không tìm thấy NVGH đang hoạt động {delivery_code}.")

    final_cust_code = custom_cust_code or (
        rep_row.customer_code
        or _field(rep_raw, ("customerCode", "shopCode", "Mã KH"))
        or ""
    ).strip() or None
    final_cust_name = custom_cust_name or (
        rep_row.customer_name
        or _field(rep_raw, ("customerName", "shopName", "Tên KH"))
        or ""
    ).strip() or None
    final_cust_addr = custom_cust_addr or (
        _field(rep_raw, ("address", "customerAddress", "shipTo", "Địa chỉ"))
        or ""
    ).strip() or None
    final_staff_code = custom_staff_code or (
        _field(rep_raw, ("staffCode", "salesStaffCode", "Mã NVBH"))
        or ""
    ).strip() or None
    final_staff_name = custom_staff_name or (
        _field(rep_raw, ("staffName", "salesStaffName", "Tên NVBH"))
        or ""
    ).strip() or None

    ref_date = rep_row.order_created_date or date.today()
    prefix = f"GD-{ref_date:%y%m%d}-"
    existing_gd = db.scalars(
        select(VinamilkOrderSnapshot.order_number)
        .where(VinamilkOrderSnapshot.order_number.like(f"{prefix}%"))
        .distinct()
    ).all()
    max_seq = 0
    for code in existing_gd:
        if not code:
            continue
        tail = code[len(prefix):]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    new_order_num = f"{prefix}{max_seq + 1:03d}"

    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for row in source_rows:
        raw = row.raw_payload if isinstance(row.raw_payload, dict) else {}
        prod_code = (row.product_code or _field(raw, ("productCode", "itemCode", "sku", "Mã sản phẩm")) or "").strip().upper()
        promo_code = (_field(raw, ("Mã CTKM", "promotionCode", "campaignCode", "ctkmCode", "promotionId")) or "").strip().upper()
        key = (prod_code, promo_code)
        qty = _float_from_payload(raw, ("Số lượng", "quantity", "qty"))
        promo_qty = _float_from_payload(raw, ("Số lượng KM", "promotionQuantity", "freeQuantity", "giftQuantity"))
        val = _float_from_payload(raw, ("Giá trị", "totalValue", "total", "amount"))
        disc = _float_from_payload(raw, ("Số tiền CK", "totalDiscount", "discountAmount"))
        voucher = _float_from_payload(raw, ("Giảm giá voucher", "voucherAmount", "voucherDiscount"))

        if key not in grouped:
            grouped[key] = {
                "template_row": row,
                "template_raw": dict(raw),
                "qty": qty,
                "promo_qty": promo_qty,
                "val": val,
                "disc": disc,
                "voucher": voucher,
            }
        else:
            grouped[key]["qty"] += qty
            grouped[key]["promo_qty"] += promo_qty
            grouped[key]["val"] += val
            grouped[key]["disc"] += disc
            grouped[key]["voucher"] += voucher

    header_keys = (
        "createdAt", "createDate", "createdDate", "orderCreatedAt", "orderDate", "Ngày tạo", "Ngày",
        "deliveryDate", "deliveryAt", "deliveryConfirmedAt", "deliveryConfirmTime", "b2bDeliveryDate", "Ngày giao",
        "staffCode", "salesStaffCode", "Mã NVBH",
        "staffName", "salesStaffName", "Tên NVBH",
        "customerCode", "shopCode", "Mã KH",
        "customerName", "shopName", "Tên KH",
        "address", "customerAddress", "shipTo", "Địa chỉ",
        "initialOrderDate", "originalOrderDate", "Ngày đơn hàng gốc",
    )
    warehouse_updated = (
        True if any(r.warehouse_updated is True for r in source_rows)
        else (False if any(r.warehouse_updated is False for r in source_rows) else None)
    )
    returned = (
        all(r.returned is True for r in source_rows)
        if any(r.returned is not None for r in source_rows)
        else None
    )
    now = datetime.utcnow()
    replaced_str = ", ".join(order_nums)

    for line_idx, ((prod_code, promo_code), group_info) in enumerate(grouped.items(), start=1):
        t_row: VinamilkOrderSnapshot = group_info["template_row"]
        merged_raw = dict(group_info["template_raw"])
        merged_raw.pop("_manual_order", None)
        if is_manual_order_merge:
            merged_raw["_merged_from_manual_order"] = True
        for h_key in header_keys:
            if h_key in rep_raw:
                merged_raw[h_key] = rep_raw[h_key]

        if final_cust_code:
            merged_raw["Mã KH"] = final_cust_code
            merged_raw["customerCode"] = final_cust_code
            merged_raw["shopCode"] = final_cust_code
        if final_cust_name:
            merged_raw["Tên KH"] = final_cust_name
            merged_raw["customerName"] = final_cust_name
            merged_raw["shopName"] = final_cust_name
        if final_cust_addr:
            merged_raw["Địa chỉ"] = final_cust_addr
            merged_raw["address"] = final_cust_addr
            merged_raw["customerAddress"] = final_cust_addr
            merged_raw["shipTo"] = final_cust_addr
        if final_staff_code:
            merged_raw["Mã NVBH"] = final_staff_code
            merged_raw["staffCode"] = final_staff_code
            merged_raw["salesStaffCode"] = final_staff_code
        if final_staff_name:
            merged_raw["Tên NVBH"] = final_staff_name
            merged_raw["staffName"] = final_staff_name
            merged_raw["salesStaffName"] = final_staff_name
        merged_raw["Mã NVGH"] = delivery_employee.code if delivery_employee else ""
        merged_raw["Tên NVGH"] = delivery_employee.name if delivery_employee else ""

        fmt_q = _format_qty_value(group_info["qty"])
        fmt_p = _format_qty_value(group_info["promo_qty"])
        fmt_val = _format_qty_value(group_info["val"])
        fmt_disc = _format_qty_value(group_info["disc"])
        fmt_voucher = _format_qty_value(group_info["voucher"])

        merged_raw["Số đơn hàng"] = new_order_num
        merged_raw["orderNumber"] = new_order_num
        merged_raw["Số lượng"] = fmt_q
        merged_raw["quantity"] = fmt_q
        merged_raw["qty"] = fmt_q
        merged_raw["Số lượng KM"] = fmt_p
        merged_raw["promotionQuantity"] = fmt_p
        merged_raw["Giá trị"] = fmt_val
        merged_raw["totalValue"] = fmt_val
        merged_raw["Số tiền CK"] = fmt_disc
        merged_raw["totalDiscount"] = fmt_disc
        merged_raw["Giảm giá voucher"] = fmt_voucher
        merged_raw["voucherAmount"] = fmt_voucher
        merged_raw["orderStatus"] = "Đơn Gộp"
        merged_raw["status"] = "Đơn Gộp"
        merged_raw["Người thực hiện"] = actor
        merged_raw["performedBy"] = actor

        remote_key = hashlib.sha256(f"MERGE|{new_order_num}|{prod_code}|{promo_code}|{line_idx}".encode()).hexdigest()
        db.add(VinamilkOrderSnapshot(
            remote_key=remote_key,
            order_number=new_order_num,
            original_order_number=replaced_str[:120],
            customer_code=final_cust_code,
            customer_name=final_cust_name,
            product_code=t_row.product_code,
            product_name=t_row.product_name,
            status="Đơn Gộp",
            processing_status="Đơn Gộp",
            performed_by=actor,
            distributor_code=rep_row.distributor_code,
            sync_source=rep_row.sync_source,
            is_synthetic=True,
            warehouse_updated=warehouse_updated,
            returned=returned,
            order_created_date=rep_row.order_created_date,
            delivery_date=rep_row.delivery_date,
            synced_from=rep_row.synced_from,
            synced_to=rep_row.synced_to,
            synced_at=now,
            raw_payload=merged_raw,
        ))

    db.add(VinamilkOrderReplacement(
        new_order_number=new_order_num,
        replaced_order_number=replaced_str,
        replacement_type="MERGE",
        performed_by=actor,
        updated_at=now,
    ))
    db.commit()
    try:
        from app.services.delivery_order_service import sync_dos_after_split_or_merge
        sync_dos_after_split_or_merge(
            db,
            old_order_numbers=order_nums,
            new_order_numbers=[new_order_num],
            reason=f"Các đơn đã gộp thành {new_order_num}",
            performed_by=actor,
            commit=True,
        )
    except Exception:
        db.rollback()
    return {
        "new_order_number": new_order_num,
        "source_order_numbers": order_nums,
        "merged_order_numbers": order_nums,
        "replacement_type": "MERGE",
        "performed_by": actor,
    }


def _revert_split_or_merge_order(
    db: Session,
    order_number: str,
    is_admin: bool = True,
) -> dict[str, Any]:
    target = order_number.strip()
    if not target:
        raise HTTPException(status_code=400, detail="Mã đơn hàng không hợp lệ.")

    all_replacements = [
        item for item in db.scalars(select(VinamilkOrderReplacement)).all()
        if getattr(item, "replacement_type", "MANUAL") in ("SPLIT", "MERGE", "RETURN_NEGATIVE")
    ]
    matched_replacements: list[VinamilkOrderReplacement] = []
    direct = next((item for item in all_replacements if item.new_order_number == target), None)
    if direct is not None:
        if getattr(direct, "replacement_type", "") in ("SPLIT", "RETURN_NEGATIVE"):
            matched_replacements = [
                item for item in all_replacements
                if getattr(item, "replacement_type", "") == getattr(direct, "replacement_type", "")
                and item.replaced_order_number == direct.replaced_order_number
            ]
        else:
            matched_replacements = [direct]
    else:
        for item in all_replacements:
            old_parts = [part.strip() for part in (item.replaced_order_number or "").split(",") if part.strip()]
            if target in old_parts:
                matched_replacements.append(item)

    if not matched_replacements:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy thông tin Tách/Gộp cho đơn hàng {target}.")

    synthetic_orders = sorted({item.new_order_number for item in matched_replacements})
    restored_orders: list[str] = []
    for item in matched_replacements:
        for part in (item.replaced_order_number or "").split(","):
            clean = part.strip()
            if clean and clean not in restored_orders:
                restored_orders.append(clean)

    if not is_admin:
        involved_orders = list(dict.fromkeys([*synthetic_orders, *restored_orders]))
        involved_rows = db.scalars(
            select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.order_number.in_(involved_orders))
        ).all()
        _enforce_today_only_for_non_admin(involved_rows, is_admin=False, action_label="hoàn tác tách/gộp")

    # Nếu là đơn chốt giao 1 phần (có DO-TT-... gắn với đơn con) -> dùng luồng hoàn tác chốt giao 1 phần chuyên biệt
    has_partial_settled_do = bool(
        synthetic_orders
        and db.scalar(
            select(DeliveryOrder.id)
            .join(DeliveryOrderSource, DeliveryOrderSource.delivery_order_id == DeliveryOrder.id)
            .where(
                DeliveryOrderSource.order_number.in_(synthetic_orders),
                DeliveryOrder.code.like("DO-TT-%"),
            )
            .limit(1)
        )
        is not None
    )
    if has_partial_settled_do:
        return _revert_partial_delivery_settle(
            db=db,
            order_number=target,
            actor="admin" if is_admin else "user",
        )

    try:
        from app.services.delivery_order_service import ensure_orders_not_dispatched_in_do
        ensure_orders_not_dispatched_in_do(db, synthetic_orders, action_label="hoàn tác tách/gộp")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    is_return_negative_undo = all(
        getattr(item, "replacement_type", "") == "RETURN_NEGATIVE"
        for item in matched_replacements
    )
    for item in matched_replacements:
        db.delete(item)

    if synthetic_orders:
        db.execute(
            delete(VinamilkOrderSnapshot).where(
                VinamilkOrderSnapshot.order_number.in_(synthetic_orders),
                VinamilkOrderSnapshot.is_synthetic.is_(True),
            )
        )
    db.commit()
    try:
        from app.services.delivery_order_service import sync_dos_after_split_or_merge
        sync_dos_after_split_or_merge(
            db,
            old_order_numbers=synthetic_orders,
            new_order_numbers=[] if is_return_negative_undo else restored_orders,
            reason=f"Hoàn tác tách/gộp/trả âm dương đơn {', '.join(synthetic_orders)}",
            performed_by="Hệ thống",
            commit=True,
        )
    except Exception:
        db.rollback()
    return {
        "reverted_orders": synthetic_orders,
        "deleted_synthetic_orders": synthetic_orders,
        "restored_orders": restored_orders,
    }


def _date_value(value: str) -> date:
    for pattern in ("%d/%m/%Y", "%Y-%m-%d", "%d/%m/%Y %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value.strip(), pattern).date()
        except ValueError:
            continue
    raise ValueError(f"Ngày không hợp lệ: {value}")


def _field(row: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _row_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("rows", "list", "items", "content", "data"):
        if key not in payload:
            continue
        nested = payload[key]
        if isinstance(nested, list):
            return [row for row in nested if isinstance(row, dict)]
        rows = _row_list(nested)
        if rows or nested is None:
            return rows
    return [payload]


def _parse_optional_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return _date_value(value)
    except ValueError:
        return None


def _line_key(row: dict[str, Any]) -> str | None:
    return _field(row, ("lineId", "itemId", "orderItemId", "detailId", "id"))


def _quantity(value: Any) -> int:
    try:
        quantity = int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Số lượng không hợp lệ: {value}") from exc
    if quantity < 0:
        raise ValueError("Số lượng không được âm.")
    return quantity


def _parse_json_body(body: object) -> Any:
    text = str(body or "").strip()
    if not text:
        raise RuntimeError("Vinamilk trả về response rỗng.")
    if text.startswith("<"):
        raise RuntimeError("Vinamilk trả về trang HTML, có thể phiên đăng nhập đã hết hạn.")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        preview = " ".join(text[:200].split())
        raise RuntimeError(f"Vinamilk không trả về JSON hợp lệ: {preview}") from exc


def _save_snapshot(
    db: Session, payload: Any, from_date: date, to_date: date
) -> tuple[int, set[str]]:
    if not isinstance(payload, list) or any(not isinstance(row, dict) for row in payload):
        raise ValueError("Vinamilk trả về danh sách đơn hàng không hợp lệ; không thể đối soát snapshot.")
    rows = payload
    row_data_list = []
    incoming_order_numbers: set[str] = set()
    
    for row in rows:
        order_number = _field(row, ("orderNumber", "saleOrderNumber", "saleOrderCode", "orderCode", "Số đơn hàng"))
        if not order_number:
            raise ValueError("Vinamilk trả về dòng dữ liệu không có số đơn hàng; không thể đối soát snapshot.")
        product_code = _field(row, ("productCode", "itemCode", "sku", "Mã sản phẩm"))
        incoming_order_numbers.add(order_number)
        row_data_list.append((row, order_number, product_code))

    existing_order_numbers: set[str] = set()
    chunk_size = 500
    order_numbers = sorted(incoming_order_numbers)
    for i in range(0, len(order_numbers), chunk_size):
        existing_order_numbers.update(
            db.scalars(
                select(VinamilkOrderSnapshot.order_number).where(
                    VinamilkOrderSnapshot.order_number.in_(order_numbers[i:i + chunk_size])
                )
            ).all()
        )

    new_order_numbers = incoming_order_numbers - existing_order_numbers
    new_rows = [
        (row, order_number, product_code)
        for row, order_number, product_code in row_data_list
        if order_number in new_order_numbers
    ]

    saved = 0
    new_snapshots: dict[str, VinamilkOrderSnapshot] = {}
    for row, order_number, product_code in new_rows:
        line_id = _field(row, ("lineId", "itemId", "orderItemId", "detailId", "id"))
        identity = "|".join((order_number, product_code or "", line_id or ""))
        if not identity.strip("|"):
            identity = json.dumps(row, ensure_ascii=False, sort_keys=True, default=str)
        remote_key = hashlib.sha256(identity.encode()).hexdigest()
        snapshot = new_snapshots.get(remote_key)
        if snapshot is None:
            snapshot = VinamilkOrderSnapshot(remote_key=remote_key, raw_payload={})
            db.add(snapshot)
            new_snapshots[remote_key] = snapshot

        snapshot.order_number = order_number
        snapshot.original_order_number = _field(row, ("fromSaleOrderNumber", "originalOrderNumber", "fromSaleOrderCode", "originalOrderId"))
        snapshot.customer_code = _field(row, ("customerCode", "shopCode", "Mã KH"))
        snapshot.customer_name = _field(row, ("customerName", "shopName", "Tên KH"))
        snapshot.product_code = product_code
        snapshot.product_name = _field(row, ("productName", "itemName", "product", "Sản phẩm"))
        snapshot.status = _field(row, ("orderStatus", "status"))
        snapshot.performed_by = "Hệ thống"
        snapshot.order_created_date = (
            _parse_optional_date(_field(row, ("createdAt", "createDate", "createdDate", "orderCreatedAt", "orderDate", "Ngày")))
            or from_date
        )
        snapshot.delivery_date = _parse_optional_date(_field(row, ("deliveryDate", "deliveryAt", "deliveryConfirmedAt", "deliveryConfirmTime", "b2bDeliveryDate", "Ngày")))
        snapshot.synced_from = from_date
        snapshot.synced_to = to_date
        snapshot.synced_at = datetime.utcnow()
        snapshot.raw_payload = {**row, "Nguồn đồng bộ": "VINAMILK"}
        snapshot.sync_source = "VINAMILK"
        saved += 1
    db.flush()
    try:
        from app.crud.product import sync_products_from_system_data

        with db.begin_nested():
            sync_products_from_system_data(db, commit=False)
    except Exception as sync_prod_exc:
        logger.warning("sync_products_from_system_data skipped during snapshot save: %s", sync_prod_exc)

    try:
        from app.services.delivery_order_service import (
            auto_create_dos_for_orders,
            sync_draft_dos_from_snapshots,
        )

        touched_order_numbers = sorted(
            {
                (_field(row, ("orderNumber", "saleOrderNumber", "saleOrderCode", "orderCode", "Số đơn hàng")) or "").strip()
                for row in rows
            }
            - {""}
        )
        if touched_order_numbers:
            with db.begin_nested():
                sync_draft_dos_from_snapshots(
                    db,
                    touched_order_numbers,
                    performed_by="Hệ thống",
                    commit=False,
                )
        if new_order_numbers:
            with db.begin_nested():
                auto_create_dos_for_orders(
                    db,
                    list(new_order_numbers),
                    only_recent_days=2,
                    performed_by="Hệ thống",
                    commit=False,
                )
    except Exception as do_exc:
        logger.exception("Post-snapshot DO sync/auto-create failed: %s", do_exc)
    return saved, new_order_numbers

def read_cookie() -> str:
    if _runtime_cookie:
        return _runtime_cookie
    db_cookie = load_db_session_cookie()
    if db_cookie:
        return db_cookie
    local_cookie = dotenv_values(_ENV_LOCAL).get("VINAMILK_SESSION_COOKIE", "")
    return (local_cookie or settings.VINAMILK_SESSION_COOKIE).strip()


def _persist_cookie(cookie: str) -> None:
    if not cookie:
        return
    save_db_session_cookie(cookie)


async def refresh_cookie() -> str:
    global _runtime_cookie
    async with _cookie_refresh_lock:
        cookie = await asyncio.to_thread(login_and_get_cookie)
        if not cookie:
            raise RuntimeError("Đăng nhập thành công nhưng không tạo được cookie Vinamilk.")
        _runtime_cookie = cookie
        _persist_cookie(cookie)
        return cookie


@router.get("/vinamilk/credentials")
def get_vinamilk_credentials(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not _is_admin_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ tài khoản Admin mới được phép xem hoặc cập nhật tài khoản Vinamilk DMS.",
        )
    status_info = get_credentials_status(db)
    return {
        "username": status_info["username"],
        "has_password": status_info["has_password"],
        "source": status_info["source"],
        "has_session_cookie": bool(_runtime_cookie or status_info["has_session_cookie"]),
        "updated_by": status_info["updated_by"],
        "updated_at": _iso_utc(status_info["updated_at"]),
    }


@router.put("/vinamilk/credentials")
async def update_vinamilk_credentials(
    payload: VinamilkCredentialUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    global _runtime_cookie
    if not _is_admin_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ tài khoản Admin mới được phép cập nhật tài khoản Vinamilk DMS.",
        )
    clean_username = payload.username.strip()
    if not clean_username:
        raise HTTPException(status_code=400, detail="Tên đăng nhập Vinamilk DMS không được để trống.")

    raw_password = (payload.password or "").strip() or None
    existing_creds = load_db_credentials(db)
    if raw_password is None and existing_creds is None:
        raise HTTPException(
            status_code=400,
            detail="Vui lòng nhập mật khẩu Vinamilk DMS.",
        )
    effective_password = raw_password or (existing_creds[1] if existing_creds else "")

    new_cookie: str | None = None
    verified = False
    if payload.verify_login:
        try:
            async with _cookie_refresh_lock:
                new_cookie = await asyncio.to_thread(
                    login_and_get_cookie,
                    clean_username,
                    effective_password,
                )
            verified = bool(new_cookie)
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Đăng nhập thử vào Vinamilk DMS thất bại: {exc}",
            ) from exc

    actor = getattr(current_user, "username", None) or "admin"
    try:
        record = upsert_db_credentials(
            db,
            username=clean_username,
            password=raw_password,
            updated_by=actor,
            session_cookie=new_cookie,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if new_cookie:
        _runtime_cookie = new_cookie
        _persist_cookie(new_cookie)
    else:
        _runtime_cookie = ""

    return {
        "username": record.username,
        "has_password": True,
        "source": "DATABASE",
        "verified": verified,
        "has_session_cookie": bool(_runtime_cookie or record.session_cookie),
        "updated_by": record.updated_by,
        "updated_at": _iso_utc(record.updated_at),
    }


def _browser_cookies(session_cookie: str) -> list[dict[str, str]]:
    return [
        {
            "name": part.split("=", 1)[0].strip(),
            "value": part.split("=", 1)[1].strip(),
            "domain": "vinamilk.dmsone.vn",
            "path": "/",
        }
        for part in session_cookie.split(";")
        if "=" in part and part.split("=", 1)[0].strip()
    ]


def _fetch_vinamilk_sync(session_cookie: str, form: dict[str, str]) -> dict[str, object]:
    """Gọi DMS bằng HTTP client thuần (httpx). Nhanh, nhẹ, không cần Chromium/Playwright."""
    import io
    import openpyxl

    form["page"] = str(form.get("page", "1"))
    form["rows"] = str(form.get("rows", "2000"))

    from_date = form.get("fromDate", "")
    to_date = form.get("toDate", "")
    if "-" in from_date:
        from_date = "/".join(reversed(from_date.split("-")))
    if "-" in to_date:
        to_date = "/".join(reversed(to_date.split("-")))

    export_form = {
        "orderNumber": "",
        "refOrderNumber": "",
        "fromDate": from_date,
        "toDate": to_date,
        "deliveryDate": "",
        "customerCode": "",
        "customerName": "",
        "orderSource": "0",
        "priorityCode": "-1",
        "csvStatus": "",
        "xmlStatus": "",
        "saleStaff": "",
        "deliveryStaff": "",
        "orderType": "IN",
        "saleOrderType": "-1",
        "reportCode": "1790085269000",
        "reportFormId": "",
    }
    # Mặc định chỉ lấy đơn ở trạng thái "Đã cập nhật" (approved=1, approvedStep=3)
    scope = form.get("scope", "warehouse")
    if scope == "warehouse":
        del export_form["saleOrderType"]
        export_form.update({"approved": "1", "approvedStep": "3"})

    cookie_dict = {}
    for part in (session_cookie or "").split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            if k.strip():
                cookie_dict[k.strip()] = v.strip()

    req_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": "https://vinamilk.dmsone.vn/sale-product/search-sale/info",
        "Origin": "https://vinamilk.dmsone.vn",
    }

    with httpx.Client(timeout=60.0, headers=req_headers, cookies=cookie_dict, follow_redirects=True) as client:
        resp = client.post(
            "https://vinamilk.dmsone.vn/sale-product/search-sale/export-excel",
            data=export_form,
        )

        if resp.status_code in (401, 403) or resp.headers.get("requires_auth") == "1":
            return {"status": 401, "body": ""}

        if resp.content.startswith(b"PK\x03\x04"):
            excel_bytes = resp.content
        else:
            try:
                data = resp.json()
            except Exception:
                return {"status": 401, "body": ""}

            if data and data.get("hasData") is False and not data.get("path"):
                return {"status": 200, "body": "[]"}
            if not data or not data.get("path"):
                raise RuntimeError(f"Failed to export excel: {data}")

            file_url = data["path"]
            if not file_url.startswith("http"):
                file_url = "https://vinamilk.dmsone.vn" + file_url

            dl_resp = client.get(file_url)
            if dl_resp.status_code != 200:
                raise RuntimeError(
                    f"Không thể tải file excel từ DMS (HTTP {dl_resp.status_code})"
                )
            excel_bytes = dl_resp.content
        workbook = openpyxl.load_workbook(io.BytesIO(excel_bytes), data_only=True)
        sheet = workbook.active
        headers = [cell.value for cell in sheet[1]]
        rows = []
        for row in sheet.iter_rows(min_row=2, values_only=True):
            row_dict = dict(zip(headers, row))
            if row_dict.get("Số đơn hàng") and str(row_dict.get("Số đơn hàng")) != "None":
                for key, value in row_dict.items():
                    if hasattr(value, "isoformat"):
                        row_dict[key] = value.isoformat()
                rows.append(row_dict)

        return {"status": 200, "body": json.dumps(rows)}


async def fetch_vinamilk(session_cookie: str, form: dict[str, str]) -> dict[str, object]:
    try:
        return await asyncio.to_thread(_fetch_vinamilk_sync, session_cookie, form)
    except Exception as exc:
        detail = str(exc).strip() or repr(exc)
        raise RuntimeError(f"Không thể kết nối hoặc tải dữ liệu từ Vinamilk DMS: {type(exc).__name__}: {detail}") from exc


async def _fetch_vinamilk_payload(session_cookie: str, form: dict[str, str]) -> tuple[str, Any]:
    if not session_cookie:
        session_cookie = await refresh_cookie()
    try:
        result = await fetch_vinamilk(session_cookie, form)
    except Exception:
        # Khi cookie cũ hết hạn hoặc bị lỗi kết nối, tự động đăng nhập lại để lấy cookie mới và thử lại
        session_cookie = await refresh_cookie()
        result = await fetch_vinamilk(session_cookie, form)

    if result["status"] in (401, 403):
        session_cookie = await refresh_cookie()
        result = await fetch_vinamilk(session_cookie, form)
    if result["status"] >= 400:
        raise RuntimeError(f"Vinamilk trả về HTTP {result['status']}.")
    try:
        payload = _parse_json_body(result["body"])
    except RuntimeError:
        session_cookie = await refresh_cookie()
        result = await fetch_vinamilk(session_cookie, form)
        if result["status"] >= 400:
            raise RuntimeError(f"Vinamilk trả về HTTP {result['status']}.")
        payload = _parse_json_body(result["body"])
    return session_cookie, payload


async def sync_vinamilk_day(
    db: Session, day_form: dict[str, str], day: date, session_cookie: str
) -> tuple[str, int]:
    """Đồng bộ 1 ngày: chỉ lấy các đơn ở trạng thái đã cập nhật (approved=1, approvedStep=3)
    và dọn các đơn Vinamilk chưa cập nhật kho trong ngày (trừ đơn đã có chứng từ xuất kho)."""
    from app.services.supplier_connectors import reconcile_unupdated_vinamilk_snapshots

    session_cookie, payload = await _fetch_vinamilk_payload(
        session_cookie, {**day_form, "scope": "warehouse"}
    )
    row_count, new_order_numbers = _save_snapshot(db, payload, day, day)
    warehouse_orders = _order_numbers(payload)
    _apply_scoped_states(db, day, warehouse_orders, new_order_numbers)
    reconcile_unupdated_vinamilk_snapshots(
        db,
        distributor_code=None,
        from_date=day,
        to_date=day,
        valid_remote_order_numbers=warehouse_orders,
        commit=False,
    )
    db.commit()
    return session_cookie, row_count


@router.post("/vinamilk")
async def trigger_sync(request: VinamilkSearchRequest, db: Session = Depends(get_db)):
    form = request.model_dump()
    form["page"] = str(form["page"])
    form["rows"] = str(form["rows"])
    from_date = _date_value(request.fromDate)
    to_date = _date_value(request.toDate)
    try:
        days = list(iter_inclusive_dates(from_date, to_date))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    sync_run = VinamilkSyncRun(from_date=from_date, to_date=to_date, status="RUNNING")
    db.add(sync_run)
    db.commit()

    session_cookie = read_cookie()
    day_results: list[dict[str, Any]] = []
    saved_total = 0
    try:
        for day in days:
            day_form = {**form, "fromDate": day.strftime("%d/%m/%Y"), "toDate": day.strftime("%d/%m/%Y")}
            try:
                session_cookie, row_count = await sync_vinamilk_day(db, day_form, day, session_cookie)
                saved_total += row_count
                day_results.append({"date": day.isoformat(), "status": "SUCCESS", "row_count": row_count})
            except (RuntimeError, ValueError) as day_exc:
                db.rollback()
                day_results.append({"date": day.isoformat(), "status": "FAILED", "row_count": 0, "error": str(day_exc)})

        failed_days = [item for item in day_results if item["status"] == "FAILED"]
        succeeded_days = [item for item in day_results if item["status"] == "SUCCESS"]
        if not succeeded_days:
            raise RuntimeError(
                failed_days[0]["error"] if len(failed_days) == 1 else
                "Không đồng bộ được ngày nào: " + "; ".join(f"{item['date']}: {item['error']}" for item in failed_days)
            )
        sync_run.status = "PARTIAL" if failed_days else "SUCCESS"
        sync_run.row_count = saved_total
        sync_run.finished_at = datetime.utcnow()
        sync_run.error_message = (
            "; ".join(f"{item['date']}: {item['error']}" for item in failed_days) if failed_days else None
        )
        db.add(sync_run)
        db.commit()
        return {
            "rows": [],
            "row_count": saved_total,
            "days_total": len(days),
            "days_succeeded": len(succeeded_days),
            "days_failed": [item["date"] for item in failed_days],
            "day_results": day_results,
            "status": sync_run.status,
            "synced_at": _iso_utc(sync_run.finished_at),
        }
    except (RuntimeError, ValueError) as exc:
        db.rollback()
        sync_run.status = "FAILED"
        sync_run.row_count = saved_total
        sync_run.error_message = str(exc)
        sync_run.finished_at = datetime.utcnow()
        db.add(sync_run)
        db.commit()
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _resolve_user_distributor_code(db: Session, current_user: User | None) -> str | None:
    if current_user is None:
        return None
    from app.core.auth import get_request_distributor_id_header

    user_dist_id = getattr(current_user, "distributor_id", None)
    if user_dist_id is None:
        user_dist_id = get_request_distributor_id_header()
    if user_dist_id is None:
        return None
    dist = getattr(current_user, "distributor", None)
    if dist is None or dist.id != user_dist_id:
        dist = db.get(Distributor, user_dist_id)
    return (dist.code or "").strip().upper() if dist and dist.code else None


def _snapshot_effective_distributor_code(row: VinamilkOrderSnapshot) -> str:
    col_code = (getattr(row, "distributor_code", None) or "").strip().upper()
    if col_code:
        return col_code
    raw = row.raw_payload if isinstance(row.raw_payload, dict) else {}
    return (_field(raw, ("Mã NPP", "distributorCode")) or "").strip().upper()


def _ensure_snapshot_order_in_scope(db: Session, order_number: str, current_user: User | None) -> None:
    user_dist_code = _resolve_user_distributor_code(db, current_user)
    if not user_dist_code:
        return
    clean_num = (order_number or "").strip().upper()
    if not clean_num:
        return
    dist_codes = {
        (c or "").strip().upper()
        for c in db.scalars(
            select(VinamilkOrderSnapshot.distributor_code).where(
                func.upper(VinamilkOrderSnapshot.order_number) == clean_num
            )
        ).all()
        if (c or "").strip()
    }
    if dist_codes and user_dist_code not in dist_codes:
        raise HTTPException(
            status_code=403,
            detail="Bạn không có quyền thao tác trên đơn hàng của Nhà phân phối khác.",
        )


@router.get("/vinamilk-orders")
def list_local_vinamilk_orders(
    from_date: date,
    to_date: date,
    source: str = Query(default="manual", pattern="^(manual|sync)$"),
    search: str | None = Query(default=None),
    status: str | None = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=2000, ge=1, le=2000),
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_current_user),
    order_number: str | None = None,
    distributor_code: str | None = None,
    include_product_lookup: bool = True,
):
    filters = [
        VinamilkOrderSnapshot.order_created_date >= from_date,
        VinamilkOrderSnapshot.order_created_date <= to_date,
    ]
    if order_number is not None:
        filters.append(VinamilkOrderSnapshot.order_number == order_number)
    if search and search.strip():
        term = f"%{search.strip()}%"
        filters.append(or_(
            VinamilkOrderSnapshot.order_number.ilike(term),
            VinamilkOrderSnapshot.customer_code.ilike(term),
            VinamilkOrderSnapshot.customer_name.ilike(term),
            VinamilkOrderSnapshot.product_code.ilike(term),
            VinamilkOrderSnapshot.product_name.ilike(term),
        ))
    if status:
        filters.append(VinamilkOrderSnapshot.status == status)
    user_dist_id = getattr(current_user, "distributor_id", None) if current_user else None
    user_dist_code = _resolve_user_distributor_code(db, current_user)
    req_dist_code = (distributor_code or "").strip().upper() or None
    if user_dist_id is not None:
        if req_dist_code and user_dist_code and req_dist_code != user_dist_code:
            raise HTTPException(
                status_code=403,
                detail="Bạn không có quyền truy cập đơn hàng của Nhà phân phối khác.",
            )
        effective_dist_code = user_dist_code
    else:
        effective_dist_code = req_dist_code or user_dist_code
    all_dist_rows = db.scalars(select(Distributor)).all()
    distributors_by_code = {
        (distributor.code or "").strip().upper(): distributor
        for distributor in all_dist_rows
        if (distributor.code or "").strip()
    }
    distributors_by_id = {distributor.id: distributor for distributor in distributors_by_code.values()}
    all_supplier_configs = db.scalars(select(DistributorSupplierConfig)).all()
    active_supplier_distributor_codes: dict[str, set[str]] = defaultdict(set)
    all_supplier_distributor_codes: dict[str, set[str]] = defaultdict(set)
    latest_supplier_sync: datetime | None = None
    for config in all_supplier_configs:
        distributor = distributors_by_id.get(config.distributor_id)
        if distributor and config.supplier_code:
            sup_key = config.supplier_code.strip().upper()
            d_code_upper = distributor.code.strip().upper()
            all_supplier_distributor_codes[sup_key].add(d_code_upper)
            if (config.status or "active").strip().lower() == "active":
                active_supplier_distributor_codes[sup_key].add(d_code_upper)
            if (
                config.last_synced_at is not None
                and (effective_dist_code is None or d_code_upper == effective_dist_code)
                and (latest_supplier_sync is None or config.last_synced_at > latest_supplier_sync)
            ):
                latest_supplier_sync = config.last_synced_at
    supplier_distributor_codes: dict[str, set[str]] = {
        sup_key: (active_supplier_distributor_codes.get(sup_key) or d_codes)
        for sup_key, d_codes in all_supplier_distributor_codes.items()
    }

    payload_sync_source_upper = func.upper(
        func.trim(
            func.coalesce(
                VinamilkOrderSnapshot.sync_source,
                VinamilkOrderSnapshot.raw_payload["Nguồn đồng bộ"].as_string(),
                "",
            )
        )
    )
    non_external_sync_sources = ("", "VINAMILK", "TỰ TẠO", "TÁCH/GỘP", "RETURN_COMPENSATION")

    is_default_legacy_dist = False
    if effective_dist_code:
        payload_dist_code = VinamilkOrderSnapshot.raw_payload["Mã NPP"].as_string()
        payload_sync_source = func.coalesce(
            VinamilkOrderSnapshot.sync_source,
            VinamilkOrderSnapshot.raw_payload["Nguồn đồng bộ"].as_string(),
        )
        dist_conditions = [
            VinamilkOrderSnapshot.distributor_code == effective_dist_code,
            func.upper(VinamilkOrderSnapshot.performed_by) == effective_dist_code,
            func.upper(payload_dist_code) == effective_dist_code,
        ]
        target_dist_obj = distributors_by_code.get(effective_dist_code)
        # Bao gồm các đơn có processing_status = 'NCC:<SUPPLIER>' hoặc Nguồn đồng bộ thuộc duy nhất NPP này (VD: NCC:NAZZY -> NPP-MAIGOLD)
        exclusive_suppliers = [
            sup_code
            for sup_code, d_codes in supplier_distributor_codes.items()
            if d_codes == {effective_dist_code}
        ]
        if exclusive_suppliers:
            exclusive_ncc_statuses = [f"NCC:{sup_code}" for sup_code in exclusive_suppliers]
            dist_conditions.append(
                func.upper(VinamilkOrderSnapshot.processing_status).in_(exclusive_ncc_statuses)
            )
            dist_conditions.append(
                func.upper(payload_sync_source).in_(exclusive_suppliers)
            )
        is_default_legacy_dist = (
            user_dist_id == 1
            or effective_dist_code == "NPP-MAIGOLD"
            or (target_dist_obj is not None and target_dist_obj.id == 1)
        )
        if is_default_legacy_dist:
            dist_conditions.append(
                and_(
                    or_(
                        VinamilkOrderSnapshot.performed_by.is_(None),
                        VinamilkOrderSnapshot.performed_by == "",
                        func.lower(VinamilkOrderSnapshot.performed_by) == "hệ thống",
                    ),
                    or_(payload_dist_code.is_(None), payload_dist_code == ""),
                )
            )
        filters.append(or_(*dist_conditions))

        # Ẩn các đơn đồng bộ từ nguồn NCC đã bị xóa khỏi NPP này (cả processing_status=NCC:* lẫn raw_payload['Nguồn đồng bộ'])
        configured_sups_for_dist = [
            sup_code
            for sup_code, d_codes in all_supplier_distributor_codes.items()
            if effective_dist_code in d_codes
        ]
        configured_ncc_for_dist = [f"NCC:{sup_code}" for sup_code in configured_sups_for_dist]
        if configured_ncc_for_dist:
            filters.append(
                or_(
                    VinamilkOrderSnapshot.processing_status.is_(None),
                    ~func.upper(VinamilkOrderSnapshot.processing_status).like("NCC:%"),
                    func.upper(VinamilkOrderSnapshot.processing_status).in_(configured_ncc_for_dist),
                )
            )
        else:
            filters.append(
                or_(
                    VinamilkOrderSnapshot.processing_status.is_(None),
                    ~func.upper(VinamilkOrderSnapshot.processing_status).like("NCC:%"),
                )
            )
        allowed_sync_sources = [*non_external_sync_sources, *configured_sups_for_dist]
        filters.append(payload_sync_source_upper.in_(allowed_sync_sources))
    else:
        # Khi xem tất cả NPP: ẩn mọi đơn NCC đã bị xóa khỏi NPP sở hữu nó (kể cả khi NPP khác vẫn còn cấu hình NCC đó)
        payload_dist_upper = func.upper(
            func.trim(func.coalesce(VinamilkOrderSnapshot.raw_payload["Mã NPP"].as_string(), ""))
        )
        performed_by_upper = func.upper(func.trim(func.coalesce(VinamilkOrderSnapshot.performed_by, "")))
        row_has_no_explicit_dist = and_(
            payload_dist_upper == "",
            performed_by_upper.in_(("", "HỆ THỐNG")),
        )
        valid_ncc_status_clauses = [
            VinamilkOrderSnapshot.processing_status.is_(None),
            ~func.upper(VinamilkOrderSnapshot.processing_status).like("NCC:%"),
        ]
        valid_sync_source_clauses = [
            payload_sync_source_upper.in_(non_external_sync_sources),
        ]
        for sup_code, d_codes in all_supplier_distributor_codes.items():
            d_list = sorted(d_codes)
            dist_match = or_(
                payload_dist_upper.in_(d_list),
                and_(payload_dist_upper == "", performed_by_upper.in_(d_list)),
                row_has_no_explicit_dist,
            )
            valid_ncc_status_clauses.append(
                and_(
                    func.upper(VinamilkOrderSnapshot.processing_status) == f"NCC:{sup_code}",
                    dist_match,
                )
            )
            valid_sync_source_clauses.append(
                and_(
                    payload_sync_source_upper == sup_code,
                    dist_match,
                )
            )
        filters.append(or_(*valid_ncc_status_clauses))
        filters.append(or_(*valid_sync_source_clauses))
    snapshot_total = db.scalar(select(func.count()).select_from(VinamilkOrderSnapshot).where(*filters)) or 0
    raw_snapshot_total = snapshot_total
    rows = db.scalars(
        select(VinamilkOrderSnapshot)
        .where(*filters)
        .order_by(VinamilkOrderSnapshot.order_created_date.desc(), VinamilkOrderSnapshot.id.desc())
        .offset(skip)
        .limit(limit)
    ).all()
    raw_snapshot_count = len(rows)

    latest = db.scalar(select(VinamilkSyncRun).where(
        VinamilkSyncRun.from_date <= to_date,
        VinamilkSyncRun.to_date >= from_date,
        VinamilkSyncRun.status.in_(("SUCCESS", "PARTIAL")),
    ).order_by(VinamilkSyncRun.finished_at.desc()))
    last_synced_at = max(
        (
            timestamp
            for timestamp in (
                latest.finished_at if latest else None,
                latest_supplier_sync,
            )
            if timestamp is not None
        ),
        default=None,
    )
    allocations_by_snapshot: dict[int, list[VinamilkOrderAllocation]] = defaultdict(list)
    if source != "sync" and rows:
        allocations = db.scalars(
            select(VinamilkOrderAllocation)
            .where(VinamilkOrderAllocation.snapshot_id.in_([row.id for row in rows]))
            .order_by(VinamilkOrderAllocation.id)
        ).all()
        for allocation in allocations:
            allocations_by_snapshot[allocation.snapshot_id].append(allocation)
    customer_codes = {
        (
            row.customer_code
            or _field(row.raw_payload, ("customerCode", "shopCode", "Mã KH"))
            or ""
        ).strip().upper()
        for row in rows
    }
    customer_codes.discard("")
    customer_code_suffixes = {code[-3:] for code in customer_codes if len(code) >= 3}
    customer_match = (
        or_(
            func.upper(func.trim(Customer.code)).in_(customer_codes),
            func.substr(func.upper(func.trim(Customer.code)), -3, 3).in_(
                customer_code_suffixes
            ),
        )
        if customer_codes
        else Customer.id == -1
    )
    customer_manager_by_code: dict[str, tuple[str | None, str | None]] = {}
    customer_managers_by_suffix: dict[str, list[tuple[str | None, str | None]]] = defaultdict(list)
    customers_by_code: dict[str, str | None] = {}
    customers_by_suffix: dict[str, list[str | None]] = defaultdict(list)
    if customer_codes:
        # Gộp truy vấn Customer + Store thành 1 query duy nhất (tránh quét bảng customers 2 lần)
        customer_rows = db.execute(
            select(Customer.code, Customer.manager_code, Customer.manager_name, Store.name)
            .outerjoin(Store, Customer.store_id == Store.id)
            .where(customer_match)
        ).all()
        for customer_code, manager_code, manager_name, store_name in customer_rows:
            normalized_code = (customer_code or "").strip().upper()
            if not normalized_code:
                continue
            customers_by_code[normalized_code] = store_name
            if len(normalized_code) >= 3:
                customers_by_suffix[normalized_code[-3:]].append(store_name)
            if manager_code is not None or manager_name is not None:
                assignment = (manager_code, manager_name)
                customer_manager_by_code[normalized_code] = assignment
                if len(normalized_code) >= 3:
                    customer_managers_by_suffix[normalized_code[-3:]].append(assignment)
    output_rows: list[dict[str, Any]] = []
    replaced_by: dict[str, list[str]] = defaultdict(list)
    replaced_order_for: dict[str, str] = {}
    replacement_type_for: dict[str, str] = {}
    replacement_actor_for: dict[str, str] = {}
    merged_source_orders: set[str] = set()
    pending_split_for: dict[str, VinamilkOrderSplitRequest] = {}
    if rows:
        all_replacements = db.scalars(select(VinamilkOrderReplacement)).all()
        for replacement in all_replacements:
            replaced_order_for[replacement.new_order_number] = replacement.replaced_order_number
            rep_type = getattr(replacement, "replacement_type", "MANUAL") or "MANUAL"
            replacement_type_for[replacement.new_order_number] = rep_type
            rep_actor = (getattr(replacement, "performed_by", None) or "").strip()
            if rep_actor:
                replacement_actor_for[replacement.new_order_number] = rep_actor
            for old_part in (replacement.replaced_order_number or "").split(","):
                old_clean = old_part.strip()
                if old_clean:
                    if replacement.new_order_number not in replaced_by[old_clean]:
                        replaced_by[old_clean].append(replacement.new_order_number)
                    if rep_type in ("MERGE", "SPLIT"):
                        merged_source_orders.add(old_clean.upper())
                    if old_clean not in replacement_type_for:
                        replacement_type_for[old_clean] = rep_type
        pending_reqs = db.scalars(
            select(VinamilkOrderSplitRequest)
            .where(VinamilkOrderSplitRequest.status == "PENDING")
            .order_by(VinamilkOrderSplitRequest.id.desc())
        ).all()
        for req_item in pending_reqs:
            for src_num in _split_request_order_numbers(req_item):
                if src_num not in pending_split_for:
                    pending_split_for[src_num] = req_item

    order_numbers = {
        (row.order_number or "").strip().upper()
        for row in rows
        if (row.order_number or "").strip()
    }
    product_codes = {
        (row.product_code or "").strip().upper()
        for row in rows
        if (row.product_code or "").strip()
    }
    products_by_sku = {}
    dist_product_name_by_code: dict[str, str] = {}
    if include_product_lookup and product_codes:
        product_stmt = (
            select(DistributorProduct)
            .where(func.upper(DistributorProduct.distributor_sku).in_(product_codes))
            .order_by(DistributorProduct.id.asc())
        )
        for product in db.scalars(product_stmt):
            if product.distributor_sku:
                key = product.distributor_sku.strip().upper()
                products_by_sku.setdefault(key, product)
                if product.distributor_product_name and key not in dist_product_name_by_code:
                    dist_product_name_by_code[key] = product.distributor_product_name.strip()

    order_delivery_status: dict[str, str] = {}
    delivery_assignments: dict[tuple[str, date | None], dict[str, str]] = defaultdict(dict)

    # Batch-load nhân viên để ánh xạ Mã NVBH trên đơn Vinamilk/DMS -> Tên nhân viên đăng ký
    employees_by_staff_key: dict[str, Employee] = {}
    try:
        all_employees = db.scalars(select(Employee)).all()
        for emp in all_employees:
            for raw_k in (emp.vinamilk_code, emp.code):
                k = (raw_k or "").strip().upper()
                if not k:
                    continue
                if k not in employees_by_staff_key:
                    employees_by_staff_key[k] = emp
                stripped = k.lstrip("0")
                if stripped and stripped not in employees_by_staff_key:
                    employees_by_staff_key[stripped] = emp
    except Exception:
        employees_by_staff_key = {}
    try:
        if order_numbers:
            # Gộp 2 truy vấn DeliveryRequestOrder + DeliveryRequest thành 1 query duy nhất
            dr_rows = db.execute(
                select(
                    DeliveryRequestOrder.order_number,
                    DeliveryRequestOrder.order_date,
                    DeliveryRequestOrder.employee_code,
                    DeliveryRequestOrder.employee_name,
                    DeliveryRequest.status,
                    DeliveryRequestOrder.delivery_status,
                )
                .join(
                    DeliveryRequest,
                    DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id,
                )
                .where(
                    func.upper(func.trim(DeliveryRequestOrder.order_number)).in_(
                        order_numbers
                    )
                )
                .order_by(DeliveryRequest.created_at.desc(), DeliveryRequest.id.desc())
            ).all()
            delivery_status_labels = {
                "DRAFT": "Chờ duyệt",
                "SUBMITTED": "Chờ xuất kho",
                "RECEIVED": "Chờ xuất kho",
                "COMPLETED": "Đã xuất kho",
                "CANCELLED": "Đã hủy yêu cầu",
            }
            for o_num, order_date, emp_code, emp_name, req_status, order_deliv_status in dr_rows:
                if not o_num:
                    continue
                key = o_num.strip().upper()
                if key not in order_delivery_status:
                    if req_status == "COMPLETED" and order_deliv_status == "IN_TRANSIT":
                        order_delivery_status[key] = "Đang giao hàng"
                    elif req_status == "COMPLETED" and order_deliv_status == "PARTIAL_DELIVERED":
                        order_delivery_status[key] = "Giao 1 phần"
                    elif req_status == "COMPLETED" and order_deliv_status == "DELIVERED":
                        order_delivery_status[key] = "Đã giao"
                    elif req_status == "COMPLETED" and order_deliv_status == "FAILED":
                        order_delivery_status[key] = "Giao thất bại"
                    elif req_status == "COMPLETED" and order_deliv_status == "RETURNED_ALL":
                        order_delivery_status[key] = "Đã trả toàn bộ"
                    else:
                        order_delivery_status[key] = delivery_status_labels.get(req_status, "Chưa yêu cầu")
                if req_status in ("SUBMITTED", "RECEIVED", "COMPLETED"):
                    normalized_code = (emp_code or "").strip()
                    if normalized_code:
                        employees = delivery_assignments[(key, order_date)]
                        employee_code = normalized_code.upper()
                        employee_name = (emp_name or "").strip()
                        if employee_code not in employees or employee_name:
                            employees[employee_code] = employee_name
    except Exception:
        pass
    for row in rows:
        order_num = row.order_number or ""
        rep_order = replaced_order_for.get(order_num)
        rep_by_list = replaced_by.get(order_num, [])
        pending_req = pending_split_for.get(order_num)
        rep_type = replacement_type_for.get(order_num)
        if rep_order:
            if rep_type == "RECONCILE_REPLACED":
                replacement_display = f"Khớp: {rep_order}"
                order_note = f"Khớp bù đơn đã giao: {rep_order}"
            else:
                replacement_display = f"TT: {rep_order}"
                if rep_type == "SPLIT":
                    order_note = f"Tách từ đơn: {rep_order}"
                elif rep_type == "MERGE":
                    order_note = f"Gộp từ đơn: {rep_order}"
                else:
                    order_note = f"Thay thế đơn: {rep_order}"
        elif rep_by_list:
            joined_rep_by = ", ".join(rep_by_list)
            if rep_type == "RECONCILE_REPLACED":
                replacement_display = f"Khớp DMS: {joined_rep_by}"
                order_note = f"Đã khớp đơn DMS đánh lại: {joined_rep_by}"
            else:
                replacement_display = f"BTT: {joined_rep_by}"
                if rep_type == "SPLIT":
                    order_note = f"Đã tách thành: {joined_rep_by}"
                elif rep_type == "MERGE":
                    order_note = f"Đã gộp vào đơn: {joined_rep_by}"
                else:
                    order_note = f"Bị thay thế bởi: {joined_rep_by}"
        elif pending_req:
            replacement_display = f"Chờ KT duyệt tách (#{pending_req.id})"
            order_note = f"Chờ KT duyệt tách (#{pending_req.id})"
        else:
            replacement_display = None
            order_note = None

        is_merged_source = order_num.strip().upper() in merged_source_orders
        is_partial_settled_child = bool(
            isinstance(row.raw_payload, dict) and row.raw_payload.get("_partial_delivery_from")
        )

        # Tình trạng xuất kho / duyệt đơn từ Yêu cầu xuất hàng (DeliveryRequest)
        d_status = None if is_merged_source else order_delivery_status.get(order_num.upper())
        if is_partial_settled_child:
            d_status = "Đã giao"
        elif not d_status and rep_order:
            for old_part in [p.strip().upper() for p in rep_order.split(",") if p.strip()]:
                if old_part in order_delivery_status:
                    d_status = order_delivery_status[old_part]
                    break
        if not d_status and rep_by_list:
            sub_statuses = [order_delivery_status.get(s.upper(), "Chưa yêu cầu") for s in rep_by_list]
            if sub_statuses:
                if all(status == "Đã xuất kho" for status in sub_statuses):
                    d_status = "Đã xuất kho"
                elif any(status == "Đã xuất kho" for status in sub_statuses):
                    d_status = "Đã xuất một phần"
                else:
                    progress = {
                        "Chưa yêu cầu": 0,
                        "Đã hủy yêu cầu": 0,
                        "Chờ Admin duyệt": 1,
                        "Đã duyệt - chờ kho nhận": 2,
                        "Đã nhận - đang xuất kho": 3,
                    }
                    d_status = min(sub_statuses, key=lambda status: progress.get(status, 0))
        if is_merged_source:
            d_status = "Không áp dụng"
        elif rep_type == "RECONCILE_REPLACED" and rep_order:
            d_status = "Giao 1 phần/ Đã hủy"
        elif rep_type == "PARTIAL_RETURN" and rep_order:
            d_status = "Đã giao (TT)"
        elif rep_type == "PARTIAL_RETURN" and rep_by_list:
            d_status = "Giao 1 phần/ Đã hủy"

        raw_proc = (getattr(row, "processing_status", None) or "").strip()
        clean_raw_proc = "" if (raw_proc.upper().startswith("NCC:") or raw_proc == "Đã cập nhật kho") else raw_proc
        if is_merged_source:
            proc_status = "Đã Hủy"
        elif is_partial_settled_child:
            proc_status = "Đã giao"
        elif rep_type == "RECONCILE_REPLACED" and rep_order:
            proc_status = "Giao 1 phần/ Đã hủy"
        elif rep_type == "PARTIAL_RETURN" and rep_order:
            proc_status = "Đã giao (TT)"
        elif rep_type == "PARTIAL_RETURN" and rep_by_list:
            proc_status = "Giao 1 phần/ Đã hủy"
        elif d_status == "Giao 1 phần":
            proc_status = "Giao 1 phần"
        elif pending_req and not getattr(row, "is_synthetic", False):
            proc_status = "Chờ KT duyệt tách"
        elif rep_type == "MERGE" and rep_order:
            proc_status = "Đơn Gộp"
        elif rep_type == "SPLIT" and rep_order:
            proc_status = clean_raw_proc or "Đơn Tách"
        elif clean_raw_proc:
            proc_status = clean_raw_proc
        else:
            proc_status = "Đã duyệt đơn"

        prod_sku = (row.product_code or "").strip().upper()
        product = products_by_sku.get(prod_sku)
        raw_sync_src = (
            _field(row.raw_payload, ("Nguồn đồng bộ", "_sync_source"))
            or (
                row.processing_status.split(":", 1)[1].strip()
                if (row.processing_status or "").upper().startswith("NCC:")
                else ""
            )
        ).strip().upper()
        raw_supplier = (
            _field(row.raw_payload, ("Nhà cung cấp", "supplier", "supplierName", "NCC")) or ""
        ).strip()
        if raw_supplier.upper() in ("NAZZY", "DMS NAZZY", "DMS NAZZY (NPP MAI GOLD)"):
            raw_supplier = ""
        prod_supplier = (product.supplier or "").strip() if product else ""
        # Tránh gán nhầm mặc định "Vinamilk" cho đơn đến từ nguồn khác (VD: Nazzy - hàng KM / trưng bày)
        if raw_sync_src and raw_sync_src != "VINAMILK" and prod_supplier.lower() == "vinamilk":
            prod_supplier = ""
        supplier = raw_supplier or prod_supplier
        order_status_label = proc_status or "Chưa xử lý"
        customer_code = (
            row.customer_code
            or _field(row.raw_payload, ("customerCode", "shopCode", "Mã KH"))
            or ""
        ).strip().upper()
        store_name = customers_by_code.get(customer_code)
        if store_name is None and len(customer_code) >= 3:
            suffix_customers = customers_by_suffix.get(customer_code[-3:], [])
            if len(suffix_customers) == 1:
                store_name = suffix_customers[0]
        manager_assignment = customer_manager_by_code.get(customer_code)
        if manager_assignment is None and len(customer_code) >= 3:
            suffix_matches = customer_managers_by_suffix.get(customer_code[-3:], [])
            if len(suffix_matches) == 1:
                manager_assignment = suffix_matches[0]
        manager_code, manager_name = manager_assignment or (None, None)

        raw_staff_code = (
            _field(
                row.raw_payload,
                ("Mã NVBH", "staffCode", "salesStaffCode", "salemanCode", "salesmanCode", "salesRepCode", "employeeCode", "nvbhCode"),
            )
            or ""
        ).strip()
        raw_staff_name = (
            _field(
                row.raw_payload,
                ("Tên NVBH", "staffName", "salesStaffName", "salemanName", "salesmanName", "salesRepName", "employeeName", "nvbhName"),
            )
            or ""
        ).strip()
        matched_staff_emp: Employee | None = None
        if raw_staff_code:
            staff_key = raw_staff_code.upper()
            matched_staff_emp = (
                employees_by_staff_key.get(staff_key)
                or employees_by_staff_key.get(staff_key.lstrip("0"))
            )
        resolved_staff_code = raw_staff_code or (matched_staff_emp.vinamilk_code or matched_staff_emp.code if matched_staff_emp else "")
        resolved_staff_name = (
            matched_staff_emp.name.strip()
            if matched_staff_emp and (matched_staff_emp.name or "").strip()
            else raw_staff_name
        )

        assigned_employees = {
            **delivery_assignments.get((order_num.strip().upper(), None), {}),
            **delivery_assignments.get((order_num.strip().upper(), row.order_created_date), {}),
        }
        if not assigned_employees and rep_order:
            for old_part in [p.strip().upper() for p in rep_order.split(",") if p.strip()]:
                inherited = {
                    **delivery_assignments.get((old_part, None), {}),
                    **delivery_assignments.get((old_part, row.order_created_date), {}),
                }
                if inherited:
                    assigned_employees = inherited
                    break
        manual_code = str(row.raw_payload.get("Mã NVGH") or "").strip() if row.is_synthetic else ""
        manual_name = str(row.raw_payload.get("Tên NVGH") or "").strip() if row.is_synthetic else ""
        if manual_code and (replacement_type_for.get(order_num) not in ("SPLIT", "MERGE") or not assigned_employees):
            assigned_employees = {manual_code: manual_name}
        delivery_labels = [
            f"{code} - {name}" if name else code
            for code, name in sorted(assigned_employees.items())
        ]
        delivery_code, delivery_name = next(iter(assigned_employees.items())) if len(assigned_employees) == 1 else ("", "")

        row_actor = (getattr(row, "performed_by", None) or "").strip()
        if not row_actor and isinstance(row.raw_payload, dict):
            row_actor = (
                _field(row.raw_payload, ("performedBy", "Người thực hiện", "_performed_by")) or ""
            ).strip()
        resolved_distributor_code = _field(
            row.raw_payload,
            ("Mã NPP", "_distributor_code", "distributorCode", "distributor_code"),
        )
        resolved_distributor_code = (resolved_distributor_code or "").strip().upper()
        if not resolved_distributor_code and row_actor.upper() in distributors_by_code:
            resolved_distributor_code = row_actor.upper()
        if not resolved_distributor_code:
            source_for_distributor = _field(row.raw_payload, ("Nguồn đồng bộ", "_sync_source"))
            processing_source = (getattr(row, "processing_status", None) or "").strip()
            if not source_for_distributor and processing_source.upper().startswith("NCC:"):
                source_for_distributor = processing_source.split(":", 1)[1].strip()
            if not source_for_distributor:
                normalized_actor = unicodedata.normalize("NFKD", row_actor).encode("ascii", "ignore").decode("ascii").casefold()
                if normalized_actor in ("", "he thong") and not getattr(row, "is_synthetic", False):
                    source_for_distributor = "VINAMILK"
            normalized_source = (source_for_distributor or "").strip().upper()
            configured_distributors = supplier_distributor_codes.get(normalized_source, set())
            if len(configured_distributors) == 1:
                resolved_distributor_code = next(iter(configured_distributors))
            elif effective_dist_code and effective_dist_code in configured_distributors:
                resolved_distributor_code = effective_dist_code
            elif effective_dist_code and is_default_legacy_dist and normalized_source in ("", "VINAMILK"):
                resolved_distributor_code = effective_dist_code
        distributor = distributors_by_code.get(resolved_distributor_code)
        distributor_name = distributor.name if distributor else ""
        distributor_label = distributor_name or resolved_distributor_code
        if pending_req and pending_req.requested_by:
            performed_by = f"{pending_req.requested_by} (Chờ KT)"
        else:
            performed_by = replacement_actor_for.get(order_num) or row_actor or "Hệ thống"
        sync_source = (
            (getattr(row, "sync_source", None) or "").strip()
            or _field(row.raw_payload, ("Nguồn đồng bộ", "_sync_source"))
        )
        if not sync_source:
            processing_source = (getattr(row, "processing_status", None) or "").strip()
            if processing_source.upper().startswith("NCC:"):
                sync_source = processing_source.split(":", 1)[1].strip()
            elif (order_num or "").upper().startswith("BU-"):
                sync_source = "RETURN_COMPENSATION"
            elif (order_num or "").upper().startswith("TC-"):
                sync_source = "Tự tạo"
            elif getattr(row, "is_synthetic", False):
                sync_source = "Tách/Gộp"
            else:
                sync_source = "VINAMILK"

        clean_comp_customer_code: str | None = None
        clean_comp_customer_name: str | None = None
        if sync_source.upper() == "RETURN_COMPENSATION":
            emp_code_in_payload = _field(row.raw_payload, ("Mã NVGH",))
            if emp_code_in_payload:
                clean_comp_customer_code = emp_code_in_payload.strip().upper()
            emp_name_in_payload = _field(row.raw_payload, ("Tên NVGH",))
            if emp_name_in_payload:
                clean_comp_customer_name = emp_name_in_payload.strip()

        resolved_created_date = (
            _field(row.raw_payload, ("createdAt", "createDate", "createdDate", "orderCreatedAt", "orderDate", "Ngày tạo", "Ngày", "Ngày đơn hàng"))
            or (row.order_created_date.strftime("%d/%m/%Y") if row.order_created_date else None)
        )
        resolved_delivery_date = (
            _field(row.raw_payload, ("deliveryDate", "deliveryAt", "deliveryConfirmedAt", "deliveryConfirmTime", "b2bDeliveryDate", "Ngày giao", "Ngày giao hàng"))
            or (row.delivery_date.strftime("%d/%m/%Y") if row.delivery_date else resolved_created_date)
        )

        raw_prod_name = (
            _field(row.raw_payload, ("Tên sản phẩm", "Sản phẩm", "productName", "itemName", "product"))
            or (row.product_name or "")
        ).strip()
        is_placeholder_prod_name = (
            not raw_prod_name
            or (prod_sku and raw_prod_name.upper() == f"SẢN PHẨM {prod_sku}")
            or (prod_sku and raw_prod_name.upper() == prod_sku)
        )
        catalog_prod_name = (
            (product.name or "").strip()
            if product and (product.name or "").strip()
            else dist_product_name_by_code.get(prod_sku, "")
        )
        resolved_prod_name = catalog_prod_name if (is_placeholder_prod_name and catalog_prod_name) else raw_prod_name

        base = {
            **row.raw_payload,
            **(
                {
                    "Mã KH": clean_comp_customer_code,
                    "Mã Khách hàng": clean_comp_customer_code,
                    "customerCode": clean_comp_customer_code,
                }
                if clean_comp_customer_code
                else {}
            ),
            **(
                {
                    "Tên KH": clean_comp_customer_name,
                    "Tên Khách hàng": clean_comp_customer_name,
                    "customerName": clean_comp_customer_name,
                }
                if clean_comp_customer_name
                else {}
            ),
            **(
                {
                    "Tên sản phẩm": resolved_prod_name,
                    "Sản phẩm": resolved_prod_name,
                    "productName": resolved_prod_name,
                }
                if resolved_prod_name and is_placeholder_prod_name
                else {}
            ),
            "NPP": distributor_label or "Chưa xác định",
            **({"Ngày tạo": resolved_created_date} if resolved_created_date and not _field(row.raw_payload, ("Ngày tạo", "createdAt", "createDate", "createdDate", "orderCreatedAt", "orderDate", "Ngày")) else {}),
            **({"Ngày giao": resolved_delivery_date} if resolved_delivery_date and not _field(row.raw_payload, ("Ngày giao", "deliveryDate", "deliveryAt", "deliveryConfirmedAt", "deliveryConfirmTime", "b2bDeliveryDate")) else {}),
            **({"Nguồn đồng bộ": sync_source} if sync_source else {}),
            "Nhà cung cấp": supplier,
            "supplier": supplier,
            "_supplier": supplier,
            "_boxes_per_carton": product.boxes_per_carton if product and product.boxes_per_carton and product.boxes_per_carton > 0 else None,
            "Tình trạng xử lý đơn hàng": order_status_label,
            "Trạng thái xử lý": order_status_label,
            "Cửa Hàng": store_name or "",
            "NVGH": ", ".join(delivery_labels),
            "Mã NVGH": delivery_code,
            "Tên NVGH": delivery_name,
            "Tình trạng xuất kho": d_status or "Chưa yêu cầu",
            "_delivery_status": d_status or "Chưa yêu cầu",
            "Mã NVQL": manager_code,
            "Tên NVQL": manager_name,
            "_manager_code": manager_code,
            "_manager_name": manager_name,
            "Mã NVBH": resolved_staff_code or None,
            "Tên NVBH": resolved_staff_name or None,
            "_staff_code": resolved_staff_code or None,
            "_staff_name": resolved_staff_name or None,
            "Người thực hiện": performed_by,
            "_performed_by": performed_by,
            "_local_id": row.id,
            "_snapshot_order_number": row.order_number,
            "_distributor_code": resolved_distributor_code or None,
            "_distributor_name": distributor_name or None,
            "_order_created_date": row.order_created_date.isoformat() if row.order_created_date else None,
            "_synced_at": _iso_utc(row.synced_at),
            "_allocation_id": None,
            "_warehouse_updated": row.warehouse_updated,
            "_processing_status": proc_status,
            "_is_synthetic": bool(getattr(row, "is_synthetic", False)),
            "_replacement_type": replacement_type_for.get(order_num) or ("PENDING_SPLIT" if pending_req else None),
            "_replaced_order_number": rep_order,
            "_replaced_by_order_numbers": rep_by_list,
            "_replacement_display": replacement_display,
            "Ghi chú": order_note,
            "_order_note": order_note,
            "_pending_split_request_id": pending_req.id if pending_req else None,
        }
        if source == "sync":
            output_rows.append(base)
            continue
        allocations = allocations_by_snapshot.get(row.id, [])
        if not allocations:
            output_rows.append({**base, "_allocation_status": "UNALLOCATED", "_company_code": None, "_company_name": None, "_allocated_quantity": None, "_distributor_sku": None, "_uploaded_at": None, "_uploaded_by": None, "_note": None})
            continue
        for allocation in allocations:
            output_rows.append({
                **base,
                "_allocation_id": allocation.id,
                "_allocation_status": allocation.status,
                "_allocation_method": allocation.allocation_method,
                "_company_code": allocation.company_code,
                "_company_name": allocation.company_name,
                "_distributor_sku": allocation.distributor_sku,
                "_allocated_quantity": allocation.allocated_quantity,
                "_uploaded_at": _iso_utc(allocation.uploaded_at),
                "_uploaded_by": allocation.uploaded_by,
                "_note": allocation.note,
            })
    if effective_dist_code:
        output_rows = [
            row for row in output_rows
            if (row.get("_distributor_code") or "").strip().upper() == effective_dist_code
        ]
        snapshot_total = len(output_rows)

    return {
        "rows": output_rows,
        "total": snapshot_total,
        "snapshot_total": snapshot_total,
        "snapshot_count": len(output_rows) if effective_dist_code else raw_snapshot_count,
        "raw_snapshot_total": raw_snapshot_total,
        "raw_snapshot_count": raw_snapshot_count,
        "row_count": len(output_rows),
        "skip": skip,
        "limit": limit,
        "source": source,
        "last_synced_at": _iso_utc(last_synced_at),
    }


@router.get("/vinamilk-orders/grouped")
def list_grouped_vinamilk_orders(
    from_date: date,
    to_date: date,
    order_search: str = "",
    customer: str = "",
    staff: str = "",
    product: str = "",
    supplier: str = "",
    processing_status: str = "",
    delivery_status: str = "",
    distributor_code: str | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=2000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if to_date < from_date:
        raise HTTPException(status_code=422, detail="Ngày kết thúc phải lớn hơn hoặc bằng ngày bắt đầu.")

    groups: dict[str, list[dict[str, Any]]] = {}
    offset = 0
    last_synced_at = None
    while True:
        page = list_local_vinamilk_orders(
            from_date=from_date, to_date=to_date, source="sync", search=None,
            status=None, skip=offset, limit=10_000, db=db, current_user=current_user,
            distributor_code=distributor_code,
            include_product_lookup=True,
        )
        last_synced_at = page["last_synced_at"]
        for row in page["rows"]:
            number = row.get("_snapshot_order_number") or _field(row, ("orderNumber", "saleOrderNumber", "saleOrderCode", "orderCode", "Số đơn hàng"))
            row_distributor_code = row.get("_distributor_code") or ""
            key = f"{row_distributor_code}|{number}" if number else f"{row_distributor_code}|__snapshot_{row['_local_id']}"
            groups.setdefault(key, []).append(row)
        raw_count = page.get("raw_snapshot_count", page["snapshot_count"])
        raw_total = page.get("raw_snapshot_total", page["snapshot_total"])
        offset += raw_count
        if not raw_count or offset >= raw_total:
            break

    def field(row: dict[str, Any], keys: tuple[str, ...]) -> str:
        return (_field(row, keys) or "").strip()

    def status_for(row: dict[str, Any]) -> str:
        raw_status = field(row, ("_processing_status",))
        if raw_status.upper().startswith("NCC:") or raw_status == "Đã cập nhật kho":
            raw_status = ""
        status = raw_status or "Đã duyệt đơn"
        if status in (
            "Đã duyệt đơn",
            "Đơn Tách",
            "Đơn Tách (Nợ NVBH)",
            "Đơn Tách (Nợ NVGH)",
            "Đơn Gộp",
            "Đã Hủy",
            "Chờ KT duyệt tách",
        ):
            return status
        kind = field(row, ("_order_type", "Trạng thái tạo đơn", "orderType"))
        if not kind:
            return status
        return " · ".join(part for part in (kind, "" if status == "Đơn Tự Tạo" else status) if part)

    def includes(value: str, query_cf: str) -> bool:
        return not query_cf or query_cf in value.casefold()

    def _supplier_canon_key(value: str) -> str:
        nfkd = unicodedata.normalize("NFKD", value.strip())
        ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
        ascii_only = ascii_only.replace("đ", "d").replace("Đ", "D")
        return re.sub(r"[^a-z0-9]", "", ascii_only.casefold())

    order_search_cf, customer_cf, staff_cf, product_cf = (
        value.strip().casefold() for value in (order_search, customer, staff, product)
    )
    supplier_canon = _supplier_canon_key(supplier) if supplier.strip() else ""
    summaries = []
    statuses = set()
    delivery_statuses = set()
    all_suppliers_by_key: dict[str, str] = {}
    total_value = total_discount = confirmed = 0
    for key, lines in groups.items():
        row = lines[0]
        status = status_for(row)
        delivery = field(row, ("Tình trạng xuất kho", "_delivery_status")) or "Chưa yêu cầu"
        line_suppliers = sorted({
            field(line, ("Nhà cung cấp", "supplier", "_supplier"))
            for line in lines
            if field(line, ("Nhà cung cấp", "supplier", "_supplier"))
        })
        line_sync_sources = sorted({
            (
                field(line, ("Nguồn đồng bộ", "_sync_source"))
                or (
                    field(line, ("_processing_status",)).split(":", 1)[1].strip()
                    if field(line, ("_processing_status",)).upper().startswith("NCC:")
                    else ""
                )
            )
            for line in lines
            if (
                field(line, ("Nguồn đồng bộ", "_sync_source"))
                or field(line, ("_processing_status",)).upper().startswith("NCC:")
            )
        })
        order_supplier_candidates: set[str] = set()
        for candidate in (*line_suppliers, *line_sync_sources):
            c_clean = candidate.strip()
            if not c_clean:
                continue
            c_key = _supplier_canon_key(c_clean)
            if not c_key:
                continue
            if c_key not in all_suppliers_by_key:
                all_suppliers_by_key[c_key] = c_clean
            elif all_suppliers_by_key[c_key].isupper() and not c_clean.isupper():
                # Ưu tiên dạng chữ tiếng Việt đẹp như "Gấu Đỏ", "Vinamilk" thay vì "GAUDO", "VINAMILK"
                all_suppliers_by_key[c_key] = c_clean
            order_supplier_candidates.add(c_key)

        statuses.add(status)
        delivery_statuses.add(delivery)
        if order_search_cf:
            related = " ".join(str(item or "") for item in (
                key, row.get("_replacement_display"), row.get("_replaced_order_number"),
                *(row.get("_replaced_by_order_numbers") or []),
            ))
            if not includes(related, order_search_cf):
                continue
        if customer_cf and not any(
            includes(field(line, ("customerCode", "shopCode", "Mã KH")), customer_cf)
            or includes(field(line, ("customerName", "shopName", "Tên KH")), customer_cf)
            for line in lines
        ):
            continue
        if staff_cf and not any(
            includes(field(line, ("staffCode", "salesStaffCode", "Mã NVBH")), staff_cf)
            or includes(field(line, ("staffName", "salesStaffName", "Tên NVBH")), staff_cf)
            for line in lines
        ):
            continue
        if product_cf and not any(
            includes(field(line, ("productCode", "itemCode", "sku", "Mã sản phẩm")), product_cf)
            or includes(field(line, ("productName", "itemName", "product", "Sản phẩm")), product_cf)
            or includes(field(line, ("Nhà cung cấp",)), product_cf)
            for line in lines
        ):
            continue
        if supplier_canon and supplier_canon not in order_supplier_candidates:
            continue
        if processing_status and status != processing_status:
            continue
        if delivery_status and delivery != delivery_status:
            continue
        value = sum(_float_from_payload(line, ("totalValue", "total", "amount", "Giá trị")) for line in lines)
        discount = sum(_float_from_payload(line, ("totalDiscount", "discountAmount", "Số tiền CK")) for line in lines)
        order_discount = _float_from_payload(row, ("orderDiscount", "Chiết khấu đơn hàng"))
        summary_fields = {
            "orderNumber", "saleOrderNumber", "saleOrderCode", "orderCode", "Số đơn hàng",
            "createdAt", "createDate", "createdDate", "orderCreatedAt", "orderDate", "Ngày tạo", "Ngày", "Ngày đơn hàng",
            "deliveryDate", "deliveryAt", "deliveryConfirmedAt", "deliveryConfirmTime", "b2bDeliveryDate", "Ngày giao", "Ngày giao hàng",
            "staffCode", "salesStaffCode", "Mã NVBH", "staffName", "salesStaffName", "Tên NVBH",
            "customerCode", "shopCode", "Mã KH", "customerName", "shopName", "Tên KH",
            "NPP", "_distributor_code", "_distributor_name",
            "Nguồn đồng bộ",
            "Cửa Hàng", "store_name", "storeName", "NVGH", "Mã NVGH", "Tên NVGH",
            "Mã NVQL", "Tên NVQL", "_manager_code", "_manager_name",
            "address", "customerAddress", "shipTo", "Địa chỉ", "orderStatus", "status",
            "_order_type", "Trạng thái tạo đơn", "orderType", "_order_created_date",
            "_processing_status", "_warehouse_updated", "_is_synthetic", "_local_id",
            "_delivery_status", "Tình trạng xuất kho", "_replacement_type", "_replacement_display",
            "_replaced_order_number", "_replaced_by_order_numbers", "_pending_split_request_id",
            "Ghi chú", "_order_note",
            "_performed_by", "performedBy", "Người thực hiện",
        }
        summary = {k: v for k, v in row.items() if k in summary_fields}
        if row.get("_snapshot_order_number"):
            summary["orderNumber"] = row["_snapshot_order_number"]
        summary.update({
            "totalValue": value,
            "totalDiscount": max(discount, order_discount),
            "_product_count": len(lines),
            "_summary_key": key,
        })
        suppliers = sorted({
            field(line, ("Nhà cung cấp", "supplier", "_supplier"))
            for line in lines
            if field(line, ("Nhà cung cấp", "supplier", "_supplier"))
        })
        if suppliers:
            summary["Nhà cung cấp"] = " / ".join(suppliers)
        sync_sources = set()
        for line in lines:
            source = field(line, ("Nguồn đồng bộ", "_sync_source"))
            if not source:
                processing_source = field(line, ("_processing_status",))
                if processing_source.upper().startswith("NCC:"):
                    source = processing_source.split(":", 1)[1].strip()
            if source:
                sync_sources.add(source)
        if sync_sources:
            summary["Nguồn đồng bộ"] = " / ".join(sorted(sync_sources))
        summaries.append(summary)
        replaced = row.get("_replacement_type") in ("SPLIT", "MERGE") and bool(row.get("_replaced_by_order_numbers"))
        if not replaced:
            total_value += value
            total_discount += max(discount, order_discount)
            confirmed += bool(field(row, ("deliveryConfirmedAt", "deliveryConfirmTime", "b2bDeliveryDate")))
    return {
        "rows": summaries[skip:skip + limit], "total": len(summaries), "all_total": len(groups),
        "total_value": total_value, "total_discount": total_discount, "confirmed": confirmed,
        "statuses": sorted(statuses), "delivery_statuses": sorted(delivery_statuses),
        "suppliers": sorted(all_suppliers_by_key.values(), key=str.casefold),
        "last_synced_at": last_synced_at,
    }


@router.get("/vinamilk-orders/summary")
def summarize_vinamilk_sales(
    from_date: date,
    to_date: date,
    group_by: str = Query(default="product", pattern="^(product|customer|staff|day|promotion)$"),
    customer: str | None = Query(default=None, max_length=120),
    staff: str | None = Query(default=None, max_length=120),
    product: str | None = Query(default=None, max_length=120),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if to_date < from_date:
        raise HTTPException(status_code=422, detail="Ngày kết thúc phải lớn hơn hoặc bằng ngày bắt đầu.")
    user_dist_code = _resolve_user_distributor_code(db, current_user)
    return build_sales_summary(
        db, from_date, to_date, group_by, customer, staff, product, distributor_code=user_dist_code
    )


@router.get("/vinamilk-orders/order-options")
def list_vinamilk_order_options(
    search: str = Query(default="", max_length=120),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = select(VinamilkOrderSnapshot.order_number).where(VinamilkOrderSnapshot.order_number.is_not(None))
    user_dist_code = _resolve_user_distributor_code(db, current_user)
    if user_dist_code:
        query = query.where(func.upper(VinamilkOrderSnapshot.distributor_code) == user_dist_code)
    if search.strip():
        query = query.where(VinamilkOrderSnapshot.order_number.ilike(f"%{search.strip()}%"))
    # Lấy dư ứng viên để sau khi lọc bỏ đơn đã giao thành công / đơn hủy vẫn đủ limit
    raw_candidates = db.scalars(
        query.distinct().order_by(VinamilkOrderSnapshot.order_number.desc()).limit(min(limit * 4, 400))
    ).all()
    blocked_upper = _get_non_replaceable_order_numbers(db, [c for c in raw_candidates if c])
    order_numbers = [
        num for num in raw_candidates if num and num.strip().upper() not in blocked_upper
    ][:limit]
    return {"order_numbers": order_numbers}


@router.post("/vinamilk-orders/delivery-request-form")
def download_vinamilk_delivery_request_form(
    payload: DeliveryRequestFormRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not _is_admin_user(current_user):
        raise HTTPException(status_code=403, detail="Chỉ Admin mới được tạo phiếu yêu cầu xuất hàng.")

    orders_by_number: dict[str, DeliveryRequestFormOrder] = {}
    for order in payload.orders:
        order_number = order.order_number.strip()
        if not order_number:
            raise HTTPException(status_code=422, detail="Số đơn hàng không được để trống.")
        normalized_number = order_number.upper()
        if normalized_number in orders_by_number:
            raise HTTPException(status_code=422, detail=f"Đơn hàng {order_number} bị chọn nhiều lần.")
        orders_by_number[normalized_number] = order.model_copy(update={"order_number": order_number})

    employee_codes = {
        order.delivery_employee_code.strip().upper()
        for order in orders_by_number.values()
    }
    employees = db.scalars(
        select(Employee).where(
            Employee.status == "active",
            func.upper(Employee.code).in_(employee_codes),
        )
    ).all()
    employees_by_code = {
        employee.code.strip().upper(): employee
        for employee in employees
        if employee.code.strip().upper().startswith("NV")
    }
    missing_employees = sorted(employee_codes - employees_by_code.keys())
    if missing_employees:
        raise HTTPException(
            status_code=422,
            detail="NVGH không hợp lệ hoặc không còn hoạt động: " + ", ".join(missing_employees),
        )

    snapshots = db.scalars(
        select(VinamilkOrderSnapshot)
        .where(func.upper(VinamilkOrderSnapshot.order_number).in_(orders_by_number))
        .order_by(VinamilkOrderSnapshot.id.desc())
    ).all()
    latest_snapshot_by_number: dict[str, VinamilkOrderSnapshot] = {}
    for snapshot in snapshots:
        if snapshot.order_number:
            latest_snapshot_by_number.setdefault(snapshot.order_number.strip().upper(), snapshot)

    missing_orders = sorted(set(orders_by_number) - latest_snapshot_by_number.keys())
    if missing_orders:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy các đơn hàng đã chọn trong dữ liệu đồng bộ: " + ", ".join(missing_orders),
        )

    form_orders = []
    for normalized_number, request_order in orders_by_number.items():
        snapshot = latest_snapshot_by_number[normalized_number]
        employee = employees_by_code[request_order.delivery_employee_code.strip().upper()]
        customer_code = (snapshot.customer_code or "").strip()
        if not customer_code.upper().startswith(("NVBH-", "NVGH-")) and customer_code.upper() != "NVBH":
            customer_code = customer_code[-3:]
        form_orders.append({
            "order_date": snapshot.order_created_date.strftime("%d/%m/%Y") if snapshot.order_created_date else "",
            "order_number": snapshot.order_number or request_order.order_number,
            "employee_code": employee.code,
            "employee_name": employee.name,
            "customer_code": customer_code,
            "customer_name": snapshot.customer_name or "",
            "status": request_order.status,
        })

    workbook_bytes = _build_delivery_request_form(form_orders)
    filename = f"Form_Yeu_Cau_Xuat_Kho_{date.today():%Y%m%d}.xlsx"
    return Response(
        content=workbook_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/vinamilk-orders/customer-options")
def list_vinamilk_customer_options(
    search: str = Query(default="", max_length=120),
    limit: int = Query(default=500, ge=1, le=2000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Trả về danh sách khách hàng từ bảng customers (kèm cửa hàng/công ty) và từ các đơn DMS đã đồng bộ."""
    from app.core.auth import resolve_distributor_scope

    term = search.strip()
    options_by_code: dict[str, dict[str, Any]] = {}
    user_dist_id = resolve_distributor_scope(current_user, None) if current_user else None

    cust_stmt = select(Customer).options(
        joinedload(Customer.store),
        joinedload(Customer.company),
        joinedload(Customer.addresses),
    )
    if user_dist_id is not None:
        cust_stmt = cust_stmt.where(Customer.distributor_id == user_dist_id)
    if term:
        like_term = f"%{term}%"
        cust_stmt = cust_stmt.where(or_(Customer.code.ilike(like_term), Customer.name.ilike(like_term)))
    cust_rows = db.scalars(cust_stmt.order_by(Customer.code).limit(limit)).unique().all()
    for c in cust_rows:
        code = (c.code or "").strip()
        if not code:
            continue
        default_addr = next((a.address for a in (c.addresses or []) if a.is_default), None)
        if not default_addr and c.addresses:
            default_addr = c.addresses[0].address
        if not default_addr and c.store:
            default_addr = c.store.address
        options_by_code[code.upper()] = {
            "customer_code": code,
            "customer_name": c.name or "",
            "customer_address": default_addr or "",
            "store_code": c.store.code if c.store else None,
            "store_name": c.store.name if c.store else None,
            "company_code": c.company.code if c.company else None,
            "company_name": c.company.name if c.company else None,
        }

    snap_stmt = (
        select(
            VinamilkOrderSnapshot.customer_code,
            VinamilkOrderSnapshot.customer_name,
        )
        .where(VinamilkOrderSnapshot.customer_code.is_not(None))
        .distinct()
    )
    if term:
        like_term = f"%{term}%"
        snap_stmt = snap_stmt.where(
            or_(
                VinamilkOrderSnapshot.customer_code.ilike(like_term),
                VinamilkOrderSnapshot.customer_name.ilike(like_term),
            )
        )
    for s_code, s_name in db.execute(snap_stmt.limit(limit)).all():
        clean_code = (s_code or "").strip()
        if not clean_code:
            continue
        key = clean_code.upper()
        if key not in options_by_code:
            options_by_code[key] = {
                "customer_code": clean_code,
                "customer_name": (s_name or "").strip(),
                "customer_address": "",
                "store_code": None,
                "store_name": None,
                "company_code": None,
                "company_name": None,
            }

    return {"customers": list(options_by_code.values())[:limit]}


@router.get("/vinamilk-orders/staff-options")
def list_vinamilk_staff_options(
    search: str = Query(default="", max_length=120),
    limit: int = Query(default=500, ge=1, le=2000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Trả về danh sách NVBH từ bảng employees và từ các đơn DMS đã đồng bộ."""
    from app.core.auth import resolve_distributor_scope

    term = search.strip()
    options_by_code: dict[str, dict[str, Any]] = {}
    user_dist_id = resolve_distributor_scope(current_user, None) if current_user else None

    emp_stmt = select(Employee)
    if user_dist_id is not None:
        emp_stmt = emp_stmt.where(Employee.distributor_id == user_dist_id)
    if term:
        like_term = f"%{term}%"
        emp_stmt = emp_stmt.where(
            or_(
                Employee.code.ilike(like_term),
                Employee.name.ilike(like_term),
                Employee.vinamilk_code.ilike(like_term),
            )
        )
    emp_rows = db.scalars(emp_stmt.order_by(Employee.code).limit(limit)).all()
    for emp in emp_rows:
        code = ((emp.vinamilk_code or emp.code) or "").strip()
        if not code:
            continue
        options_by_code[code.upper()] = {
            "staff_code": code,
            "staff_name": (emp.name or "").strip(),
            "employee_code": emp.code,
        }

    return {"staffs": list(options_by_code.values())[:limit]}


class OrderCustomerUpdateRequest(BaseModel):
    customer_code: str = Field(min_length=1, max_length=120)
    customer_name: str | None = Field(default=None, max_length=255)
    customer_address: str | None = Field(default=None, max_length=500)


@router.patch("/vinamilk-orders/{order_number}/customer")
def update_vinamilk_order_customer(
    order_number: str,
    payload: OrderCustomerUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Cho phép thay đổi mã khách hàng đặt đơn hàng DMS (cập nhật tất cả dòng snapshot + đồng bộ đơn giao hàng chưa chốt)."""
    from app.models.customer import Customer
    from app.models.inventory import DeliveryRequestOrder
    from app.models.sales import SalesOrder

    clean_order_num = (order_number or "").strip()
    if not clean_order_num:
        raise HTTPException(status_code=400, detail="Số đơn hàng không hợp lệ.")
    _ensure_snapshot_order_in_scope(db, clean_order_num, current_user)

    rows = db.scalars(
        select(VinamilkOrderSnapshot).where(
            func.upper(VinamilkOrderSnapshot.order_number) == clean_order_num.upper()
        )
    ).all()
    if not rows:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy đơn hàng {clean_order_num}.")

    raw_code = payload.customer_code.strip()
    if not raw_code:
        raise HTTPException(status_code=400, detail="Mã khách hàng mới không được để trống.")

    # Tra cứu trong danh mục Khách hàng để tự động lấy tên & địa chỉ chuẩn nếu có
    matched_customer = db.scalar(
        select(Customer).where(func.upper(Customer.code) == raw_code.upper())
    )
    resolved_code = matched_customer.code if matched_customer else raw_code
    resolved_name = (
        (payload.customer_name or "").strip()
        or (matched_customer.name if matched_customer else "")
        or resolved_code
    )
    resolved_address = (
        (payload.customer_address or "").strip()
        or (matched_customer.address if matched_customer else None)
    )

    actor = getattr(current_user, "username", None)
    now_iso = datetime.utcnow().isoformat()
    old_customer_code = rows[0].customer_code

    for row in rows:
        row.customer_code = resolved_code
        row.customer_name = resolved_name
        if actor:
            row.performed_by = actor

        new_payload = dict(row.raw_payload or {})
        if not new_payload.get("originalCustomerCode") and old_customer_code:
            new_payload["originalCustomerCode"] = old_customer_code
        new_payload["customerChangedBy"] = actor
        new_payload["customerChangedAt"] = now_iso

        for key in ("customerCode", "shopCode", "Mã KH", "Mã khách hàng"):
            if key in new_payload or key in ("customerCode", "Mã KH"):
                new_payload[key] = resolved_code
        for key in ("customerName", "shopName", "Tên KH", "Tên khách hàng"):
            if key in new_payload or key in ("customerName", "Tên KH"):
                new_payload[key] = resolved_name
        if resolved_address:
            for key in ("address", "customerAddress", "Địa chỉ"):
                if key in new_payload or key in ("customerAddress", "Địa chỉ"):
                    new_payload[key] = resolved_address
        row.raw_payload = new_payload

    # Đồng bộ sang DeliveryRequestOrder chưa chốt thanh toán
    dro_rows = db.scalars(
        select(DeliveryRequestOrder).where(
            func.upper(DeliveryRequestOrder.order_number) == clean_order_num.upper(),
            DeliveryRequestOrder.payment_status == "UNPAID",
        )
    ).all()
    for dro in dro_rows:
        dro.customer_code = resolved_code
        dro.customer_name = resolved_name
        if matched_customer:
            dro.store_id = matched_customer.store_id

    # Đồng bộ sang SalesOrder nếu có đơn nội bộ trùng mã và tìm thấy khách hàng
    if matched_customer:
        so = db.scalar(
            select(SalesOrder).where(
                func.upper(SalesOrder.code) == clean_order_num.upper(),
                SalesOrder.status.notin_(["COMPLETED", "CANCELLED"]),
            )
        )
        if so:
            so.customer_id = matched_customer.id

    db.commit()
    return {
        "order_number": clean_order_num,
        "old_customer_code": old_customer_code,
        "customer_code": resolved_code,
        "customer_name": resolved_name,
        "customer_address": resolved_address,
        "updated_lines": len(rows),
        "performed_by": actor,
    }


def _require_admin_for_line_edit(current_user: User | None) -> None:
    if not _is_admin_user(current_user):
        raise HTTPException(status_code=403, detail="Chỉ Admin mới được thay thế/xóa sản phẩm trong đơn hàng.")


def _load_editable_order_line(
    db: Session, order_number: str, line_id: int, current_user: User | None
) -> tuple[str, VinamilkOrderSnapshot, list[VinamilkOrderSnapshot]]:
    _require_admin_for_line_edit(current_user)
    clean_order_num = (order_number or "").strip()
    if not clean_order_num:
        raise HTTPException(status_code=400, detail="Số đơn hàng không hợp lệ.")
    _ensure_snapshot_order_in_scope(db, clean_order_num, current_user)
    rows = db.scalars(
        select(VinamilkOrderSnapshot).where(
            func.upper(VinamilkOrderSnapshot.order_number) == clean_order_num.upper()
        )
    ).all()
    line = next((r for r in rows if r.id == line_id), None)
    if line is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy dòng sản phẩm #{line_id} trong đơn {clean_order_num}.")
    try:
        from app.services.delivery_order_service import ensure_orders_not_dispatched_in_do
        ensure_orders_not_dispatched_in_do(db, [clean_order_num], action_label="sửa sản phẩm đơn hàng")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _ensure_snapshot_orders_period_open(db, [clean_order_num], action_label="sửa sản phẩm đơn hàng")
    return clean_order_num, line, list(rows)


def _snapshot_line_distributor_id(
    db: Session,
    line: VinamilkOrderSnapshot,
) -> int | None:
    distributor_code = (line.distributor_code or "").strip()
    if distributor_code:
        distributor_id = _resolve_distributor_id_by_code(db, distributor_code)
        if distributor_id is not None:
            return distributor_id
    customers = db.scalars(
        select(Customer).where(func.upper(Customer.code) == (line.customer_code or "").strip().upper())
    ).all()
    if len(customers) == 1 and customers[0].distributor_id is not None:
        return customers[0].distributor_id
    old_sku = (line.product_code or "").strip().upper()
    matches = db.scalars(
        select(DistributorProduct).where(func.upper(DistributorProduct.distributor_sku) == old_sku)
    ).all()
    if len(matches) == 1:
        return matches[0].distributor_id
    return None


def _replacement_price_details(
    db: Session,
    product: DistributorProduct,
    distributor_code: str | None,
    customer_code: str | None,
    distributor_id_override: int | None = None,
) -> dict[str, Any] | None:
    distributor_id = distributor_id_override or _resolve_distributor_id_by_code(db, distributor_code)
    customer_stmt = select(Customer).where(func.upper(Customer.code) == (customer_code or "").strip().upper())
    if distributor_id is not None:
        customer_stmt = customer_stmt.where(Customer.distributor_id == distributor_id)
    customers = db.scalars(customer_stmt).all()
    if distributor_id is None and len(customers) > 1:
        return None
    customer = customers[0] if customers else None
    if distributor_id is None and customer is not None:
        distributor_id = customer.distributor_id

    customer_types: list[str] = []
    if customer is not None:
        if customer.tier:
            customer_types.append(f"TIER_{customer.tier.strip().upper()}")
        if customer.type:
            customer_types.append(customer.type.strip().upper())
    customer_types.append("ALL")
    customer_types = list(dict.fromkeys(customer_types))

    for customer_type in customer_types:
        stmt = (
            select(PriceList, PriceListItem.price)
            .join(PriceListItem, PriceListItem.price_list_id == PriceList.id)
            .where(
                PriceListItem.product_id == product.id,
                func.upper(PriceList.customer_type) == customer_type,
                PriceList.effective_date <= datetime.utcnow(),
            )
        )
        stmt = (
            stmt.where(PriceList.distributor_id == distributor_id)
            if distributor_id is not None
            else stmt.where(PriceList.distributor_id.is_(None))
        )
        row = db.execute(stmt.order_by(PriceList.effective_date.desc(), PriceList.id.desc()).limit(1)).first()
        if row is not None:
            price_list, price = row
            return {
                "unit_price": float(price),
                "price_list_name": price_list.name,
                "customer_type": customer_type,
            }
    return None


def _ensure_snapshot_order_not_invoiced(db: Session, order_number: str) -> None:
    issued = db.scalar(
        select(DeliveryRequestOrder.id)
        .where(
            func.upper(DeliveryRequestOrder.order_number) == order_number.upper(),
            or_(
                DeliveryRequestOrder.issued_invoice_id.is_not(None),
                func.upper(DeliveryRequestOrder.einvoice_status).in_(
                    ("ISSUED", "ADJUSTMENT_REQUIRED", "ADJUSTED")
                ),
            ),
        )
        .limit(1)
    )
    if issued is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Đơn {order_number} đã xuất hóa đơn; không thể thay đổi dòng hàng.",
        )


def _active_do_items_for_snapshot_line(
    db: Session, order_number: str, snapshot_line_id: int
) -> list[DeliveryOrderItem]:
    return db.scalars(
        select(DeliveryOrderItem)
        .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderItem.delivery_order_id)
        .where(
            DeliveryOrderItem.source_order_line_id == snapshot_line_id,
            func.upper(DeliveryOrderItem.source_order_number) == order_number.upper(),
            DeliveryOrder.status == "DRAFT",
            DeliveryOrder.delivery_request_id.is_(None),
        )
        .with_for_update()
    ).all()


def _refresh_draft_do_totals(
    db: Session,
    order_number: str,
    delivery_order_ids: set[int],
) -> list[dict[str, Any]]:
    if not delivery_order_ids:
        return []
    dos = db.scalars(
        select(DeliveryOrder)
        .where(DeliveryOrder.id.in_(delivery_order_ids))
        .with_for_update()
    ).all()
    all_items = db.scalars(
        select(DeliveryOrderItem).where(
            DeliveryOrderItem.delivery_order_id.in_(delivery_order_ids)
        )
    ).all()
    items_by_do: dict[int, list[DeliveryOrderItem]] = defaultdict(list)
    for item in all_items:
        items_by_do[item.delivery_order_id].append(item)

    source_rows = db.scalars(
        select(DeliveryOrderSource).where(
            DeliveryOrderSource.delivery_order_id.in_(delivery_order_ids),
            func.upper(DeliveryOrderSource.order_number) == order_number.upper(),
        )
    ).all()
    sources_by_do = {source.delivery_order_id: source for source in source_rows}
    updated = []
    for do in dos:
        do_items = items_by_do.get(do.id, [])
        do.total_qty = sum(int(item.quantity or 0) for item in do_items)
        do.total_amount = round(sum(float(item.amount or 0) for item in do_items), 2)
        do.updated_at = datetime.utcnow()
        source = sources_by_do.get(do.id)
        if source is not None:
            source_items = [
                item for item in do_items
                if (item.source_order_number or "").strip().upper() == order_number.upper()
            ]
            if not source_items:
                db.delete(source)
            else:
                source.total_qty = sum(int(item.quantity or 0) for item in source_items)
                source.amount = round(sum(float(item.amount or 0) for item in source_items), 2)
        if do.sources:
            remaining_sources = db.scalars(
                select(DeliveryOrderSource).where(DeliveryOrderSource.delivery_order_id == do.id)
            ).all()
            do.order_count = len(remaining_sources)
            do.is_master = len(remaining_sources) >= 2
        updated.append({
            "id": do.id,
            "total_qty": do.total_qty,
            "total_amount": float(do.total_amount or 0),
            "items": do_items,
        })
    db.flush()
    return updated


@router.get("/vinamilk-orders/product-options")
def list_vinamilk_order_product_options(
    distributor_code: str | None = Query(default=None),
    order_number: str | None = Query(default=None),
    line_id: int | None = Query(default=None, ge=1),
    search: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Gợi ý mã sản phẩm đã đăng ký (distributor_products) để thay thế dòng hàng trong đơn."""
    source_line = None
    if line_id is not None:
        if not order_number:
            raise HTTPException(status_code=400, detail="Thiếu số đơn hàng để tra giá thay thế.")
        clean_order_num = order_number.strip()
        _ensure_snapshot_order_in_scope(db, clean_order_num, current_user)
        source_line = db.get(VinamilkOrderSnapshot, line_id)
        if source_line is None or (source_line.order_number or "").strip().upper() != clean_order_num.upper():
            raise HTTPException(status_code=404, detail="Không tìm thấy dòng đơn hàng cần thay thế.")
        distributor_code = source_line.distributor_code or distributor_code

    stmt = select(DistributorProduct).where(DistributorProduct.status == "active")
    dist_id = _resolve_distributor_id_by_code(db, distributor_code)
    if source_line is not None:
        dist_id = _snapshot_line_distributor_id(db, source_line) or dist_id
    if dist_id is not None:
        stmt = stmt.where(DistributorProduct.distributor_id == dist_id)
    elif source_line is not None:
        stmt = stmt.where(DistributorProduct.distributor_id.is_(None))
    if search and search.strip():
        q = f"%{search.strip()}%"
        stmt = stmt.where(
            DistributorProduct.distributor_sku.ilike(q) | DistributorProduct.distributor_product_name.ilike(q)
        )
    items = db.scalars(stmt.order_by(DistributorProduct.distributor_sku.asc()).limit(limit)).all()
    seen: set[str] = set()
    result = []
    for item in items:
        sku = (item.distributor_sku or "").strip()
        if not sku or sku.upper() in seen:
            continue
        seen.add(sku.upper())
        result.append(
            {
                "product_code": sku,
                "product_name": item.distributor_product_name or "",
                "unit": item.unit or "",
                "supplier": item.supplier or "",
                **(
                    _replacement_price_details(
                        db,
                        item,
                        distributor_code,
                        source_line.customer_code,
                        _snapshot_line_distributor_id(db, source_line),
                    )
                    or {"unit_price": None, "price_list_name": None, "customer_type": None}
                    if source_line is not None
                    else {"unit_price": None, "price_list_name": None, "customer_type": None}
                ),
            }
        )
    return {"products": result}


class OrderLineReplaceProductRequest(BaseModel):
    new_product_code: str = Field(min_length=1, max_length=120)
    new_product_name: str | None = Field(default=None, max_length=255)
    reason: str | None = Field(default=None, max_length=300)
    expected_unit_price: float | None = Field(default=None, ge=0)


@router.patch("/vinamilk-orders/{order_number}/lines/{line_id}/product")
def replace_vinamilk_order_line_product(
    order_number: str,
    line_id: int,
    payload: OrderLineReplaceProductRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Admin thay mã hàng thiếu tồn, dùng giá hiện hành áp dụng cho khách hàng và đồng bộ DO nháp."""
    clean_order_num, line, _rows = _load_editable_order_line(db, order_number, line_id, current_user)
    _ensure_snapshot_order_not_invoiced(db, clean_order_num)
    new_code = payload.new_product_code.strip()
    if not new_code:
        raise HTTPException(status_code=400, detail="Mã sản phẩm thay thế không được để trống.")
    old_code = (line.product_code or _field(line.raw_payload or {}, ("productCode", "itemCode", "sku", "Mã sản phẩm")) or "").strip()
    if old_code.upper() == new_code.upper():
        raise HTTPException(status_code=400, detail="Mã sản phẩm thay thế trùng với mã hiện tại.")
    old_name = line.product_name or ""

    dist_id = _snapshot_line_distributor_id(db, line)
    prod_stmt = select(DistributorProduct).where(
        func.upper(DistributorProduct.distributor_sku) == new_code.upper(),
        DistributorProduct.status == "active",
    )
    if dist_id is not None:
        prod_stmt = prod_stmt.where(DistributorProduct.distributor_id == dist_id)
    else:
        prod_stmt = prod_stmt.where(DistributorProduct.distributor_id.is_(None))
    catalog_matches = db.scalars(prod_stmt.order_by(DistributorProduct.id.asc())).all()
    if not catalog_matches:
        raise HTTPException(status_code=404, detail=f"Mã sản phẩm {new_code} chưa được đăng ký trong Sản phẩm DMS.")
    if dist_id is None and len(catalog_matches) > 1:
        raise HTTPException(
            status_code=409,
            detail="Không xác định được nhà phân phối của dòng đơn hàng để chọn đúng mã sản phẩm.",
        )
    catalog = catalog_matches[0]

    price_details = _replacement_price_details(
        db,
        catalog,
        line.distributor_code,
        line.customer_code,
        dist_id,
    )
    if price_details is None:
        raise HTTPException(
            status_code=409,
            detail=f"Không tìm thấy bảng giá hiện hành cho {new_code} áp dụng cho khách hàng {line.customer_code or 'này'}.",
        )
    new_unit_price = round(float(price_details["unit_price"]), 2)
    if payload.expected_unit_price is not None and abs(payload.expected_unit_price - new_unit_price) > 0.01:
        raise HTTPException(
            status_code=409,
            detail="Giá thay thế đã thay đổi. Vui lòng tải lại giá và xác nhận lại trước khi cập nhật.",
        )

    resolved_code = catalog.distributor_sku.strip()
    resolved_name = (payload.new_product_name or "").strip() or catalog.distributor_product_name or resolved_code
    actor = getattr(current_user, "username", None)
    from app.services.delivery_order_service import _snapshot_line_metrics

    sale_qty, _promo_qty, _total_qty, old_gross, old_discount, _old_net = _snapshot_line_metrics(line)
    old_unit_price = round(float(old_gross) / sale_qty, 2) if sale_qty > 0 else 0.0
    discount_ratio = min(1.0, float(old_discount / old_gross)) if old_gross > 0 else 0.0
    new_gross = round(new_unit_price * sale_qty, 2)
    new_discount = round(new_gross * discount_ratio, 2)
    new_net = round(max(0.0, new_gross - new_discount), 2)

    new_payload = dict(line.raw_payload or {})
    if not new_payload.get("originalProductCode") and old_code:
        new_payload["originalProductCode"] = old_code
        new_payload["originalProductName"] = old_name
        new_payload["originalUnitPrice"] = old_unit_price
        new_payload["originalGrossAmount"] = float(old_gross)
        new_payload["originalDiscountAmount"] = float(old_discount)
    for key in ("productCode", "Mã sản phẩm"):
        new_payload[key] = resolved_code
    for key in ("productName", "Sản phẩm", "Tên sản phẩm"):
        new_payload[key] = resolved_name
    new_payload["Đơn giá"] = new_unit_price
    new_payload["Giá trị"] = new_gross
    new_payload["Số tiền CK"] = new_discount
    if catalog.unit:
        new_payload["ĐVT"] = catalog.unit
    new_payload["productReplacedBy"] = actor
    new_payload["productReplacedAt"] = datetime.utcnow().isoformat()
    new_payload["productReplacementPriceList"] = price_details["price_list_name"]
    history = new_payload.get("productReplacementHistory")
    history = list(history) if isinstance(history, list) else []
    history.append({
        "from_product_code": old_code,
        "from_product_name": old_name,
        "to_product_code": resolved_code,
        "to_product_name": resolved_name,
        "old_unit_price": old_unit_price,
        "new_unit_price": new_unit_price,
        "price_list_name": price_details["price_list_name"],
        "reason": payload.reason.strip() if payload.reason else None,
        "performed_by": actor,
        "performed_at": datetime.utcnow().isoformat(),
    })
    new_payload["productReplacementHistory"] = history
    if payload.reason:
        new_payload["productReplaceReason"] = payload.reason.strip()
    line.raw_payload = new_payload
    line.product_code = resolved_code
    line.product_name = resolved_name
    if actor:
        line.performed_by = actor
    linked_items = _active_do_items_for_snapshot_line(db, clean_order_num, line.id)
    if not linked_items:
        active_do_line_exists = db.scalar(
            select(DeliveryOrderItem.id)
            .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderItem.delivery_order_id)
            .where(
                func.upper(DeliveryOrderItem.source_order_number) == clean_order_num.upper(),
                DeliveryOrder.status == "DRAFT",
                DeliveryOrder.delivery_request_id.is_(None),
                func.upper(DeliveryOrderItem.sku) == old_code.upper(),
            )
            .limit(1)
        )
        if active_do_line_exists is not None:
            raise HTTPException(
                status_code=409,
                detail="Không xác định được chính xác dòng DO tương ứng. Hãy đồng bộ lại DO trước khi sửa đơn.",
            )
    updated_do_ids = {item.delivery_order_id for item in linked_items}
    for item in linked_items:
        item_old_gross = float(item.unit_price or 0) * int(item.sale_qty or 0)
        item_discount_ratio = (
            min(1.0, float(item.discount_amount or 0) / item_old_gross)
            if item_old_gross > 0
            else 0.0
        )
        item_new_gross = new_unit_price * int(item.sale_qty or 0)
        item.discount_amount = round(item_new_gross * item_discount_ratio, 2)
        item.unit_price = new_unit_price
        item.product_id = catalog.id
        item.sku = resolved_code
        item.product_name = resolved_name
        item.boxes_per_carton = max(1, int(catalog.boxes_per_carton or 1))
        item.amount = round(max(0.0, item_new_gross - float(item.discount_amount or 0)), 2)
    updated_dos = _refresh_draft_do_totals(db, clean_order_num, updated_do_ids)
    updated_dos_out = [
        {
            "id": do_row["id"],
            "total_qty": do_row["total_qty"],
            "total_amount": do_row["total_amount"],
            "updated_items": [
                {
                    "id": item.id,
                    "source_order_line_id": item.source_order_line_id,
                    "product_id": item.product_id,
                    "sku": item.sku,
                    "product_name": item.product_name,
                    "invoice_product_code": catalog.invoice_product_code,
                    "invoice_product_name": catalog.invoice_product_name,
                    "boxes_per_carton": item.boxes_per_carton,
                    "sale_qty": item.sale_qty,
                    "promo_qty": item.promo_qty,
                    "quantity": item.quantity,
                    "unit_price": float(item.unit_price or 0),
                    "discount_amount": float(item.discount_amount or 0),
                    "amount": float(item.amount or 0),
                }
                for item in linked_items
                if item.delivery_order_id == do_row["id"]
            ],
        }
        for do_row in updated_dos
    ]
    db.add(VinamilkOrderLineEdit(
        distributor_code=line.distributor_code,
        order_number=clean_order_num,
        source_line_id=line.id,
        action="REPLACE",
        old_product_code=old_code,
        new_product_code=resolved_code,
        old_product_name=old_name,
        new_product_name=resolved_name,
        quantity=int(_total_qty),
        old_unit_price=old_unit_price,
        new_unit_price=new_unit_price,
        old_amount=round(float(old_gross - old_discount), 2),
        new_amount=new_net,
        reason=payload.reason.strip() if payload.reason else None,
        performed_by=actor,
        details={
            "price_list_name": price_details["price_list_name"],
            "discount_rate": discount_ratio,
        },
    ))
    logger.info(
        "Order line product replaced order=%s line=%s old=%s new=%s price=%s list=%s by=%s reason=%s",
        clean_order_num, line.id, old_code, resolved_code, new_unit_price,
        price_details["price_list_name"], actor, payload.reason,
    )
    db.commit()
    return {
        "order_number": clean_order_num,
        "line_id": line.id,
        "old_product_code": old_code,
        "product_code": resolved_code,
        "product_name": resolved_name,
        "old_unit_price": old_unit_price,
        "new_unit_price": new_unit_price,
        "old_line_total": round(float(old_gross - old_discount), 2),
        "new_line_total": new_net,
        "price_list_name": price_details["price_list_name"],
        "updated_dos": updated_dos_out,
        "performed_by": actor,
    }


@router.delete("/vinamilk-orders/{order_number}/lines/{line_id}")
def delete_vinamilk_order_line(
    order_number: str,
    line_id: int,
    reason: str | None = Query(default=None, max_length=300),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Admin xóa một dòng sản phẩm khỏi đơn hàng khi kho không có hàng."""
    clean_order_num, line, rows = _load_editable_order_line(db, order_number, line_id, current_user)
    _ensure_snapshot_order_not_invoiced(db, clean_order_num)
    if len(rows) <= 1:
        raise HTTPException(
            status_code=400,
            detail="Đơn chỉ còn 1 dòng sản phẩm, không thể xóa. Hãy hủy/xóa cả đơn hàng.",
        )
    deleted = {
        "line_id": line.id,
        "product_code": line.product_code,
        "product_name": line.product_name,
    }
    from app.services.delivery_order_service import _snapshot_line_metrics

    sale_qty, _promo_qty, total_qty, gross_amount, discount_amount, net_amount = _snapshot_line_metrics(line)
    old_unit_price = round(float(gross_amount) / sale_qty, 2) if sale_qty > 0 else 0.0
    linked_items = _active_do_items_for_snapshot_line(db, clean_order_num, line.id)
    updated_do_ids = {item.delivery_order_id for item in linked_items}
    linked_item_ids = {item.id for item in linked_items}
    for do_id in updated_do_ids:
        remaining_count = db.scalar(
            select(func.count(DeliveryOrderItem.id)).where(
                DeliveryOrderItem.delivery_order_id == do_id,
                DeliveryOrderItem.id.not_in(linked_item_ids),
            )
        )
        if not remaining_count:
            raise HTTPException(
                status_code=409,
                detail="Không thể bỏ dòng hàng cuối cùng của một DO. Hãy xử lý/hủy DO đó trước.",
            )
    for item in linked_items:
        db.delete(item)
    updated_dos = _refresh_draft_do_totals(db, clean_order_num, updated_do_ids)
    db.execute(delete(VinamilkOrderAllocation).where(VinamilkOrderAllocation.snapshot_id == line.id))
    db.add(VinamilkOrderLineEdit(
        distributor_code=line.distributor_code,
        order_number=clean_order_num,
        source_line_id=line.id,
        action="DELETE",
        old_product_code=line.product_code,
        old_product_name=line.product_name,
        quantity=int(total_qty),
        old_unit_price=old_unit_price,
        old_amount=round(float(net_amount), 2),
        reason=reason,
        performed_by=getattr(current_user, "username", None),
        details={
            "gross_amount": float(gross_amount),
            "discount_amount": float(discount_amount),
        },
    ))
    logger.info(
        "Order line deleted order=%s line=%s product=%s by=%s reason=%s",
        clean_order_num, line_id, line.product_code, getattr(current_user, "username", None), reason,
    )
    db.delete(line)
    db.commit()
    return {
        "order_number": clean_order_num,
        "deleted": deleted,
        "remaining_lines": len(rows) - 1,
        "updated_dos": [
            {
                "id": do_row["id"],
                "total_qty": do_row["total_qty"],
                "total_amount": do_row["total_amount"],
                "removed_item_ids": [
                    item.id for item in linked_items if item.delivery_order_id == do_row["id"]
                ],
            }
            for do_row in updated_dos
        ],
    }


@router.patch("/vinamilk-orders/{new_order_number}/replacement")
def update_vinamilk_order_replacement(
    new_order_number: str,
    payload: OrderReplacementUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_snapshot_order_in_scope(db, new_order_number, current_user)
    if payload.replaced_order_number:
        for old_num in payload.replaced_order_number.split(","):
            if old_num.strip():
                _ensure_snapshot_order_in_scope(db, old_num.strip(), current_user)
    actor = getattr(current_user, "username", None)
    _update_order_replacement(
        db,
        new_order_number,
        payload.replaced_order_number,
        performed_by=actor,
    )
    db.commit()
    return {
        "new_order_number": new_order_number,
        "replaced_order_number": payload.replaced_order_number.strip() if payload.replaced_order_number else None,
        "performed_by": actor if payload.replaced_order_number and payload.replaced_order_number.strip() else "Hệ thống",
    }


class ReconcileReplacedRequest(BaseModel):
    new_order_number: str = Field(min_length=1, max_length=120)
    target_order_numbers: list[str] = Field(min_length=1)
    note: str | None = Field(default=None, max_length=500)


def _resolve_order_delivery_employee_map(
    db: Session,
    order_numbers: list[str],
) -> dict[str, dict[str, Any]]:
    """Tra cứu NVGH (employee_id, code, name) theo mã đơn từ DeliveryOrder và DeliveryRequestOrder."""
    upper_nums = list(dict.fromkeys((n or "").strip().upper() for n in order_numbers if (n or "").strip()))
    if not upper_nums:
        return {}

    emp_by_order: dict[str, int] = {}
    status_rank = {
        "DELIVERED": 0,
        "PARTIAL_DELIVERED": 1,
        "IN_TRANSIT": 2,
        "ASSIGNED": 3,
        "DRAFT": 4,
    }
    best_rank: dict[str, tuple[int, int]] = {}

    # 1. Ưu tiên từ DeliveryOrder (DO chưa hủy có gắn NVGH)
    for o_num, do_id, do_status, emp_id in db.execute(
        select(
            DeliveryOrderSource.order_number,
            DeliveryOrder.id,
            DeliveryOrder.status,
            DeliveryOrder.employee_id,
        )
        .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
        .where(
            func.upper(func.trim(DeliveryOrderSource.order_number)).in_(upper_nums),
            DeliveryOrder.status != "CANCELLED",
            DeliveryOrder.employee_id.is_not(None),
        )
    ).all():
        if not o_num or emp_id is None:
            continue
        key = o_num.strip().upper()
        rank = (status_rank.get((do_status or "").strip().upper(), 9), -int(do_id or 0))
        prev = best_rank.get(key)
        if prev is None or rank < prev:
            best_rank[key] = rank
            emp_by_order[key] = int(emp_id)

    # 2. Fallback từ DeliveryRequestOrder (Phiếu xuất kho chưa hủy có gắn NVGH)
    missing_nums = [n for n in upper_nums if n not in emp_by_order]
    if missing_nums:
        dro_rank_map: dict[str, tuple[int, int]] = {}
        for o_num, dro_id, req_status, emp_id in db.execute(
            select(
                DeliveryRequestOrder.order_number,
                DeliveryRequestOrder.id,
                DeliveryRequest.status,
                DeliveryRequestOrder.employee_id,
            )
            .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
            .where(
                func.upper(func.trim(DeliveryRequestOrder.order_number)).in_(missing_nums),
                DeliveryRequest.status != "CANCELLED",
                DeliveryRequestOrder.employee_id.is_not(None),
            )
        ).all():
            if not o_num or emp_id is None:
                continue
            key = o_num.strip().upper()
            rank = (0 if (req_status or "").upper() == "COMPLETED" else 1, -int(dro_id or 0))
            prev = dro_rank_map.get(key)
            if prev is None or rank < prev:
                dro_rank_map[key] = rank
                emp_by_order[key] = int(emp_id)

    if not emp_by_order:
        return {}

    emp_ids = set(emp_by_order.values())
    employees = {
        int(e.id): e
        for e in db.scalars(select(Employee).where(Employee.id.in_(emp_ids))).all()
    }
    result: dict[str, dict[str, Any]] = {}
    for ord_u, emp_id in emp_by_order.items():
        emp = employees.get(emp_id)
        if emp is None:
            continue
        result[ord_u] = {
            "employee_id": int(emp.id),
            "employee_code": (emp.code or "").strip(),
            "employee_name": (emp.name or "").strip(),
        }
    return result


def _compute_reconcile_replaced_preview(
    db: Session,
    new_order_number: str,
    target_order_numbers: list[str],
) -> dict[str, Any]:
    clean_new = (new_order_number or "").strip()
    clean_targets = list(dict.fromkeys(t.strip() for t in target_order_numbers if (t or "").strip()))
    errors: list[str] = []
    warnings: list[str] = []

    if not clean_new:
        errors.append("Mã đơn DMS đánh lại không hợp lệ.")
    if not clean_targets:
        errors.append("Vui lòng chọn ít nhất 1 đơn con đã giao thành công để khớp.")
    if clean_new.upper() in {t.upper() for t in clean_targets}:
        errors.append("Đơn mới không thể tự khớp với chính nó.")

    # Kiểm tra đơn mới tồn tại và chưa bị xuất kho/giao hàng/khớp trước đó
    new_snaps = list(
        db.scalars(
            select(VinamilkOrderSnapshot).where(
                func.upper(func.trim(VinamilkOrderSnapshot.order_number)) == clean_new.upper()
            )
        ).all()
    )
    if not new_snaps:
        errors.append(f"Không tìm thấy đơn hàng {clean_new} trong dữ liệu đã đồng bộ.")

    existing_new_rep = db.get(VinamilkOrderReplacement, clean_new)
    if existing_new_rep is not None:
        errors.append(
            f"Đơn {clean_new} đã có liên kết ({existing_new_rep.replacement_type}: {existing_new_rep.replaced_order_number})."
        )

    # Kiểm tra đơn mới đã giao/xuất kho chưa
    new_shipped_do = db.scalar(
        select(DeliveryOrder.code)
        .join(DeliveryOrderSource, DeliveryOrderSource.delivery_order_id == DeliveryOrder.id)
        .where(
            func.upper(func.trim(DeliveryOrderSource.order_number)) == clean_new.upper(),
            DeliveryOrder.status.in_(("ASSIGNED", "IN_TRANSIT", "DELIVERED", "PARTIAL_DELIVERED")),
        )
        .limit(1)
    )
    if new_shipped_do:
        errors.append(f"Đơn mới {clean_new} đã thuộc Lệnh giao hàng {new_shipped_do} đang/đã giao, không thể khớp bù.")

    # Kiểm tra các đơn target đều đã giao thành công (DELIVERED) và chưa được khớp bởi đơn RECONCILE_REPLACED khác
    already_reconciled_targets: dict[str, str] = {}
    for rep in db.scalars(
        select(VinamilkOrderReplacement).where(
            VinamilkOrderReplacement.replacement_type == "RECONCILE_REPLACED"
        )
    ).all():
        for part in (rep.replaced_order_number or "").split(","):
            pu = part.strip().upper()
            if pu:
                already_reconciled_targets[pu] = rep.new_order_number

    target_upper_list = [t.upper() for t in clean_targets]
    delivered_set: set[str] = set()
    if target_upper_list:
        for o_num in db.scalars(
            select(DeliveryOrderSource.order_number)
            .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
            .where(
                func.upper(func.trim(DeliveryOrderSource.order_number)).in_(target_upper_list),
                DeliveryOrder.status == "DELIVERED",
            )
        ).all():
            if o_num:
                delivered_set.add(o_num.strip().upper())
        for o_num in db.scalars(
            select(DeliveryRequestOrder.order_number)
            .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
            .where(
                func.upper(func.trim(DeliveryRequestOrder.order_number)).in_(target_upper_list),
                DeliveryRequest.status == "COMPLETED",
                DeliveryRequestOrder.delivery_status == "DELIVERED",
            )
        ).all():
            if o_num:
                delivered_set.add(o_num.strip().upper())

    for t in clean_targets:
        tu = t.upper()
        if tu in already_reconciled_targets:
            errors.append(f"Đơn {t} đã được khớp trước đó với đơn {already_reconciled_targets[tu]}.")
        elif tu not in delivered_set:
            errors.append(f"Đơn {t} chưa ở trạng thái Giao thành công (DELIVERED), không thể khớp bù.")

    # Kiểm tra NVGH của các đơn đã giao (target) để xác định NVGH nhận điều chỉnh công nợ chênh lệch giá.
    # Đơn DMS mới bấm lại thường chưa gắn NVGH nên KHÔNG ràng buộc đơn mới phải trùng NVGH.
    emp_map = _resolve_order_delivery_employee_map(db, [clean_new, *clean_targets])
    new_emp_info = emp_map.get(clean_new.upper())
    target_emp_by_id: dict[int, dict[str, Any]] = {}
    missing_emp_targets: list[str] = []
    for t in clean_targets:
        info = emp_map.get(t.upper())
        if info is None:
            missing_emp_targets.append(t)
        else:
            target_emp_by_id[info["employee_id"]] = info

    resolved_emp_info: dict[str, Any] | None = None
    if missing_emp_targets:
        errors.append(
            f"Đơn đã giao chưa gắn Nhân viên giao hàng (NVGH): {', '.join(missing_emp_targets)}."
        )
    elif len(target_emp_by_id) > 1:
        labels = ", ".join(
            f"{v['employee_code']} - {v['employee_name']}" for v in target_emp_by_id.values()
        )
        errors.append(
            f"Các đơn đã giao không cùng Nhân viên giao hàng ({labels}). Vui lòng chọn các đơn cùng NVGH để điều chỉnh công nợ chính xác."
        )
    elif len(target_emp_by_id) == 1:
        resolved_emp_info = next(iter(target_emp_by_id.values()))

    target_snaps = (
        list(
            db.scalars(
                select(VinamilkOrderSnapshot).where(
                    func.upper(func.trim(VinamilkOrderSnapshot.order_number)).in_(target_upper_list)
                )
            ).all()
        )
        if target_upper_list
        else []
    )

    def _agg_snaps(snaps: list[VinamilkOrderSnapshot]) -> tuple[dict[str, dict[str, Any]], float, float]:
        by_sku: dict[str, dict[str, Any]] = {}
        tot_qty = 0.0
        tot_amt = 0.0
        for s in snaps:
            sku = (s.product_code or "").strip().upper()
            if not sku:
                continue
            raw = s.raw_payload if isinstance(s.raw_payload, dict) else {}
            sale_q = _float_from_payload(raw, ("Số lượng", "quantity", "qty"))
            promo_q = _float_from_payload(raw, ("Số lượng KM", "promotionQuantity", "freeQuantity"))
            q = sale_q + promo_q
            net_v = _float_from_payload(raw, ("Thành tiền",))
            gross_v = _float_from_payload(raw, ("Giá trị", "amount", "totalValue"))
            disc_v = _float_from_payload(raw, ("Số tiền CK", "discountAmount"))
            amt = net_v if net_v > 0 else max(0.0, gross_v - disc_v)
            entry = by_sku.setdefault(
                sku,
                {
                    "sku": sku,
                    "product_name": (s.product_name or str(raw.get("Sản phẩm") or "")).strip(),
                    "qty": 0.0,
                    "amount": 0.0,
                },
            )
            entry["qty"] += q
            entry["amount"] += amt
            tot_qty += q
            tot_amt += amt
        return by_sku, round(tot_qty, 4), round(tot_amt, 2)

    new_by_sku, total_new_qty, total_new_amt = _agg_snaps(new_snaps)
    tgt_by_sku, total_tgt_qty, total_tgt_amt = _agg_snaps(target_snaps)

    all_skus = sorted(set(new_by_sku.keys()) | set(tgt_by_sku.keys()))
    comparison_lines: list[dict[str, Any]] = []
    has_qty_mismatch = False
    for sku in all_skus:
        n_item = new_by_sku.get(sku)
        t_item = tgt_by_sku.get(sku)
        nq = round(n_item["qty"], 4) if n_item else 0.0
        tq = round(t_item["qty"], 4) if t_item else 0.0
        na = round(n_item["amount"], 2) if n_item else 0.0
        ta = round(t_item["amount"], 2) if t_item else 0.0
        dq = round(nq - tq, 4)
        da = round(na - ta, 2)
        if abs(dq) > 1e-4:
            has_qty_mismatch = True
        comparison_lines.append({
            "sku": sku,
            "product_name": (n_item["product_name"] if n_item else "") or (t_item["product_name"] if t_item else ""),
            "new_qty": nq,
            "target_qty": tq,
            "diff_qty": dq,
            "new_amount": na,
            "target_amount": ta,
            "diff_amount": da,
            "is_matched": abs(dq) <= 1e-4 and abs(da) <= 100.0,
        })

    diff_total_qty = round(total_new_qty - total_tgt_qty, 4)
    diff_total_amt = round(total_new_amt - total_tgt_amt, 2)
    emp_label = (
        f"{resolved_emp_info['employee_code']} - {resolved_emp_info['employee_name']}"
        if resolved_emp_info
        else "NVGH"
    )
    if has_qty_mismatch:
        errors.append(
            f"Số lượng từng sản phẩm giữa đơn mới {clean_new} ({total_new_qty:g}) và tổng các đơn đã giao ({total_tgt_qty:g}) chưa khớp."
        )
    elif diff_total_amt >= 1.0:
        warnings.append(
            f"Đơn mới cao hơn tổng đơn đã giao +{diff_total_amt:,.0f}đ: xác nhận sẽ tự động GHI TĂNG công nợ +{diff_total_amt:,.0f}đ cho NVGH {emp_label}."
        )
    elif diff_total_amt <= -1.0:
        warnings.append(
            f"Đơn mới thấp hơn tổng đơn đã giao {diff_total_amt:,.0f}đ: xác nhận sẽ tự động GIẢM TRỪ công nợ {abs(diff_total_amt):,.0f}đ cho NVGH {emp_label}."
        )

    return {
        "new_order_number": clean_new,
        "target_order_numbers": clean_targets,
        "delivery_employee_id": resolved_emp_info["employee_id"] if resolved_emp_info else None,
        "delivery_employee_code": resolved_emp_info["employee_code"] if resolved_emp_info else None,
        "delivery_employee_name": resolved_emp_info["employee_name"] if resolved_emp_info else None,
        "new_order_employee_id": new_emp_info["employee_id"] if new_emp_info else None,
        "new_order_employee_code": new_emp_info["employee_code"] if new_emp_info else None,
        "new_order_employee_name": new_emp_info["employee_name"] if new_emp_info else None,
        "total_new_qty": total_new_qty,
        "total_target_qty": total_tgt_qty,
        "diff_qty": diff_total_qty,
        "total_new_amount": total_new_amt,
        "total_target_amount": total_tgt_amt,
        "diff_amount": diff_total_amt,
        "comparison_lines": comparison_lines,
        "errors": errors,
        "warnings": warnings,
        "can_confirm": len(errors) == 0 and len(comparison_lines) > 0,
    }


@router.get("/vinamilk-orders/reconcile-candidates")
def list_reconcile_replaced_candidates(
    new_order_number: str = Query(default="", max_length=120),
    search: str = Query(default="", max_length=120),
    include_in_progress: bool = Query(default=False),
    limit: int = Query(default=60, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Danh sách các đơn đã giao thành công (DELIVERED) có thể dùng để khớp với 1 đơn DMS đánh lại (1-N)."""
    # 1. Lấy các đơn đã được khớp RECONCILE_REPLACED trước đó để loại trừ
    already_reconciled: set[str] = set()
    split_parent_map: dict[str, str] = {}
    for rep in db.scalars(select(VinamilkOrderReplacement)).all():
        rtype = (getattr(rep, "replacement_type", None) or "MANUAL").strip().upper()
        if rtype == "RECONCILE_REPLACED":
            for p in (rep.replaced_order_number or "").split(","):
                if p.strip():
                    already_reconciled.add(p.strip().upper())
        elif rtype == "SPLIT" and rep.new_order_number and rep.replaced_order_number:
            split_parent_map[rep.new_order_number.strip().upper()] = rep.replaced_order_number.strip()

    # 2. Tìm tất cả mã đơn đang ở trạng thái DELIVERED (và tùy chọn IN_TRANSIT / PARTIAL_DELIVERED để tra cứu)
    allowed_statuses = ("DELIVERED", "PARTIAL_DELIVERED", "IN_TRANSIT") if include_in_progress else ("DELIVERED",)
    status_priority = {"DELIVERED": 0, "PARTIAL_DELIVERED": 1, "IN_TRANSIT": 2}
    order_status_map: dict[str, str] = {}

    def _record_status(o_num: str | None, st: str | None) -> None:
        if not o_num or not st:
            return
        key = o_num.strip().upper()
        st_u = st.strip().upper()
        if st_u not in status_priority:
            return
        prev = order_status_map.get(key)
        if prev is None or status_priority[st_u] < status_priority[prev]:
            order_status_map[key] = st_u

    for o_num, st in db.execute(
        select(DeliveryOrderSource.order_number, DeliveryOrder.status)
        .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
        .where(DeliveryOrder.status.in_(allowed_statuses))
    ).all():
        _record_status(o_num, st)

    for o_num, st in db.execute(
        select(DeliveryRequestOrder.order_number, DeliveryRequestOrder.delivery_status)
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
        .where(
            DeliveryRequest.status == "COMPLETED",
            DeliveryRequestOrder.delivery_status.in_(allowed_statuses),
        )
    ).all():
        _record_status(o_num, st)

    clean_new_upper = new_order_number.strip().upper()
    eligible_upper = [n for n in order_status_map.keys() if n not in already_reconciled and n != clean_new_upper]
    emp_lookup = _resolve_order_delivery_employee_map(
        db,
        ([new_order_number.strip()] if new_order_number.strip() else []) + eligible_upper,
    )
    new_order_emp = emp_lookup.get(clean_new_upper) if clean_new_upper else None
    if not eligible_upper:
        return {"items": [], "new_order_employee": new_order_emp}

    scope_dist_code = _resolve_user_distributor_code(db, current_user)
    stmt = (
        select(VinamilkOrderSnapshot)
        .where(func.upper(func.trim(VinamilkOrderSnapshot.order_number)).in_(eligible_upper))
        .order_by(VinamilkOrderSnapshot.order_created_date.desc(), VinamilkOrderSnapshot.id.desc())
    )
    if scope_dist_code:
        stmt = stmt.where(func.upper(func.trim(VinamilkOrderSnapshot.distributor_code)) == scope_dist_code)
    if search.strip():
        q = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                VinamilkOrderSnapshot.order_number.ilike(q),
                VinamilkOrderSnapshot.customer_code.ilike(q),
                VinamilkOrderSnapshot.customer_name.ilike(q),
            )
        )

    snaps = db.scalars(stmt.limit(2000)).all()
    grouped: dict[str, dict[str, Any]] = {}
    for s in snaps:
        ord_num = (s.order_number or "").strip()
        if not ord_num:
            continue
        raw = s.raw_payload if isinstance(s.raw_payload, dict) else {}
        sale_q = _float_from_payload(raw, ("Số lượng", "quantity", "qty"))
        promo_q = _float_from_payload(raw, ("Số lượng KM", "promotionQuantity", "freeQuantity"))
        net_v = _float_from_payload(raw, ("Thành tiền",))
        gross_v = _float_from_payload(raw, ("Giá trị", "amount", "totalValue"))
        disc_v = _float_from_payload(raw, ("Số tiền CK", "discountAmount"))
        amt = net_v if net_v > 0 else max(0.0, gross_v - disc_v)
        entry = grouped.get(ord_num)
        if entry is None:
            parent_num = split_parent_map.get(ord_num.upper())
            d_status = order_status_map.get(ord_num.upper(), "DELIVERED")
            emp_info = emp_lookup.get(ord_num.upper())
            entry = {
                "order_number": ord_num,
                "order_date": s.order_created_date.isoformat() if s.order_created_date else None,
                "customer_code": s.customer_code or "",
                "customer_name": s.customer_name or "",
                "parent_order_number": parent_num,
                "is_split_child": bool(parent_num),
                "delivery_status": d_status,
                "delivery_employee_id": emp_info["employee_id"] if emp_info else None,
                "delivery_employee_code": emp_info["employee_code"] if emp_info else None,
                "delivery_employee_name": emp_info["employee_name"] if emp_info else None,
                "total_qty": 0.0,
                "total_amount": 0.0,
                "line_count": 0,
            }
            grouped[ord_num] = entry
        entry["total_qty"] = round(entry["total_qty"] + sale_q + promo_q, 4)
        entry["total_amount"] = round(entry["total_amount"] + amt, 2)
        entry["line_count"] += 1

    items = list(grouped.values())
    # Ưu tiên đơn trùng NVGH với đơn mới (nếu có) -> DELIVERED -> đơn con tách (SPLIT) -> ngày mới nhất
    new_emp_id = new_order_emp["employee_id"] if new_order_emp else None
    items.sort(
        key=lambda x: (
            0 if (new_emp_id is not None and x.get("delivery_employee_id") == new_emp_id) else 1,
            status_priority.get(x.get("delivery_status", "DELIVERED"), 9),
            0 if x["is_split_child"] else 1,
            x["parent_order_number"] or "",
            x["order_date"] or "",
        ),
        reverse=False,
    )
    return {"items": items[:limit], "new_order_employee": new_order_emp}


@router.post("/vinamilk-orders/reconcile-preview")
def preview_reconcile_replaced_orders(
    payload: ReconcileReplacedRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_snapshot_order_in_scope(db, payload.new_order_number, current_user)
    for tgt in payload.target_order_numbers:
        _ensure_snapshot_order_in_scope(db, tgt, current_user)
    return _compute_reconcile_replaced_preview(db, payload.new_order_number, payload.target_order_numbers)


def _resolve_reconcile_effective_document_date(
    db: Session,
    new_order_number: str,
    target_order_numbers: list[str],
) -> datetime:
    """Tính mốc ngày hạch toán công nợ = min(ngày xuất/giao thực tế của đơn cũ, ngày đơn DMS mới)."""
    now = datetime.utcnow()
    target_uppers = [t.strip().upper() for t in target_order_numbers if (t or "").strip()]
    candidates: list[datetime] = []

    if target_uppers:
        # 1. Ngày xuất kho hoàn tất (DeliveryRequest.completed_at) của các đơn đã giao
        for dt in db.scalars(
            select(DeliveryRequest.completed_at)
            .join(DeliveryRequestOrder, DeliveryRequestOrder.delivery_request_id == DeliveryRequest.id)
            .where(
                func.upper(func.trim(DeliveryRequestOrder.order_number)).in_(target_uppers),
                DeliveryRequest.status == "COMPLETED",
                DeliveryRequest.completed_at.is_not(None),
            )
        ).all():
            if dt is not None:
                candidates.append(dt)

        # 2. Ngày giao hàng trên DeliveryOrder (delivered_at / updated_at)
        for delivered_dt, updated_dt in db.execute(
            select(DeliveryOrder.delivered_at, DeliveryOrder.updated_at)
            .join(DeliveryOrderSource, DeliveryOrderSource.delivery_order_id == DeliveryOrder.id)
            .where(
                func.upper(func.trim(DeliveryOrderSource.order_number)).in_(target_uppers),
                DeliveryOrder.status == "DELIVERED",
            )
        ).all():
            dt = delivered_dt or updated_dt
            if dt is not None:
                candidates.append(dt)

    # 3. Ngày tạo đơn DMS mới (chuyển sang naive UTC đầu ngày VN nếu nhỏ hơn)
    clean_new_u = (new_order_number or "").strip().upper()
    if clean_new_u:
        for d in db.scalars(
            select(VinamilkOrderSnapshot.order_created_date).where(
                func.upper(func.trim(VinamilkOrderSnapshot.order_number)) == clean_new_u,
                VinamilkOrderSnapshot.order_created_date.is_not(None),
            )
        ).all():
            if d is not None:
                candidates.append(datetime(d.year, d.month, d.day, 0, 0, 0) - timedelta(hours=7))

    return min(candidates) if candidates else now


@router.post("/vinamilk-orders/reconcile-confirm")
def confirm_reconcile_replaced_orders(
    payload: ReconcileReplacedRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_snapshot_order_in_scope(db, payload.new_order_number, current_user)
    for tgt in payload.target_order_numbers:
        _ensure_snapshot_order_in_scope(db, tgt, current_user)
    _ensure_snapshot_orders_period_open(
        db,
        [payload.new_order_number, *payload.target_order_numbers],
        action_label="xác nhận khớp đơn DMS thay thế",
    )
    actor = getattr(current_user, "username", None) or "system"
    preview = _compute_reconcile_replaced_preview(db, payload.new_order_number, payload.target_order_numbers)
    if not preview["can_confirm"]:
        raise HTTPException(
            status_code=400,
            detail=" ".join(preview["errors"]) or "Không thể xác nhận khớp đơn DMS đánh lại.",
        )

    clean_new = preview["new_order_number"]
    joined_targets = ", ".join(preview["target_order_numbers"])

    db.add(
        VinamilkOrderReplacement(
            new_order_number=clean_new,
            replaced_order_number=joined_targets,
            replacement_type="RECONCILE_REPLACED",
            performed_by=actor,
        )
    )

    # Tự động hủy DO nháp (DRAFT) của đơn mới để chống xuất kho lần 2
    try:
        from app.services.delivery_order_service import cancel_draft_dos_for_order

        cancel_draft_dos_for_order(
            db,
            clean_new,
            reason=f"Đơn DMS đánh lại đã khớp bù với các đơn đã giao: {joined_targets}",
            performed_by=actor,
            commit=False,
        )
    except Exception:
        pass

    # Đánh dấu trạng thái trên snapshot của đơn mới -> "Giao 1 phần/ Đã hủy"
    new_snaps = db.scalars(
        select(VinamilkOrderSnapshot).where(
            func.upper(func.trim(VinamilkOrderSnapshot.order_number)) == clean_new.upper()
        )
    ).all()
    for s in new_snaps:
        s.processing_status = "Giao 1 phần/ Đã hủy"

    # Hạch toán chênh lệch giá trị vào công nợ NVGH (đơn mới đắt hơn -> +nợ, rẻ hơn -> -nợ)
    # Mốc ngày công nợ (document_date) = min(ngày xuất/giao thực tế đơn cũ, ngày đơn mới)
    diff_amount = round(float(preview.get("diff_amount") or 0.0), 2)
    delivery_emp_id = preview.get("delivery_employee_id")
    delivery_emp_code = preview.get("delivery_employee_code") or ""
    delivery_emp_name = preview.get("delivery_employee_name") or ""
    effective_doc_date = _resolve_reconcile_effective_document_date(
        db, clean_new, preview["target_order_numbers"]
    )
    debt_adjusted = False
    if delivery_emp_id is not None and abs(diff_amount) >= 1.0:
        emp = db.scalar(select(Employee).where(Employee.id == int(delivery_emp_id)).with_for_update())
        if emp is None:
            raise HTTPException(status_code=400, detail="Không tìm thấy Nhân viên giao hàng để điều chỉnh công nợ.")
        now = datetime.utcnow()
        sign = "+" if diff_amount > 0 else ""
        adj_label = "Tăng công nợ" if diff_amount > 0 else "Giảm trừ công nợ"
        ledger_note = (
            f"{adj_label} lệch giá khớp đơn DMS {clean_new} ↔ {joined_targets} ({sign}{diff_amount:,.0f}đ)"
        )
        if payload.note and payload.note.strip():
            ledger_note = f"{ledger_note} | {payload.note.strip()}"
        db.add(
            DebtLedgerEntry(
                party_type="EMPLOYEE",
                party_id=int(emp.id),
                entry_type="ADJUSTMENT",
                amount=diff_amount,
                source_type="ORDER_RECONCILE",
                source_id=None,
                source_code=clean_new[:50],
                document_date=effective_doc_date,
                note=ledger_note[:255],
                created_by=actor,
                created_at=now,
            )
        )
        debt_adjusted = True

    db.commit()
    debt_msg = ""
    if debt_adjusted:
        emp_lbl = f"{delivery_emp_code} - {delivery_emp_name}".strip(" -")
        eff_vn_date = (effective_doc_date + timedelta(hours=7)).strftime("%d/%m/%Y")
        if diff_amount > 0:
            debt_msg = f" Đã ghi tăng công nợ +{diff_amount:,.0f}đ cho NVGH {emp_lbl} (tính vào ngày {eff_vn_date})."
        else:
            debt_msg = f" Đã giảm trừ công nợ {abs(diff_amount):,.0f}đ cho NVGH {emp_lbl} (tính vào ngày {eff_vn_date})."
    return {
        "new_order_number": clean_new,
        "target_order_numbers": preview["target_order_numbers"],
        "replacement_type": "RECONCILE_REPLACED",
        "performed_by": actor,
        "diff_amount": diff_amount,
        "debt_adjusted": debt_adjusted,
        "effective_document_date": (effective_doc_date + timedelta(hours=7)).date().isoformat(),
        "delivery_employee_id": delivery_emp_id,
        "delivery_employee_code": delivery_emp_code,
        "delivery_employee_name": delivery_emp_name,
        "message": f"Đã khớp đơn DMS {clean_new} (Giao 1 phần/ Đã hủy) với {len(preview['target_order_numbers'])} đơn đã giao ({joined_targets}).{debt_msg}",
    }


@router.delete("/vinamilk-orders/{new_order_number}/reconcile-replaced")
def undo_reconcile_replaced_order(
    new_order_number: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_snapshot_order_in_scope(db, new_order_number, current_user)
    _ensure_snapshot_orders_period_open(
        db,
        [new_order_number],
        action_label="hoàn tác khớp đơn DMS thay thế",
    )
    actor = getattr(current_user, "username", None) or "system"
    clean_new = (new_order_number or "").strip()
    rep = db.get(VinamilkOrderReplacement, clean_new)
    if rep is None or getattr(rep, "replacement_type", None) != "RECONCILE_REPLACED":
        raise HTTPException(status_code=404, detail="Không tìm thấy liên kết khớp đơn giao cho đơn hàng này.")

    db.delete(rep)
    new_snaps = db.scalars(
        select(VinamilkOrderSnapshot).where(
            func.upper(func.trim(VinamilkOrderSnapshot.order_number)) == clean_new.upper()
        )
    ).all()
    for s in new_snaps:
        if s.processing_status in ("Đã khớp đơn giao", "Giao 1 phần/ Đã hủy"):
            s.processing_status = None

    # Đảo bút toán công nợ chênh lệch giá (nếu trước đó đã ghi nhận cho NVGH)
    adj_entries = list(
        db.scalars(
            select(DebtLedgerEntry).where(
                DebtLedgerEntry.source_type == "ORDER_RECONCILE",
                DebtLedgerEntry.source_code == clean_new[:50],
                DebtLedgerEntry.entry_type == "ADJUSTMENT",
            )
        ).all()
    )
    reversed_count = 0
    if adj_entries:
        existing_reversals = set(
            db.scalars(
                select(DebtLedgerEntry.source_id).where(
                    DebtLedgerEntry.source_type == "ORDER_RECONCILE",
                    DebtLedgerEntry.source_code == clean_new[:50],
                    DebtLedgerEntry.entry_type == "REVERSAL",
                    DebtLedgerEntry.source_id.is_not(None),
                )
            ).all()
        )
        now = datetime.utcnow()
        for adj in adj_entries:
            if adj.id in existing_reversals:
                continue
            db.add(
                DebtLedgerEntry(
                    party_type=adj.party_type,
                    party_id=adj.party_id,
                    entry_type="REVERSAL",
                    amount=-float(adj.amount or 0.0),
                    source_type="ORDER_RECONCILE",
                    source_id=adj.id,
                    source_code=clean_new[:50],
                    document_date=adj.document_date or now,
                    note=f"Hoàn tác chênh lệch giá khớp đơn DMS {clean_new}"[:255],
                    created_by=actor,
                    created_at=now,
                )
            )
            reversed_count += 1

    db.commit()
    rev_msg = " Đã đảo bút toán điều chỉnh công nợ NVGH." if reversed_count > 0 else ""
    return {"message": f"Đã hoàn tác khớp đơn giao cho đơn {clean_new}.{rev_msg}"}


class PartialDeliveryLineInput(BaseModel):
    product_code: str = Field(min_length=1, max_length=120)
    return_sale_qty: float = Field(default=0.0, ge=0.0)
    return_promo_qty: float = Field(default=0.0, ge=0.0)
    delivered_discount_amount: float | None = Field(default=None, ge=0.0)


class ConfirmPartialDeliveryRequest(BaseModel):
    lines: list[PartialDeliveryLineInput] = Field(min_length=1)
    note: str | None = Field(default=None, max_length=500)


@router.get("/vinamilk-orders/{order_number}/partial-delivery-context")
def get_partial_delivery_context(
    order_number: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lấy danh sách sản phẩm của đơn hàng để Thủ kho/Kế toán nhập SL hàng trả về kho và chốt đơn thực giao ngay trong ngày."""
    clean_num = (order_number or "").strip()
    if not clean_num:
        raise HTTPException(status_code=400, detail="Số đơn hàng không hợp lệ.")
    _ensure_snapshot_order_in_scope(db, clean_num, current_user)

    snaps = list(
        db.scalars(
            select(VinamilkOrderSnapshot)
            .where(func.upper(func.trim(VinamilkOrderSnapshot.order_number)) == clean_num.upper())
            .order_by(VinamilkOrderSnapshot.id.asc())
        ).all()
    )
    if not snaps:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy đơn hàng {clean_num}.")

    block_reason = _get_order_replacement_block_reason(db, clean_num)
    existing_split = db.scalar(
        select(VinamilkOrderReplacement.new_order_number)
        .where(
            VinamilkOrderReplacement.replacement_type.in_(("SPLIT", "MERGE", "PARTIAL_RETURN")),
            func.upper(VinamilkOrderReplacement.replaced_order_number).like(f"%{clean_num.upper()}%"),
        )
        .limit(1)
    )
    if existing_split:
        block_reason = f"Đơn {clean_num} đã được tách/thay thế trước đó ({existing_split})."

    # Gom theo mã sản phẩm để Thủ kho nhập gọn 1 dòng / SKU
    by_sku: dict[str, dict[str, Any]] = {}
    for s in snaps:
        sku = (s.product_code or "").strip().upper()
        if not sku:
            continue
        raw = s.raw_payload if isinstance(s.raw_payload, dict) else {}
        sale_q = _float_from_payload(raw, ("Số lượng", "quantity", "qty"))
        promo_q = _float_from_payload(raw, ("Số lượng KM", "promotionQuantity", "freeQuantity"))
        disc_v = _float_from_payload(raw, ("Số tiền CK", "discountAmount"))
        net_v = _float_from_payload(raw, ("Thành tiền",))
        gross_v = _float_from_payload(raw, ("Giá trị", "amount", "totalValue"))
        price_v = _float_from_payload(raw, ("Giá bán", "unitPrice", "price"))
        if gross_v <= 0:
            gross_v = round(net_v + disc_v, 2) if net_v > 0 else round(sale_q * price_v, 2)
        if net_v <= 0 and gross_v > 0:
            net_v = max(0.0, round(gross_v - disc_v, 2))
        unit_name = str(raw.get("ĐVT") or raw.get("unit") or "").strip() or "ĐV"

        entry = by_sku.get(sku)
        if entry is None:
            entry = {
                "product_code": sku,
                "product_name": (s.product_name or str(raw.get("Sản phẩm") or "")).strip(),
                "unit_name": unit_name,
                "sale_qty": 0.0,
                "promo_qty": 0.0,
                "gross_amount": 0.0,
                "discount_amount": 0.0,
                "net_amount": 0.0,
                "unit_price": 0.0,
            }
            by_sku[sku] = entry
        entry["sale_qty"] = round(entry["sale_qty"] + sale_q, 4)
        entry["promo_qty"] = round(entry["promo_qty"] + promo_q, 4)
        entry["gross_amount"] = round(entry["gross_amount"] + gross_v, 2)
        entry["discount_amount"] = round(entry["discount_amount"] + disc_v, 2)
        entry["net_amount"] = round(entry["net_amount"] + net_v, 2)

    # Lấy quy cách boxes_per_carton và ĐVT từ bảng distributor_products (Single Source of Truth)
    sku_keys = list(by_sku.keys())
    dp_by_code: dict[str, DistributorProduct] = {}
    if sku_keys:
        dp_rows = db.scalars(
            select(DistributorProduct).where(
                func.upper(func.trim(DistributorProduct.distributor_sku)).in_(sku_keys)
            )
        ).all()
        for dp in dp_rows:
            code_key = (dp.distributor_sku or "").strip().upper()
            if code_key and code_key not in dp_by_code:
                dp_by_code[code_key] = dp

    lines_out = []
    for entry in by_sku.values():
        entry["unit_price"] = (
            round(entry["gross_amount"] / entry["sale_qty"], 4) if entry["sale_qty"] > 0 else 0.0
        )
        dp = dp_by_code.get(entry["product_code"])
        bpc = int(dp.boxes_per_carton or 1) if dp and dp.boxes_per_carton else 1
        entry["boxes_per_carton"] = bpc if bpc > 1 else 1
        if (not entry["unit_name"] or entry["unit_name"] == "ĐV") and dp and dp.unit:
            entry["unit_name"] = dp.unit.strip()
        lines_out.append(entry)

    first = snaps[0]
    return {
        "eligible": block_reason is None,
        "reason": block_reason,
        "order_number": first.order_number,
        "order_date": first.order_created_date.isoformat() if first.order_created_date else None,
        "customer_code": first.customer_code or "",
        "customer_name": first.customer_name or "",
        "total_sale_qty": round(sum(x["sale_qty"] for x in lines_out), 4),
        "total_promo_qty": round(sum(x["promo_qty"] for x in lines_out), 4),
        "total_gross_amount": round(sum(x["gross_amount"] for x in lines_out), 2),
        "total_discount_amount": round(sum(x["discount_amount"] for x in lines_out), 2),
        "total_net_amount": round(sum(x["net_amount"] for x in lines_out), 2),
        "lines": lines_out,
    }


@router.post("/vinamilk-orders/{order_number}/confirm-partial-delivery")
def confirm_partial_delivery_settle(
    order_number: str,
    payload: ConfirmPartialDeliveryRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Chốt giao 1 phần bằng cách nhập SL hàng trả về kho (Thủ kho) + điều chỉnh CK thực tế (Kế toán).

    Tự động:
    1. Cắt ra đơn thực giao (DELIVERED) để xuất HĐĐT ngay trong Ngày 1 (và dùng để khớp đơn DMS ở Ngày 2).
    2. Loại đơn gốc khỏi danh sách xuất HĐĐT (qua VinamilkOrderReplacement loại SPLIT).
    3. Tạo phiếu yêu cầu trả hàng về kho (PENDING_WAREHOUSE) cho phần hàng trả (nếu đơn đã xuất kho qua DeliveryRequest).
    """
    actor = getattr(current_user, "username", None) or "system"
    ctx = get_partial_delivery_context(order_number=order_number, db=db, current_user=current_user)
    if not ctx["eligible"]:
        raise HTTPException(status_code=400, detail=ctx["reason"] or "Đơn hàng không đủ điều kiện chốt giao 1 phần.")

    clean_num = ctx["order_number"]
    snaps = list(
        db.scalars(
            select(VinamilkOrderSnapshot)
            .where(func.upper(func.trim(VinamilkOrderSnapshot.order_number)) == clean_num.upper())
            .order_by(VinamilkOrderSnapshot.id.asc())
        ).all()
    )
    snap_template_by_sku: dict[str, VinamilkOrderSnapshot] = {}
    for s in snaps:
        sku = (s.product_code or "").strip().upper()
        if sku and sku not in snap_template_by_sku:
            snap_template_by_sku[sku] = s

    input_by_sku = {ln.product_code.strip().upper(): ln for ln in payload.lines}
    delivered_rows_data: list[dict[str, Any]] = []
    return_rows_data: list[dict[str, Any]] = []
    total_delivered_qty = 0.0
    total_return_qty = 0.0
    total_delivered_net = 0.0

    for orig in ctx["lines"]:
        sku = orig["product_code"]
        inp = input_by_sku.get(sku)
        ret_sale = round(float(inp.return_sale_qty if inp else 0.0), 4)
        ret_promo = round(float(inp.return_promo_qty if inp else 0.0), 4)
        if ret_sale > orig["sale_qty"] + 1e-4:
            raise HTTPException(
                status_code=400,
                detail=f"SKU {sku}: SL trả bán ({ret_sale:g}) vượt quá SL đã xuất ({orig['sale_qty']:g}).",
            )
        if ret_promo > orig["promo_qty"] + 1e-4:
            raise HTTPException(
                status_code=400,
                detail=f"SKU {sku}: SL trả KM ({ret_promo:g}) vượt quá SL KM đã xuất ({orig['promo_qty']:g}).",
            )

        deliv_sale = max(0.0, round(orig["sale_qty"] - ret_sale, 4))
        deliv_promo = max(0.0, round(orig["promo_qty"] - ret_promo, 4))
        total_delivered_qty += deliv_sale + deliv_promo
        total_return_qty += ret_sale + ret_promo

        if deliv_sale > 0 or deliv_promo > 0:
            deliv_gross = round(orig["unit_price"] * deliv_sale, 2)
            if inp is not None and inp.delivered_discount_amount is not None:
                deliv_disc = round(float(inp.delivered_discount_amount), 2)
            elif orig["sale_qty"] > 0:
                deliv_disc = round(orig["discount_amount"] * (deliv_sale / orig["sale_qty"]), 2)
            else:
                deliv_disc = 0.0
            deliv_net = max(0.0, round(deliv_gross - deliv_disc, 2))
            total_delivered_net += deliv_net
            delivered_rows_data.append({
                "sku": sku,
                "orig": orig,
                "deliv_sale": deliv_sale,
                "deliv_promo": deliv_promo,
                "deliv_gross": deliv_gross,
                "deliv_disc": deliv_disc,
                "deliv_net": deliv_net,
            })

        if ret_sale > 0 or ret_promo > 0:
            return_rows_data.append({
                "sku": sku,
                "orig": orig,
                "ret_sale": ret_sale,
                "ret_promo": ret_promo,
                "ret_total_qty": round(ret_sale + ret_promo, 4),
            })

    if total_return_qty <= 1e-4:
        raise HTTPException(status_code=400, detail="Vui lòng nhập số lượng hàng trả về kho (> 0).")

    is_full_return = total_delivered_qty <= 1e-4

    # Nhánh TRẢ TOÀN BỘ ĐƠN (100%): hủy đơn con (không tạo đơn thực giao, không xuất HĐĐT),
    # giữ nguyên các đơn NCC khác nếu nằm trong DO tổng, và tự sinh phiếu trả kho PENDING_WAREHOUSE.
    if is_full_return:
        reason_note = (payload.note or "").strip() or "Khách trả toàn bộ / hủy giao đơn hàng"
        for snap in snaps:
            snap.returned = True
            snap.status = "Đã hủy"
            snap.processing_status = "Đã Hủy"

        orig_dos = list(
            db.scalars(
                select(DeliveryOrder)
                .join(DeliveryOrderSource, DeliveryOrderSource.delivery_order_id == DeliveryOrder.id)
                .where(func.upper(func.trim(DeliveryOrderSource.order_number)) == clean_num.upper())
            ).all()
        )
        affected_do_code: str | None = None
        for orig_do in orig_dos:
            affected_do_code = affected_do_code or orig_do.code
            src_count = db.scalar(
                select(func.count(DeliveryOrderSource.id)).where(
                    DeliveryOrderSource.delivery_order_id == orig_do.id
                )
            ) or 0
            if src_count <= 1:
                if orig_do.status in ("DRAFT", "ASSIGNED", "IN_TRANSIT"):
                    orig_do.status = "FAILED"
                    orig_do.fail_reason = reason_note[:255]
            else:
                # DO tổng gồm nhiều đơn (nhiều NCC): chỉ ghi chú hủy riêng đơn con này, không làm hỏng DO tổng
                tag = f"Trả toàn bộ đơn {clean_num}: {reason_note}"
                orig_do.note = f"{orig_do.note} | {tag}" if orig_do.note else tag

        return_code: str | None = None
        old_dro = db.scalar(
            select(DeliveryRequestOrder)
            .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
            .where(
                func.upper(func.trim(DeliveryRequestOrder.order_number)) == clean_num.upper(),
                DeliveryRequest.status == "COMPLETED",
            )
            .order_by(DeliveryRequestOrder.id.desc())
            .limit(1)
        )
        return_amount_total = max(0.0, round(ctx["total_net_amount"], 2))
        if old_dro is not None:
            old_dro.delivery_status = "FAILED"
            if old_dro.employee_id:
                from app.core.quantity import split_carton_qty
                from app.crud.debt_ledger import create_delivery_return

                all_prods = db.scalars(select(DistributorProduct).order_by(DistributorProduct.id.asc())).all()
                prod_lookup: dict[str, DistributorProduct] = {}
                for p in all_prods:
                    if p.distributor_sku:
                        prod_lookup.setdefault(p.distributor_sku.strip().upper(), p)

                ret_items_payload = []
                for r in return_rows_data:
                    p_obj = prod_lookup.get(r["sku"])
                    if not p_obj:
                        continue
                    rq_int = int(round(r["ret_total_qty"]))
                    if rq_int <= 0:
                        continue
                    cartons, loose_boxes = split_carton_qty(rq_int, p_obj.boxes_per_carton)
                    line_ret_amt = round(r["orig"]["net_amount"], 2) if r["orig"].get("net_amount") is not None else round(r["orig"]["unit_price"] * r["ret_sale"], 2)
                    ret_items_payload.append({
                        "product_id": p_obj.id,
                        "quantity": rq_int,
                        "cartons": cartons,
                        "loose_boxes": loose_boxes,
                        "unit_price": r["orig"]["unit_price"],
                        "amount": line_ret_amt,
                        "reason": f"Trả toàn bộ đơn {clean_num}: {reason_note}",
                        "item_condition": "GOOD",
                    })

                if ret_items_payload:
                    try:
                        ret_obj = create_delivery_return(
                            db=db,
                            delivery_request_id=old_dro.delivery_request_id,
                            employee_id=old_dro.employee_id,
                            amount=return_amount_total,
                            order_id=old_dro.id,
                            items=ret_items_payload,
                            restore_stock=True,
                            note=f"Trả toàn bộ đơn {clean_num} | {reason_note}",
                            created_by=actor,
                            auto_receive=False,
                            settlement_party_type="EMPLOYEE",
                            settlement_party_id=old_dro.employee_id,
                            return_type="STANDARD",
                            commit=False,
                        )
                        return_code = ret_obj.code
                    except ValueError as exc:
                        db.rollback()
                        raise HTTPException(status_code=400, detail=str(exc))

        db.commit()
        return {
            "mode": "FULL_RETURN",
            "source_order_number": clean_num,
            "delivered_order_number": None,
            "delivery_order_code": affected_do_code,
            "return_code": return_code,
            "delivered_qty": 0.0,
            "return_qty": round(total_return_qty, 4),
            "delivered_amount": 0.0,
            "return_amount": return_amount_total,
            "message": (
                f"Đã xác nhận trả toàn bộ đơn {clean_num} ({total_return_qty:g} ĐV · {return_amount_total:,.0f}đ, không xuất HĐĐT)"
                + (f" và tạo phiếu trả kho {return_code} chờ Thủ kho kiểm nhận" if return_code else "")
                + "."
            ),
        }

    # 1. Sinh mã đơn thực giao duy nhất (VD: DH001-TT1)
    suffix_idx = 1
    while True:
        child_num = f"{clean_num}-TT{suffix_idx}"
        exists = db.scalar(
            select(VinamilkOrderSnapshot.id).where(VinamilkOrderSnapshot.order_number == child_num).limit(1)
        )
        if exists is None:
            break
        suffix_idx += 1

    # 2. Tạo VinamilkOrderSnapshot cho đơn thực giao (child_num)
    first_snap = snaps[0]
    for row_idx, row in enumerate(delivered_rows_data, start=1):
        tmpl = snap_template_by_sku.get(row["sku"], first_snap)
        new_payload = dict(tmpl.raw_payload) if isinstance(tmpl.raw_payload, dict) else {}
        new_payload["Số đơn hàng"] = child_num
        new_payload["orderNumber"] = child_num
        new_payload["Số lượng"] = _format_qty_value(row["deliv_sale"])
        new_payload["quantity"] = _format_qty_value(row["deliv_sale"])
        new_payload["Số lượng KM"] = _format_qty_value(row["deliv_promo"])
        new_payload["promotionQuantity"] = _format_qty_value(row["deliv_promo"])
        new_payload["Giá trị"] = row["deliv_gross"]
        new_payload["Số tiền CK"] = row["deliv_disc"]
        new_payload["discountAmount"] = row["deliv_disc"]
        new_payload["Thành tiền"] = row["deliv_net"]
        new_payload["amount"] = row["deliv_net"]
        new_payload["_partial_delivery_from"] = clean_num

        db.add(
            VinamilkOrderSnapshot(
                remote_key=hashlib.sha256(
                    f"PARTIAL_DELIV|{child_num}|{row['sku']}|{row_idx}".encode()
                ).hexdigest(),
                order_number=child_num,
                original_order_number=clean_num,
                order_created_date=tmpl.order_created_date,
                delivery_date=tmpl.delivery_date or date.today(),
                customer_code=tmpl.customer_code,
                customer_name=tmpl.customer_name,
                product_code=tmpl.product_code,
                product_name=tmpl.product_name,
                status="Đã giao",
                processing_status="Đã duyệt đơn",
                distributor_code=tmpl.distributor_code,
                sync_source=tmpl.sync_source,
                synced_from=tmpl.synced_from or date.today(),
                synced_to=tmpl.synced_to or date.today(),
                performed_by=actor,
                is_synthetic=True,
                raw_payload=new_payload,
            )
        )

    # 3. Lưu liên kết SPLIT -> đơn gốc (100T) tự động bị loại khỏi HĐĐT & hàng đợi xuất kho
    db.add(
        VinamilkOrderReplacement(
            new_order_number=child_num,
            replaced_order_number=clean_num,
            replacement_type="SPLIT",
            performed_by=actor,
        )
    )

    # 4. Cập nhật DO gốc sang PARTIAL_DELIVERED và tạo DO DELIVERED cho đơn thực giao để xuất HĐĐT ngay Ngày 1
    orig_dos = list(
        db.scalars(
            select(DeliveryOrder)
            .join(DeliveryOrderSource, DeliveryOrderSource.delivery_order_id == DeliveryOrder.id)
            .where(func.upper(func.trim(DeliveryOrderSource.order_number)) == clean_num.upper())
        ).all()
    )
    ref_do = orig_dos[0] if orig_dos else None
    for orig_do in orig_dos:
        if orig_do.status in ("DRAFT", "ASSIGNED", "IN_TRANSIT"):
            orig_do.status = "PARTIAL_DELIVERED"

    settled_dist_id = ref_do.distributor_id if ref_do else None
    if settled_dist_id is None and first_snap.distributor_code:
        from app.models.multi_tenant_invoice import Distributor
        settled_dist_id = db.scalar(
            select(Distributor.id).where(
                func.upper(func.trim(Distributor.code)) == first_snap.distributor_code.strip().upper()
            )
        )
    if settled_dist_id is None:
        settled_dist_id = getattr(current_user, "distributor_id", None)

    do_code = f"DO-TT-{datetime.utcnow().strftime('%y%m%d%H%M%S')}"
    settled_do = DeliveryOrder(
        code=do_code,
        distributor_id=settled_dist_id,
        is_master=False,
        store_id=ref_do.store_id if ref_do else None,
        customer_code=first_snap.customer_code,
        customer_name=first_snap.customer_name,
        customer_address=ref_do.customer_address if ref_do else None,
        employee_id=ref_do.employee_id if ref_do else None,
        employee_code=ref_do.employee_code if ref_do else None,
        employee_name=ref_do.employee_name if ref_do else None,
        sales_employee_id=ref_do.sales_employee_id if ref_do else None,
        sales_employee_code=ref_do.sales_employee_code if ref_do else None,
        sales_employee_name=ref_do.sales_employee_name if ref_do else None,
        delivery_request_id=ref_do.delivery_request_id if ref_do else None,
        status="DELIVERED",
        variance_type="NORMAL",
        approval_status="APPROVED",
        total_amount=round(total_delivered_net, 2),
        total_qty=int(round(total_delivered_qty)),
        order_count=1,
        planned_date=first_snap.delivery_date or (datetime.utcnow() + timedelta(hours=7)).date(),
        delivered_at=datetime.utcnow(),
        note=f"Đơn thực giao cắt từ {clean_num}" + (f" | {payload.note.strip()}" if (payload.note and payload.note.strip()) else ""),
        created_by=actor,
    )
    db.add(settled_do)
    db.flush()
    db.add(
        DeliveryOrderSource(
            delivery_order_id=settled_do.id,
            order_number=child_num,
            order_date=first_snap.order_created_date,
            customer_code=first_snap.customer_code,
            customer_name=first_snap.customer_name,
            amount=round(total_delivered_net, 2),
            total_qty=int(round(total_delivered_qty)),
        )
    )

    from app.models.inventory import DeliveryOrderItem

    all_prods = db.scalars(select(DistributorProduct).order_by(DistributorProduct.id.asc())).all()
    prod_lookup: dict[str, DistributorProduct] = {}
    for p in all_prods:
        if p.distributor_sku:
            prod_lookup.setdefault(p.distributor_sku.strip().upper(), p)

    for row in delivered_rows_data:
        p_obj = prod_lookup.get(row["sku"])
        bpc_val = int(row["orig"].get("boxes_per_carton") or 1)
        if bpc_val <= 1 and p_obj and p_obj.boxes_per_carton and p_obj.boxes_per_carton > 1:
            bpc_val = int(p_obj.boxes_per_carton)
        sale_int = int(round(row["deliv_sale"]))
        promo_int = int(round(row["deliv_promo"]))
        db.add(
            DeliveryOrderItem(
                delivery_order_id=settled_do.id,
                product_id=p_obj.id if p_obj else None,
                sku=row["sku"],
                product_name=row["orig"].get("product_name") or (p_obj.name if p_obj else row["sku"]),
                quantity=sale_int + promo_int,
                sale_qty=sale_int,
                promo_qty=promo_int,
                boxes_per_carton=max(1, bpc_val),
                unit_price=float(row["orig"].get("unit_price") or 0),
                discount_amount=float(row["deliv_disc"]),
                amount=float(row["deliv_net"]),
                source_order_number=child_num,
            )
        )

    # 5. Nếu đơn gốc có DeliveryRequestOrder đã xuất kho -> tạo phiếu trả hàng về kho (PENDING_WAREHOUSE) cho phần hàng trả
    return_code: str | None = None
    old_dro = db.scalar(
        select(DeliveryRequestOrder)
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
        .where(
            func.upper(func.trim(DeliveryRequestOrder.order_number)) == clean_num.upper(),
            DeliveryRequest.status == "COMPLETED",
        )
        .order_by(DeliveryRequestOrder.id.desc())
        .limit(1)
    )
    return_amount_total = max(0.0, round(ctx["total_net_amount"] - total_delivered_net, 2))
    if old_dro is not None:
        old_dro.delivery_status = "PARTIAL_DELIVERED"
        if old_dro.employee_id:
            from app.core.quantity import split_carton_qty
            from app.crud.debt_ledger import create_delivery_return

            ret_items_payload = []
            for r in return_rows_data:
                p_obj = prod_lookup.get(r["sku"])
                if not p_obj:
                    continue
                rq_int = int(round(r["ret_total_qty"]))
                if rq_int <= 0:
                    continue
                cartons, loose_boxes = split_carton_qty(rq_int, p_obj.boxes_per_carton)
                line_ret_amt = round(r["orig"]["unit_price"] * r["ret_sale"], 2)
                ret_items_payload.append({
                    "product_id": p_obj.id,
                    "quantity": rq_int,
                    "cartons": cartons,
                    "loose_boxes": loose_boxes,
                    "unit_price": r["orig"]["unit_price"],
                    "amount": line_ret_amt,
                    "reason": f"Giao 1 phần từ {clean_num} -> đơn thực giao {child_num}",
                    "item_condition": "GOOD",
                })

            if ret_items_payload:
                try:
                    ret_obj = create_delivery_return(
                        db=db,
                        delivery_request_id=old_dro.delivery_request_id,
                        employee_id=old_dro.employee_id,
                        amount=return_amount_total,
                        order_id=old_dro.id,
                        items=ret_items_payload,
                        restore_stock=True,
                        note=f"Trả kho giao 1 phần từ {clean_num} (đơn thực giao {child_num})"
                        + (f" | {payload.note.strip()}" if (payload.note and payload.note.strip()) else ""),
                        created_by=actor,
                        auto_receive=False,
                        settlement_party_type="EMPLOYEE",
                        settlement_party_id=old_dro.employee_id,
                        return_type="ORDER_REPLACEMENT",
                        replacement_order_number=child_num,
                        commit=False,
                    )
                    return_code = ret_obj.code
                except ValueError as exc:
                    db.rollback()
                    raise HTTPException(status_code=400, detail=str(exc))

    db.commit()
    return {
        "source_order_number": clean_num,
        "delivered_order_number": child_num,
        "delivery_order_code": do_code,
        "return_code": return_code,
        "delivered_qty": round(total_delivered_qty, 4),
        "return_qty": round(total_return_qty, 4),
        "delivered_amount": round(total_delivered_net, 2),
        "return_amount": return_amount_total,
        "message": (
            f"Đã chốt giao 1 phần đơn {clean_num} → tạo đơn thực giao {child_num} "
            f"({total_delivered_qty:g} ĐV · {total_delivered_net:,.0f}đ, sẵn sàng xuất HĐĐT)"
            + (f" và phiếu trả kho {return_code}" if return_code else "")
            + "."
        ),
    }


def _revert_partial_delivery_settle(
    db: Session,
    order_number: str,
    actor: str = "system",
) -> dict[str, Any]:
    """Hoàn tác chốt giao 1 phần (chỉ cho phép khi Thủ kho chưa nhận hàng hoàn và đơn con chưa khớp DMS / chưa xuất HĐĐT)."""
    clean_num = (order_number or "").strip()
    if not clean_num:
        raise HTTPException(status_code=400, detail="Số đơn hàng không hợp lệ.")
    _ensure_snapshot_order_in_scope(db, clean_num, current_user)

    # 1. Tìm bản ghi SPLIT hoặc PARTIAL_RETURN liên kết giữa đơn gốc và đơn thực giao/đơn thay thế
    rep = db.scalar(
        select(VinamilkOrderReplacement).where(
            VinamilkOrderReplacement.replacement_type.in_(("SPLIT", "PARTIAL_RETURN")),
            or_(
                func.upper(func.trim(VinamilkOrderReplacement.new_order_number)) == clean_num.upper(),
                func.upper(func.trim(VinamilkOrderReplacement.replaced_order_number)) == clean_num.upper(),
            ),
        ).limit(1)
    )
    if rep is None:
        raise HTTPException(
            status_code=404,
            detail=f"Không tìm thấy dữ liệu chốt giao 1 phần / thay thế cho đơn {clean_num}.",
        )

    rep_type_upper = (rep.replacement_type or "").strip().upper()
    source_num = (rep.replaced_order_number or "").strip()

    # Nếu là PARTIAL_RETURN, lấy toàn bộ các đơn mới cùng thay thế cho đơn gốc source_num
    if rep_type_upper == "PARTIAL_RETURN" and source_num:
        related_reps = list(
            db.scalars(
                select(VinamilkOrderReplacement).where(
                    VinamilkOrderReplacement.replacement_type == "PARTIAL_RETURN",
                    func.upper(func.trim(VinamilkOrderReplacement.replaced_order_number)) == source_num.upper(),
                )
            ).all()
        )
    else:
        related_reps = [rep]

    child_nums = [r.new_order_number.strip() for r in related_reps if r.new_order_number and r.new_order_number.strip()]
    child_num = child_nums[0] if child_nums else rep.new_order_number.strip()
    child_nums_upper = [c.upper() for c in child_nums]

    # 2. Chặn nếu đơn thực giao con đã được khớp đơn DMS đánh lại (RECONCILE_REPLACED)
    for c_num in child_nums:
        reconciled_by = db.scalar(
            select(VinamilkOrderReplacement.new_order_number)
            .where(
                VinamilkOrderReplacement.replacement_type == "RECONCILE_REPLACED",
                func.upper(VinamilkOrderReplacement.replaced_order_number).like(f"%{c_num.upper()}%"),
            )
            .limit(1)
        )
        if reconciled_by:
            raise HTTPException(
                status_code=409,
                detail=f"Đơn thực giao {c_num} đã khớp với đơn DMS {reconciled_by}. Vui lòng hoàn tác khớp đơn DMS trước.",
            )

    # 3. Kiểm tra & hủy phiếu trả kho (DeliveryReturn) gắn với đơn thực giao / các đơn thay thế
    from app.models.finance import DeliveryReturn
    from app.models.inventory import DeliveryOrderItem

    candidate_returns = list(
        db.scalars(
            select(DeliveryReturn).where(
                DeliveryReturn.replacement_order_number.is_not(None),
            )
        ).all()
    )
    linked_returns = []
    for ret in candidate_returns:
        parts_upper = {
            p.strip().upper()
            for p in (ret.replacement_order_number or "").split(",")
            if p.strip()
        }
        if parts_upper & set(child_nums_upper):
            linked_returns.append(ret)

    cancelled_return_codes: list[str] = []
    for ret in linked_returns:
        if ret.status in ("WAREHOUSE_RECEIVED", "APPROVED"):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Thủ kho đã xác nhận nhận hàng hoàn (phiếu {ret.code}), "
                    "không thể hoàn tác chốt giao 1 phần để tránh lệch tồn kho và công nợ."
                ),
            )
        if ret.status == "PENDING_WAREHOUSE":
            ret.status = "CANCELLED"
            ret.rejected_by = actor
            tag = f"Hủy do hoàn tác chốt giao 1 phần đơn {source_num}"
            ret.note = f"{ret.note} | {tag}" if ret.note else tag
            cancelled_return_codes.append(ret.code)

    # 4. Xóa DO thực giao (DO-TT-...) cùng các dòng nguồn và dòng hàng của nó
    settled_dos = list(
        db.scalars(
            select(DeliveryOrder)
            .join(DeliveryOrderSource, DeliveryOrderSource.delivery_order_id == DeliveryOrder.id)
            .where(
                func.upper(func.trim(DeliveryOrderSource.order_number)).in_(child_nums_upper),
                DeliveryOrder.code.like("DO-TT-%"),
            )
        ).all()
    )
    deleted_do_codes: list[str] = []
    for s_do in settled_dos:
        deleted_do_codes.append(s_do.code)
        db.execute(delete(DeliveryOrderItem).where(DeliveryOrderItem.delivery_order_id == s_do.id))
        db.execute(delete(DeliveryOrderSource).where(DeliveryOrderSource.delivery_order_id == s_do.id))
        db.delete(s_do)

    # 5. Xóa liên kết SPLIT/PARTIAL_RETURN; chỉ xóa snapshot đơn con nếu là đơn cắt tổng hợp (SPLIT + is_synthetic)
    for r in related_reps:
        db.delete(r)
    deleted_synthetic: list[str] = []
    if rep_type_upper == "SPLIT":
        res_del = db.execute(
            delete(VinamilkOrderSnapshot).where(
                func.upper(func.trim(VinamilkOrderSnapshot.order_number)).in_(child_nums_upper),
                VinamilkOrderSnapshot.is_synthetic.is_(True),
            )
        )
        if res_del.rowcount:
            deleted_synthetic.extend(child_nums)
    elif rep_type_upper == "PARTIAL_RETURN":
        # Reset processing_status trên snapshot các đơn mới và đơn cũ
        for s in db.scalars(
            select(VinamilkOrderSnapshot).where(
                func.upper(func.trim(VinamilkOrderSnapshot.order_number)).in_(child_nums_upper)
            )
        ).all():
            if s.processing_status in ("Đã giao", "Đã giao (TT)"):
                s.processing_status = None
        if source_num:
            for s in db.scalars(
                select(VinamilkOrderSnapshot).where(
                    func.upper(func.trim(VinamilkOrderSnapshot.order_number)) == source_num.upper()
                )
            ).all():
                if s.processing_status in ("Giao 1 phần/ Đã hủy", "Giao 1 phần"):
                    s.processing_status = None

    # 6. Khôi phục DO gốc & DeliveryRequestOrder gốc từ PARTIAL_DELIVERED về IN_TRANSIT
    orig_dos = list(
        db.scalars(
            select(DeliveryOrder)
            .join(DeliveryOrderSource, DeliveryOrderSource.delivery_order_id == DeliveryOrder.id)
            .where(func.upper(func.trim(DeliveryOrderSource.order_number)) == source_num.upper())
        ).all()
    )
    for orig_do in orig_dos:
        if orig_do.status == "PARTIAL_DELIVERED":
            orig_do.status = "IN_TRANSIT" if orig_do.delivery_request_id else "ASSIGNED"

    orig_dros = list(
        db.scalars(
            select(DeliveryRequestOrder).where(
                func.upper(func.trim(DeliveryRequestOrder.order_number)) == source_num.upper(),
                DeliveryRequestOrder.delivery_status == "PARTIAL_DELIVERED",
            )
        ).all()
    )
    for dro in orig_dros:
        dro.delivery_status = "IN_TRANSIT"

    db.commit()
    child_label = ", ".join(child_nums)
    return {
        "reverted_orders": child_nums,
        "deleted_synthetic_orders": deleted_synthetic,
        "restored_orders": [source_num],
        "deleted_do_codes": deleted_do_codes,
        "cancelled_return_codes": cancelled_return_codes,
        "message": (
            f"Đã hoàn tác chốt giao 1 phần đơn {source_num} "
            + (f"(xóa đơn cắt {child_label}" if deleted_synthetic else f"(gỡ liên kết đơn thay thế {child_label}")
            + (f", hủy phiếu trả kho {', '.join(cancelled_return_codes)}" if cancelled_return_codes else "")
            + "). Anh có thể chốt lại số lượng hoặc gán đơn thay thế mới."
        ),
    }


@router.post("/vinamilk-orders/{order_number}/revert-partial-delivery")
def revert_partial_delivery_settle(
    order_number: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_snapshot_order_in_scope(db, order_number, current_user)
    actor = getattr(current_user, "username", None) or "system"
    return _revert_partial_delivery_settle(db=db, order_number=order_number, actor=actor)


@router.post("/vinamilk-orders/split", dependencies=[Depends(require_permission("sales.orders.update", "Tách đơn hàng"))])
def split_vinamilk_order(
    payload: SplitOrderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_snapshot_order_in_scope(db, payload.source_order_number, current_user)
    actor_label = getattr(current_user, "username", None)
    emp_id = getattr(current_user, "employee_id", None)
    if emp_id:
        emp_obj = db.get(Employee, emp_id)
        if emp_obj:
            emp_name = getattr(emp_obj, "name", None) or getattr(emp_obj, "full_name", None) or ""
            actor_label = f"{emp_obj.code} - {emp_name}".strip(" -") or actor_label
    return _split_vinamilk_order(
        db,
        payload,
        performed_by=actor_label,
        is_admin=_is_admin_user(current_user),
    )


class VarianceReturnLine(BaseModel):
    snapshot_id: int
    quantity: float = Field(default=0, ge=0)
    promo_quantity: float = Field(default=0, ge=0)


class FullOrderVarianceRequest(BaseModel):
    source_order_number: str = Field(min_length=1, max_length=120)
    mode: str = Field(description="RETURN_POSITIVE | RETURN_NEGATIVE")
    staff_code: str | None = Field(default=None, max_length=60)
    staff_name: str | None = Field(default=None, max_length=255)
    customer_code: str | None = Field(default=None, max_length=120)
    customer_name: str | None = Field(default=None, max_length=255)
    customer_address: str | None = Field(default=None, max_length=500)
    cod_collected_on_source: bool = Field(
        default=True,
        description="True = đã thu tiền ở đơn gốc (DO giao bù COD = 0đ); False = thu hộ khi giao bù",
    )
    exclude_from_einvoice: bool = Field(
        default=True,
        description="True = không xuất trùng HĐĐT (mặc định chuẩn NĐ 123 khi đơn gốc/002-Dương Số đã xuất HĐĐT); False = cho phép xuất HĐĐT",
    )
    note: str | None = Field(default=None, max_length=500)
    lines: list[VarianceReturnLine] | None = Field(
        default=None,
        description="Trả Âm kho một phần: chỉ trả các dòng/SL được liệt kê (chỉ áp dụng khi nguồn là Đơn Âm_Dương). Bỏ trống = trả toàn bộ phần còn treo.",
    )


class ReverseVarianceRequest(BaseModel):
    variance_order_number: str = Field(min_length=1, max_length=120)
    reason: str | None = Field(default=None, max_length=300)


def _next_unique_snapshot_order_number(db: Session, base_code: str, used: set[str] | None = None) -> str:
    used_set = used if used is not None else set()
    candidate = base_code
    suffix = 1
    while candidate in used_set or db.scalar(
        select(VinamilkOrderSnapshot.id).where(VinamilkOrderSnapshot.order_number == candidate).limit(1)
    ) is not None:
        suffix += 1
        candidate = f"{base_code}-{suffix:02d}"
    used_set.add(candidate)
    return candidate


def _variance_row_qty(raw: dict[str, Any]) -> tuple[float, float]:
    vq = float(
        raw.get("_variance_qty")
        if raw.get("_variance_qty") is not None
        else _float_from_payload(raw, ("Lượng Âm_Dương", "Số lượng", "quantity", "qty"))
    )
    vp = float(
        raw.get("_variance_promo_qty")
        if raw.get("_variance_promo_qty") is not None
        else _float_from_payload(raw, ("Số lượng KM", "promotionQuantity"))
    )
    return vq, vp


def _negative_return_consumed(db: Session) -> dict[tuple[str, str], list[float]]:
    """SL Âm đã được trả bù (phiếu AD-TRA-... dương) theo (đơn nguồn, mã SP)."""
    pool: dict[tuple[str, str], list[float]] = {}
    rows = db.scalars(
        select(VinamilkOrderSnapshot).where(
            VinamilkOrderSnapshot.order_number.like("AD-TRA-%"),
            VinamilkOrderSnapshot.status == "Đơn Âm_Dương",
        )
    ).all()
    for r in rows:
        raw = r.raw_payload if isinstance(r.raw_payload, dict) else {}
        vq, vp = _variance_row_qty(raw)
        key = ((r.original_order_number or "").strip().upper(), (r.product_code or "").strip().upper())
        acc = pool.setdefault(key, [0.0, 0.0])
        acc[0] += max(0.0, vq)
        acc[1] += max(0.0, vp)
    return pool


def _negative_rows_remaining(db: Session, rows: list[VinamilkOrderSnapshot]) -> dict[int, tuple[float, float]]:
    """SL Âm còn treo (số dương) của từng dòng sau khi trừ các lần trả bù trước."""
    pool = _negative_return_consumed(db)
    result: dict[int, tuple[float, float]] = {}
    for r in sorted(rows, key=lambda x: x.id):
        raw = r.raw_payload if isinstance(r.raw_payload, dict) else {}
        vq, vp = _variance_row_qty(raw)
        neg_q, neg_p = max(0.0, -vq), max(0.0, -vp)
        acc = pool.get(((r.order_number or "").strip().upper(), (r.product_code or "").strip().upper()))
        if acc:
            take_q = min(acc[0], neg_q)
            acc[0] -= take_q
            neg_q -= take_q
            take_p = min(acc[1], neg_p)
            acc[1] -= take_p
            neg_p -= take_p
        result[r.id] = (round(neg_q, 4), round(neg_p, 4))
    return result


def _full_order_variance(
    db: Session,
    payload: FullOrderVarianceRequest,
    performed_by: str | None = None,
    is_admin: bool = True,
) -> dict[str, Any]:
    """Xử lý Trả Dương kho nguyên đơn (không xuất kho, -SL) hoặc Trả Âm kho nguyên đơn (xuất kho giao bù, +SL)."""
    source_order_number = (payload.source_order_number or "").strip()
    mode = (payload.mode or "").strip().upper()
    if not source_order_number:
        raise HTTPException(status_code=400, detail="Vui lòng chọn mã đơn hàng nguồn.")
    if mode not in ("RETURN_POSITIVE", "RETURN_NEGATIVE"):
        raise HTTPException(
            status_code=400,
            detail="Loại xử lý không hợp lệ. Chỉ hỗ trợ RETURN_POSITIVE (Trả Dương kho) hoặc RETURN_NEGATIVE (Trả Âm kho).",
        )

    source_rows = db.scalars(
        select(VinamilkOrderSnapshot)
        .where(VinamilkOrderSnapshot.order_number == source_order_number)
        .order_by(VinamilkOrderSnapshot.id.asc())
    ).all()
    if not source_rows:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy đơn hàng {source_order_number}.")

    first_row = source_rows[0]
    first_raw = first_row.raw_payload if isinstance(first_row.raw_payload, dict) else {}
    is_source_variance = (
        (first_row.status or "").strip() == "Đơn Âm_Dương"
        or (first_row.processing_status or "").strip() == "Đơn Âm_Dương"
        or bool(first_raw.get("_is_variance_order"))
    )

    if payload.lines is not None and not (mode == "RETURN_NEGATIVE" and is_source_variance):
        raise HTTPException(
            status_code=400,
            detail="Chỉ được trả Âm kho một phần khi đơn nguồn là Đơn Âm_Dương.",
        )

    staff_code = (payload.staff_code or "").strip()
    staff_name = (payload.staff_name or "").strip()
    if staff_code or staff_name:
        actor = f"{staff_code} - {staff_name}".strip(" -")
    elif mode == "RETURN_NEGATIVE" and is_source_variance and (first_row.performed_by or "").strip():
        actor = (first_row.performed_by or "").strip()
    else:
        actor = (performed_by or "").strip() or "Hệ thống"

    now = datetime.now(timezone.utc)
    note_text = (payload.note or "").strip()
    used_codes: set[str] = set()

    if mode == "RETURN_POSITIVE":
        if is_source_variance:
            raise HTTPException(
                status_code=400,
                detail=f"Đơn {source_order_number} đã là Đơn Âm_Dương, không thể thực hiện Trả Dương kho nguyên đơn.",
            )
        existing_rep = db.scalar(
            select(VinamilkOrderReplacement)
            .where(
                VinamilkOrderReplacement.replaced_order_number == source_order_number,
                VinamilkOrderReplacement.replacement_type.in_(("SPLIT", "MERGE")),
            )
            .limit(1)
        )
        if existing_rep is not None:
            raise HTTPException(
                status_code=400,
                detail=f"Đơn {source_order_number} đã được tách/gộp trước đó ({existing_rep.new_order_number}).",
            )
        try:
            from app.services.delivery_order_service import ensure_orders_not_dispatched_in_do
            ensure_orders_not_dispatched_in_do(db, [source_order_number], action_label="trả dương kho nguyên đơn")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        ad_order_num = _next_unique_snapshot_order_number(db, f"AD-{source_order_number}", used_codes)
        cust_code = f"AMDUONG-{staff_code}" if staff_code else "AMDUONG"
        cust_name = f"NVBH: {actor} — Trả Dương kho nguyên đơn"
        cust_addr = "Trả Dương kho nguyên đơn (Không xuất kho)"

        total_var_qty = 0.0
        total_var_amt = 0.0
        for s_row in source_rows:
            raw = s_row.raw_payload if isinstance(s_row.raw_payload, dict) else {}
            orig_qty = _float_from_payload(raw, ("Số lượng", "quantity", "qty"))
            orig_promo = _float_from_payload(raw, ("Số lượng KM", "promotionQuantity", "freeQuantity", "giftQuantity"))
            orig_val = _float_from_payload(raw, ("Giá trị", "totalValue", "total", "amount"))
            orig_disc = _float_from_payload(raw, ("Số tiền CK", "totalDiscount", "discountAmount"))
            orig_net = round(orig_val - orig_disc, 2)

            neg_q = round(-orig_qty, 4)
            neg_p = round(-orig_promo, 4)
            neg_val = round(-orig_val, 2)
            neg_disc = round(-orig_disc, 2)
            neg_net = round(-orig_net, 2)
            total_var_qty = round(total_var_qty + neg_q + neg_p, 4)
            total_var_amt = round(total_var_amt + neg_net, 2)

            base_raw = dict(raw)
            base_raw["Số đơn hàng"] = ad_order_num
            base_raw["orderNumber"] = ad_order_num
            base_raw["orderNo"] = ad_order_num
            base_raw["Mã KH"] = cust_code
            base_raw["customerCode"] = cust_code
            base_raw["shopCode"] = cust_code
            base_raw["Tên KH"] = cust_name
            base_raw["customerName"] = cust_name
            base_raw["shopName"] = cust_name
            base_raw["Địa chỉ"] = cust_addr
            base_raw["address"] = cust_addr
            base_raw["customerAddress"] = cust_addr
            base_raw["Số lượng"] = f"{neg_q:g}"
            base_raw["quantity"] = f"{neg_q:g}"
            base_raw["qty"] = f"{neg_q:g}"
            base_raw["Số lượng KM"] = f"{neg_p:g}"
            base_raw["promotionQuantity"] = f"{neg_p:g}"
            base_raw["Giá trị"] = f"{neg_val:g}"
            base_raw["totalValue"] = f"{neg_val:g}"
            base_raw["Số tiền CK"] = f"{neg_disc:g}"
            base_raw["totalDiscount"] = f"{neg_disc:g}"
            base_raw["orderStatus"] = "Đơn Âm_Dương"
            base_raw["status"] = "Đơn Âm_Dương"
            base_raw["_is_variance_order"] = True
            base_raw["_variance_mode"] = "RETURN_POSITIVE"
            base_raw["_variance_qty"] = neg_q
            base_raw["_variance_promo_qty"] = neg_p
            base_raw["_variance_amount"] = neg_net
            base_raw["Lượng Âm_Dương"] = neg_q
            base_raw["Người thực hiện"] = actor
            base_raw["performedBy"] = actor
            if note_text:
                base_raw["Ghi chú"] = note_text

            remote_key = hashlib.sha256(f"FULL_VAR_POS|{ad_order_num}|{s_row.id}".encode()).hexdigest()
            db.add(
                VinamilkOrderSnapshot(
                    remote_key=remote_key,
                    order_number=ad_order_num,
                    original_order_number=source_order_number,
                    customer_code=cust_code,
                    customer_name=cust_name,
                    product_code=s_row.product_code,
                    product_name=s_row.product_name,
                    status="Đơn Âm_Dương",
                    processing_status="Đơn Âm_Dương",
                    performed_by=actor,
                    distributor_code=s_row.distributor_code,
                    sync_source=s_row.sync_source,
                    is_synthetic=True,
                    warehouse_updated=s_row.warehouse_updated,
                    returned=s_row.returned,
                    order_created_date=s_row.order_created_date,
                    delivery_date=s_row.delivery_date,
                    synced_from=s_row.synced_from,
                    synced_to=s_row.synced_to,
                    synced_at=now,
                    raw_payload=base_raw,
                )
            )

        db.add(
            VinamilkOrderReplacement(
                new_order_number=ad_order_num,
                replaced_order_number=source_order_number,
                replacement_type="RETURN_POSITIVE" if payload.exclude_from_einvoice else "RETURN_POSITIVE_KEEP_INVOICE",
                performed_by=actor,
                updated_at=now,
            )
        )
        db.commit()
        try:
            from app.services.delivery_order_service import sync_dos_after_split_or_merge
            sync_dos_after_split_or_merge(
                db,
                old_order_numbers=[source_order_number],
                new_order_numbers=[],
                reason=f"Trả Dương kho nguyên đơn {source_order_number} -> {ad_order_num} (không xuất kho)",
                performed_by=actor,
                commit=True,
            )
        except Exception:
            db.rollback()

        return {
            "mode": mode,
            "source_order_number": source_order_number,
            "variance_order_number": ad_order_num,
            "delivery_order_number": None,
            "performed_by": actor,
            "total_variance_qty": total_var_qty,
            "total_variance_amount": total_var_amt,
        }

    # mode == "RETURN_NEGATIVE": Trả Âm kho nguyên đơn (xuất kho giao bù + ghi +SL vào Sổ Âm_Dương)
    existing_ret = db.scalar(
        select(VinamilkOrderReplacement)
        .where(
            VinamilkOrderReplacement.replaced_order_number == source_order_number,
            VinamilkOrderReplacement.replacement_type == "RETURN_NEGATIVE",
        )
        .limit(1)
    )
    if existing_ret is not None and not is_source_variance:
        raise HTTPException(
            status_code=400,
            detail=f"Đơn {source_order_number} đã được trả Âm kho nguyên đơn trước đó ({existing_ret.new_order_number}).",
        )

    remaining_by_row: dict[int, tuple[float, float]] = {}
    take_by_row: dict[int, tuple[float, float]] = {}
    if is_source_variance:
        remaining_by_row = _negative_rows_remaining(db, list(source_rows))
        if sum(q + p for q, p in remaining_by_row.values()) <= 1e-6:
            raise HTTPException(
                status_code=400,
                detail=f"Đơn {source_order_number} không còn số lượng Âm kho để xuất trả (đã trả đủ hoặc không âm).",
            )
        if payload.lines is None:
            take_by_row = dict(remaining_by_row)
        else:
            for ln in payload.lines:
                if ln.snapshot_id not in remaining_by_row:
                    raise HTTPException(status_code=400, detail=f"Dòng {ln.snapshot_id} không thuộc đơn {source_order_number}.")
                rem_q, rem_p = remaining_by_row[ln.snapshot_id]
                if ln.quantity > rem_q + 1e-6 or ln.promo_quantity > rem_p + 1e-6:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Số lượng trả vượt quá SL Âm còn treo (SL bán {rem_q:g}, SL KM {rem_p:g}) ở dòng {ln.snapshot_id}.",
                    )
                prev = take_by_row.get(ln.snapshot_id, (0.0, 0.0))
                take_by_row[ln.snapshot_id] = (
                    round(prev[0] + min(ln.quantity, rem_q), 4),
                    round(prev[1] + min(ln.promo_quantity, rem_p), 4),
                )
            if sum(q + p for q, p in take_by_row.values()) <= 1e-6:
                raise HTTPException(status_code=400, detail="Vui lòng nhập số lượng trả lớn hơn 0 cho ít nhất một dòng.")

    # Xác định khách hàng nhận hàng khi xuất bù Âm kho
    deliv_cust_code = (payload.customer_code or "").strip()
    deliv_cust_name = (payload.customer_name or "").strip()
    deliv_cust_addr = (payload.customer_address or "").strip()
    if not deliv_cust_code and is_source_variance and first_row.original_order_number:
        orig_snap = db.scalar(
            select(VinamilkOrderSnapshot)
            .where(VinamilkOrderSnapshot.order_number == first_row.original_order_number)
            .order_by(VinamilkOrderSnapshot.id.asc())
            .limit(1)
        )
        if orig_snap:
            deliv_cust_code = (orig_snap.customer_code or "").strip()
            deliv_cust_name = deliv_cust_name or (orig_snap.customer_name or "").strip()
            if not deliv_cust_addr and isinstance(orig_snap.raw_payload, dict):
                deliv_cust_addr = (_field(orig_snap.raw_payload, ("Địa chỉ", "address", "customerAddress", "shipTo")) or "").strip()
    if not deliv_cust_code and not is_source_variance:
        deliv_cust_code = (first_row.customer_code or "").strip()
        deliv_cust_name = deliv_cust_name or (first_row.customer_name or "").strip()
        if not deliv_cust_addr:
            deliv_cust_addr = (_field(first_raw, ("Địa chỉ", "address", "customerAddress", "shipTo")) or "").strip()
    if not deliv_cust_code:
        deliv_cust_code = f"KH-TRA-{staff_code}" if staff_code else "KH-TRA-AMKHO"
    if not deliv_cust_name:
        deliv_cust_name = f"Khách nhận trả Âm kho ({actor})"

    delivery_order_num = _next_unique_snapshot_order_number(db, f"TRA-{source_order_number}", used_codes)
    ad_order_num = _next_unique_snapshot_order_number(db, f"AD-TRA-{source_order_number}", used_codes)
    ad_cust_code = f"AMDUONG-{staff_code}" if staff_code else "AMDUONG"
    ad_cust_name = f"NVBH: {actor} — Trả Âm kho nguyên đơn"
    ad_cust_addr = f"Trả Âm kho nguyên đơn -> Xuất theo {delivery_order_num}"

    today_d = date.today()
    total_var_qty = 0.0
    total_var_amt = 0.0
    created_item_count = 0

    for s_row in source_rows:
        raw = s_row.raw_payload if isinstance(s_row.raw_payload, dict) else {}
        if is_source_variance:
            raw_q = float(raw.get("_variance_qty") if raw.get("_variance_qty") is not None else _float_from_payload(raw, ("Lượng Âm_Dương", "Số lượng", "quantity", "qty")))
            raw_p = float(raw.get("_variance_promo_qty") if raw.get("_variance_promo_qty") is not None else _float_from_payload(raw, ("Số lượng KM", "promotionQuantity")))
            raw_val = _float_from_payload(raw, ("Giá trị", "totalValue", "total", "amount"))
            raw_disc = _float_from_payload(raw, ("Số tiền CK", "totalDiscount", "discountAmount"))
            raw_net = float(raw.get("_variance_amount")) if raw.get("_variance_amount") is not None else (raw_val - raw_disc)
            # Chỉ lấy phần Âm còn treo (có thể trả một phần) nếu là Đơn Âm_Dương
            pos_q, pos_p = take_by_row.get(s_row.id, (0.0, 0.0))
            orig_neg_units = max(0.0, -raw_q) + max(0.0, -raw_p)
            ratio = min(1.0, (pos_q + pos_p) / orig_neg_units) if orig_neg_units > 1e-9 else 0.0
            pos_val = round(abs(raw_val) * ratio, 2)
            pos_disc = round(abs(raw_disc) * ratio, 2)
            pos_net = round(abs(raw_net) * ratio, 2)
            if pos_val <= 1e-6 and pos_net > 1e-6:
                pos_val = pos_net
        else:
            pos_q = round(abs(_float_from_payload(raw, ("Số lượng", "quantity", "qty"))), 4)
            pos_p = round(abs(_float_from_payload(raw, ("Số lượng KM", "promotionQuantity", "freeQuantity", "giftQuantity"))), 4)
            pos_val = round(abs(_float_from_payload(raw, ("Giá trị", "totalValue", "total", "amount"))), 2)
            pos_disc = round(abs(_float_from_payload(raw, ("Số tiền CK", "totalDiscount", "discountAmount"))), 2)
            pos_net = round(max(0.0, pos_val - pos_disc), 2)

        if pos_q <= 1e-6 and pos_p <= 1e-6:
            continue
        created_item_count += 1
        total_var_qty = round(total_var_qty + pos_q + pos_p, 4)
        total_var_amt = round(total_var_amt + pos_net, 2)

        # 1. Dòng đơn giao hàng thực tế (sinh DO xuất kho)
        deliv_raw = dict(raw)
        deliv_raw.pop("_is_variance_order", None)
        deliv_raw.pop("_variance_qty", None)
        deliv_raw.pop("_variance_promo_qty", None)
        deliv_raw.pop("_variance_amount", None)
        deliv_raw.pop("Lượng Âm_Dương", None)
        deliv_raw["Số đơn hàng"] = delivery_order_num
        deliv_raw["orderNumber"] = delivery_order_num
        deliv_raw["orderNo"] = delivery_order_num
        deliv_raw["Mã KH"] = deliv_cust_code
        deliv_raw["customerCode"] = deliv_cust_code
        deliv_raw["shopCode"] = deliv_cust_code
        deliv_raw["Tên KH"] = deliv_cust_name
        deliv_raw["customerName"] = deliv_cust_name
        deliv_raw["shopName"] = deliv_cust_name
        if deliv_cust_addr:
            deliv_raw["Địa chỉ"] = deliv_cust_addr
            deliv_raw["address"] = deliv_cust_addr
            deliv_raw["customerAddress"] = deliv_cust_addr
        deliv_raw["Số lượng"] = f"{pos_q:g}"
        deliv_raw["quantity"] = f"{pos_q:g}"
        deliv_raw["qty"] = f"{pos_q:g}"
        deliv_raw["Số lượng KM"] = f"{pos_p:g}"
        deliv_raw["promotionQuantity"] = f"{pos_p:g}"
        deliv_raw["Giá trị"] = f"{pos_val:g}"
        deliv_raw["totalValue"] = f"{pos_val:g}"
        deliv_raw["Số tiền CK"] = f"{pos_disc:g}"
        deliv_raw["totalDiscount"] = f"{pos_disc:g}"
        deliv_raw["orderStatus"] = "Đã duyệt kho"
        deliv_raw["status"] = "Đã duyệt kho"
        deliv_raw["_is_negative_return_delivery"] = True
        deliv_raw["_cod_collected_on_source"] = bool(payload.cod_collected_on_source)
        deliv_raw["_exclude_from_einvoice"] = bool(payload.exclude_from_einvoice)
        deliv_raw["_variance_mode"] = "RETURN_NEGATIVE"
        deliv_raw["_paired_variance_order"] = ad_order_num
        deliv_raw["Người thực hiện"] = actor
        deliv_raw["performedBy"] = actor
        if note_text:
            deliv_raw["Ghi chú"] = note_text

        db.add(
            VinamilkOrderSnapshot(
                remote_key=hashlib.sha256(f"FULL_VAR_NEG_DELIV|{delivery_order_num}|{s_row.id}".encode()).hexdigest(),
                order_number=delivery_order_num,
                original_order_number=first_row.original_order_number or source_order_number,
                customer_code=deliv_cust_code,
                customer_name=deliv_cust_name,
                product_code=s_row.product_code,
                product_name=s_row.product_name,
                status="Đã duyệt kho",
                processing_status="Đã duyệt kho",
                performed_by=actor,
                distributor_code=s_row.distributor_code,
                sync_source=s_row.sync_source,
                is_synthetic=True,
                warehouse_updated=False,
                returned=False,
                order_created_date=today_d,
                delivery_date=today_d,
                synced_from=today_d,
                synced_to=today_d,
                synced_at=now,
                raw_payload=deliv_raw,
            )
        )

        # 2. Dòng Đơn Âm_Dương đối ứng (+SL) để cấn trừ Sổ NVBH về 0
        ad_raw = dict(raw)
        ad_raw["Số đơn hàng"] = ad_order_num
        ad_raw["orderNumber"] = ad_order_num
        ad_raw["orderNo"] = ad_order_num
        ad_raw["Mã KH"] = ad_cust_code
        ad_raw["customerCode"] = ad_cust_code
        ad_raw["shopCode"] = ad_cust_code
        ad_raw["Tên KH"] = ad_cust_name
        ad_raw["customerName"] = ad_cust_name
        ad_raw["shopName"] = ad_cust_name
        ad_raw["Địa chỉ"] = ad_cust_addr
        ad_raw["address"] = ad_cust_addr
        ad_raw["customerAddress"] = ad_cust_addr
        ad_raw["Số lượng"] = f"{pos_q:g}"
        ad_raw["quantity"] = f"{pos_q:g}"
        ad_raw["qty"] = f"{pos_q:g}"
        ad_raw["Số lượng KM"] = f"{pos_p:g}"
        ad_raw["promotionQuantity"] = f"{pos_p:g}"
        ad_raw["Giá trị"] = f"{pos_val:g}"
        ad_raw["totalValue"] = f"{pos_val:g}"
        ad_raw["Số tiền CK"] = f"{pos_disc:g}"
        ad_raw["totalDiscount"] = f"{pos_disc:g}"
        ad_raw["orderStatus"] = "Đơn Âm_Dương"
        ad_raw["status"] = "Đơn Âm_Dương"
        ad_raw["_is_variance_order"] = True
        ad_raw["_variance_mode"] = "RETURN_NEGATIVE"
        ad_raw["_paired_delivery_order"] = delivery_order_num
        ad_raw["_variance_qty"] = pos_q
        ad_raw["_variance_promo_qty"] = pos_p
        ad_raw["_variance_amount"] = pos_net
        ad_raw["Lượng Âm_Dương"] = pos_q
        ad_raw["Người thực hiện"] = actor
        ad_raw["performedBy"] = actor
        if note_text:
            ad_raw["Ghi chú"] = note_text

        db.add(
            VinamilkOrderSnapshot(
                remote_key=hashlib.sha256(f"FULL_VAR_NEG_AD|{ad_order_num}|{s_row.id}".encode()).hexdigest(),
                order_number=ad_order_num,
                original_order_number=source_order_number,
                customer_code=ad_cust_code,
                customer_name=ad_cust_name,
                product_code=s_row.product_code,
                product_name=s_row.product_name,
                status="Đơn Âm_Dương",
                processing_status="Đơn Âm_Dương",
                performed_by=actor,
                distributor_code=s_row.distributor_code,
                sync_source=s_row.sync_source,
                is_synthetic=True,
                warehouse_updated=False,
                returned=False,
                order_created_date=today_d,
                delivery_date=today_d,
                synced_from=today_d,
                synced_to=today_d,
                synced_at=now,
                raw_payload=ad_raw,
            )
        )

    if created_item_count == 0:
        raise HTTPException(status_code=400, detail=f"Đơn {source_order_number} không có dòng sản phẩm hợp lệ để trả Âm kho.")

    db.add(
        VinamilkOrderReplacement(
            new_order_number=delivery_order_num,
            replaced_order_number=source_order_number,
            replacement_type="RETURN_NEGATIVE",
            performed_by=actor,
            updated_at=now,
        )
    )
    db.add(
        VinamilkOrderReplacement(
            new_order_number=ad_order_num,
            replaced_order_number=source_order_number,
            replacement_type="RETURN_NEGATIVE",
            performed_by=actor,
            updated_at=now,
        )
    )
    db.commit()

    try:
        from app.services.delivery_order_service import sync_dos_after_split_or_merge
        from app.models.inventory import DeliveryOrder, DeliveryOrderSource

        sync_dos_after_split_or_merge(
            db,
            old_order_numbers=[],
            new_order_numbers=[delivery_order_num],
            reason=f"Trả Âm kho nguyên đơn {source_order_number} -> tạo DO xuất bù {delivery_order_num}",
            performed_by=actor,
            commit=True,
        )
        # Nếu đã thu tiền ở đơn gốc -> đặt COD = 0đ trên DO giao bù để NVGH không thu tiền lần 2
        if payload.cod_collected_on_source:
            do_ids = list(
                db.scalars(
                    select(DeliveryOrderSource.delivery_order_id).where(
                        DeliveryOrderSource.order_number == delivery_order_num
                    )
                ).all()
            )
            if do_ids:
                for do_obj in db.scalars(select(DeliveryOrder).where(DeliveryOrder.id.in_(do_ids))).all():
                    do_obj.cod_amount = 0.0
                    extra_note = "Giao bù Âm kho (Đã thu tiền ở đơn gốc - COD = 0đ)"
                    do_obj.note = f"{do_obj.note} | {extra_note}".strip(" |") if do_obj.note else extra_note
                db.commit()
    except Exception:
        db.rollback()

    return {
        "mode": mode,
        "source_order_number": source_order_number,
        "variance_order_number": ad_order_num,
        "delivery_order_number": delivery_order_num,
        "performed_by": actor,
        "total_variance_qty": total_var_qty,
        "total_variance_amount": total_var_amt,
    }


@router.post("/vinamilk-orders/full-order-variance", dependencies=[Depends(require_permission("sales.orders.update", "Trả Âm/Dương nguyên đơn"))])
def full_order_variance_endpoint(
    payload: FullOrderVarianceRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_snapshot_order_in_scope(db, payload.source_order_number, current_user)
    _ensure_snapshot_orders_period_open(
        db,
        [payload.source_order_number],
        action_label="ghi nhận âm/dương nguyên đơn DMS",
    )
    actor_label = getattr(current_user, "username", None)
    emp_id = getattr(current_user, "employee_id", None)
    if emp_id:
        emp_obj = db.get(Employee, emp_id)
        if emp_obj:
            emp_name = getattr(emp_obj, "name", None) or getattr(emp_obj, "full_name", None) or ""
            actor_label = f"{emp_obj.code} - {emp_name}".strip(" -") or actor_label
    return _full_order_variance(
        db,
        payload,
        performed_by=actor_label,
        is_admin=_is_admin_user(current_user),
    )


@router.get("/vinamilk-orders/open-negative-variance")
def list_open_negative_variance_orders(
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Liệt kê toàn bộ Đơn Âm kho còn mở (chưa trả bù) & các phiếu Âm–Dương gần đây có thể Hủy/Đảo
    — không phụ thuộc bộ lọc ngày ở màn hình Đơn hàng bán."""
    scope_dist_code = _resolve_user_distributor_code(db, current_user)
    rows = db.scalars(
        select(VinamilkOrderSnapshot)
        .where(
            or_(
                VinamilkOrderSnapshot.status == "Đơn Âm_Dương",
                VinamilkOrderSnapshot.processing_status == "Đơn Âm_Dương",
            )
        )
        .order_by(VinamilkOrderSnapshot.order_created_date.desc(), VinamilkOrderSnapshot.id.desc())
    ).all()

    remaining_by_row = _negative_rows_remaining(db, list(rows))

    grouped: dict[str, dict[str, Any]] = {}
    today_d = date.today()
    for row in rows:
        raw = row.raw_payload if isinstance(row.raw_payload, dict) else {}
        if scope_dist_code:
            row_dist = _snapshot_effective_distributor_code(row)
            if row_dist != scope_dist_code:
                continue
        ord_num = (row.order_number or "").strip()
        if not ord_num:
            continue
        q = float(
            raw.get("_variance_qty")
            if raw.get("_variance_qty") is not None
            else _float_from_payload(raw, ("Lượng Âm_Dương", "Số lượng", "quantity", "qty"))
        )
        p = float(
            raw.get("_variance_promo_qty")
            if raw.get("_variance_promo_qty") is not None
            else _float_from_payload(raw, ("Số lượng KM", "promotionQuantity"))
        )
        val = float(
            raw.get("_variance_amount")
            if raw.get("_variance_amount") is not None
            else (_float_from_payload(raw, ("Giá trị", "totalValue")) - _float_from_payload(raw, ("Số tiền CK", "totalDiscount")))
        )
        entry = grouped.get(ord_num)
        if entry is None:
            o_date = row.order_created_date or today_d
            entry = {
                "orderNumber": ord_num,
                "originalOrderNumber": row.original_order_number or "",
                "orderDate": o_date.isoformat(),
                "daysOpen": max(0, (today_d - o_date).days),
                "customerCode": row.customer_code or "",
                "customerName": row.customer_name or "",
                "customerAddress": _field(raw, ("Địa chỉ", "address", "customerAddress")) or "",
                "status": row.status or "Đơn Âm_Dương",
                "varianceMode": str(raw.get("_variance_mode") or ""),
                "isVarianceOrder": True,
                "isAlreadyReturned": False,
                "performedBy": row.performed_by or "",
                "totalQty": 0.0,
                "totalAmount": 0.0,
                "openQty": 0.0,
                "items": [],
            }
            grouped[ord_num] = entry
        rem_q, rem_p = remaining_by_row.get(row.id, (0.0, 0.0))
        entry["openQty"] = round(entry["openQty"] + rem_q + rem_p, 4)
        entry["totalQty"] = round(entry["totalQty"] + q + p, 4)
        entry["totalAmount"] = round(entry["totalAmount"] + val, 2)
        entry["items"].append(
            {
                "productCode": row.product_code or "",
                "productName": row.product_name or "",
                "quantity": round(q, 4),
                "promoQuantity": round(p, 4),
                "netAmount": round(val, 2),
                "snapshotId": row.id,
                "remainingQuantity": rem_q,
                "remainingPromoQuantity": rem_p,
            }
        )

    for e in grouped.values():
        e["isAlreadyReturned"] = e["totalQty"] < -1e-6 and e["openQty"] <= 1e-6
    open_negative = [
        e
        for e in grouped.values()
        if not e["isAlreadyReturned"] and e["totalQty"] < -1e-6 and e["openQty"] > 1e-6
    ]
    open_negative.sort(key=lambda x: (-x["daysOpen"], x["orderNumber"]))

    from app.core.auth import is_admin_or_accountant_user

    recent_variances = list(grouped.values())[:limit]
    return {
        "open_negative_orders": open_negative,
        "recent_variances": recent_variances,
        "can_reverse": bool(is_admin_or_accountant_user(current_user)),
    }


@router.post("/vinamilk-orders/reverse-variance", dependencies=[Depends(require_permission("sales.stock_variance.delete", "Hủy/Đảo phiếu Âm-Dương"))])
def reverse_variance_order_endpoint(
    payload: ReverseVarianceRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Hủy / Đảo phiếu Trả Âm–Dương nguyên đơn (chỉ Admin/Kế toán và khi DO chưa xuất kho)."""
    from app.core.auth import is_admin_or_accountant_user
    from app.services.delivery_order_service import (
        ensure_orders_not_dispatched_in_do,
        sync_dos_after_split_or_merge,
    )

    if not is_admin_or_accountant_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Quản trị viên hoặc Kế toán mới được hủy/đảo phiếu Âm–Dương kho.",
        )

    var_num = (payload.variance_order_number or "").strip()
    _ensure_snapshot_order_in_scope(db, var_num, current_user)
    _ensure_snapshot_orders_period_open(db, [var_num], action_label="hủy/đảo phiếu Âm–Dương")

    var_rows = db.scalars(
        select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.order_number == var_num)
    ).all()
    if not var_rows:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy phiếu Âm–Dương {var_num}.")

    first = var_rows[0]
    if (first.status or "").strip() != "Đơn Âm_Dương" and (first.processing_status or "").strip() != "Đơn Âm_Dương":
        raise HTTPException(status_code=400, detail=f"Đơn {var_num} không phải là phiếu Âm–Dương.")

    orig_num = (first.original_order_number or "").strip()
    raw0 = first.raw_payload if isinstance(first.raw_payload, dict) else {}
    v_mode = str(raw0.get("_variance_mode") or "").upper()

    # Nếu là phiếu AD-TRA-... (Trả Âm kho), tìm thêm đơn giao bù TRA-... để kiểm tra DO & xóa cùng lúc
    linked_delivery_nums: list[str] = []
    paired_delivery = str(raw0.get("_paired_delivery_order") or "").strip()
    if paired_delivery:
        linked_delivery_nums.append(paired_delivery)
    elif v_mode == "RETURN_NEGATIVE" or var_num.upper().startswith("AD-TRA-"):
        rep_rows = db.scalars(
            select(VinamilkOrderReplacement).where(
                VinamilkOrderReplacement.replaced_order_number == orig_num,
                VinamilkOrderReplacement.replacement_type == "RETURN_NEGATIVE",
            )
        ).all()
        for r in rep_rows:
            if r.new_order_number and r.new_order_number != var_num:
                linked_delivery_nums.append(r.new_order_number)

    if linked_delivery_nums:
        try:
            ensure_orders_not_dispatched_in_do(
                db, linked_delivery_nums, action_label="hủy/đảo phiếu Trả Âm kho"
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    # Nếu là phiếu AD-... (Trả Dương / Treo Âm) mà đã có phiếu Trả Âm (RETURN_NEGATIVE) -> yêu cầu hủy phiếu Trả Âm trước
    if v_mode == "RETURN_POSITIVE" or (var_num.upper().startswith("AD-") and not var_num.upper().startswith("AD-TRA-")):
        child_ret = db.scalar(
            select(VinamilkOrderReplacement).where(
                VinamilkOrderReplacement.replaced_order_number == var_num,
                VinamilkOrderReplacement.replacement_type == "RETURN_NEGATIVE",
            )
        )
        if child_ret is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Phiếu {var_num} đã được trả Âm kho bởi {child_ret.new_order_number}. Hãy hủy phiếu trả Âm trước.",
            )

    # Xóa các dòng snapshot của phiếu Âm–Dương và đơn giao bù (nếu có)
    nums_to_delete = [var_num] + linked_delivery_nums
    for del_row in db.scalars(
        select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.order_number.in_(nums_to_delete))
    ).all():
        db.delete(del_row)

    # Xóa các liên kết VinamilkOrderReplacement liên quan
    for rep in db.scalars(
        select(VinamilkOrderReplacement).where(
            VinamilkOrderReplacement.new_order_number.in_(nums_to_delete)
        )
    ).all():
        db.delete(rep)

    audit_path = f"/sync/vinamilk-orders/reverse-variance?order={var_num}&deleted={','.join(nums_to_delete)}"
    if (payload.reason or "").strip():
        audit_path += f"&reason={(payload.reason or '').strip()}"
    db.add(
        AuditLog(
            distributor_id=getattr(current_user, "distributor_id", None),
            actor_user_id=getattr(current_user, "id", None),
            actor_username=(getattr(current_user, "username", None) or "")[:50] or None,
            action="delete",
            resource="variance_order",
            resource_id=var_num[:40],
            path=audit_path[:255],
            status_code=200,
        )
    )
    db.commit()

    do_sync_warning = ""
    if linked_delivery_nums:
        try:
            sync_dos_after_split_or_merge(
                db,
                old_order_numbers=linked_delivery_nums,
                new_order_numbers=[],
                reason=f"Hủy/đảo phiếu Trả Âm kho {var_num}: {(payload.reason or '').strip()}",
                performed_by=getattr(current_user, "username", "ADMIN"),
                commit=True,
            )
        except Exception as exc:
            db.rollback()
            do_sync_warning = f"Phiếu đã hủy nhưng đồng bộ lại DO thất bại, cần kiểm tra thủ công: {exc}"

    message = f"Đã hủy/đảo thành công phiếu Âm–Dương {var_num}."
    if do_sync_warning:
        message = f"{message} ⚠ {do_sync_warning}"
    return {
        "reversed": True,
        "variance_order_number": var_num,
        "deleted_orders": nums_to_delete,
        "warning": do_sync_warning or None,
        "message": message,
    }


@router.get("/vinamilk-orders/variance-summary")
def get_vinamilk_order_variance_summary(
    performed_by: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Tổng hợp tích lũy Đơn Âm_Dương theo Nhân viên bán hàng (người thực hiện tách đơn) & Sản phẩm."""
    scope_dist_code = _resolve_user_distributor_code(db, current_user)
    stmt = (
        select(VinamilkOrderSnapshot)
        .where(VinamilkOrderSnapshot.status == "Đơn Âm_Dương")
        .order_by(VinamilkOrderSnapshot.synced_at.desc(), VinamilkOrderSnapshot.id.desc())
    )
    if performed_by and performed_by.strip():
        stmt = stmt.where(func.lower(func.trim(VinamilkOrderSnapshot.performed_by)) == performed_by.strip().lower())
    if isinstance(date_from, date):
        stmt = stmt.where(VinamilkOrderSnapshot.order_created_date >= date_from)
    if isinstance(date_to, date):
        stmt = stmt.where(VinamilkOrderSnapshot.order_created_date <= date_to)

    all_rows = db.scalars(stmt).all()
    if scope_dist_code:
        rows = [r for r in all_rows if _snapshot_effective_distributor_code(r) == scope_dist_code]
    else:
        rows = all_rows
    returned_negative_orders = set(
        db.scalars(
            select(VinamilkOrderReplacement.replaced_order_number).where(
                VinamilkOrderReplacement.replacement_type == "RETURN_NEGATIVE"
            )
        ).all()
    )
    open_units_by_order: dict[str, float] = {}
    if returned_negative_orders:
        returned_rows = [r for r in rows if r.order_number in returned_negative_orders]
        for r_id, (rq, rp) in _negative_rows_remaining(db, returned_rows).items():
            r_obj = next((x for x in returned_rows if x.id == r_id), None)
            if r_obj is not None:
                open_units_by_order[r_obj.order_number] = open_units_by_order.get(r_obj.order_number, 0.0) + rq + rp
    # Map username -> "Mã NV - Tên NV" nếu tài khoản đã được gắn với Employee
    username_to_emp_label: dict[str, str] = {}
    try:
        user_emp_rows = db.execute(
            select(User.username, Employee.code, Employee.name)
            .join(Employee, User.employee_id == Employee.id)
        ).all()
        for uname, ecode, ename in user_emp_rows:
            if uname:
                username_to_emp_label[uname.strip().lower()] = f"{ecode} - {ename}".strip(" -")
    except Exception:
        pass

    emp_map: dict[str, dict[str, Any]] = {}
    order_set: set[str] = set()
    total_qty = 0.0
    total_amount = 0.0

    for row in rows:
        raw = row.raw_payload if isinstance(row.raw_payload, dict) else {}
        raw_actor = (row.performed_by or raw.get("performedBy") or raw.get("Người thực hiện") or "Chưa xác định").strip()
        # Chuẩn hóa bỏ hậu tố "(KT duyệt: ...)" để cùng 1 NVBH không bị tách thành nhiều dòng
        base_actor = re.sub(r"\s*\(KT duyệt:.*\)\s*$", "", raw_actor, flags=re.IGNORECASE).strip() or raw_actor
        actor = username_to_emp_label.get(base_actor.lower(), base_actor)
        sale_qty = float(raw.get("_variance_qty") if raw.get("_variance_qty") is not None else _float_from_payload(raw, ("Lượng Âm_Dương", "Số lượng", "quantity", "qty")))
        promo_qty = float(raw.get("_variance_promo_qty") if raw.get("_variance_promo_qty") is not None else _float_from_payload(raw, ("Số lượng KM", "promotionQuantity")))
        qty = round(sale_qty + promo_qty, 4)
        amt = float(raw.get("_variance_amount") if raw.get("_variance_amount") is not None else _float_from_payload(raw, ("Giá trị", "totalValue", "total", "amount")))
        sku = (row.product_code or "").strip() or "UNKNOWN"
        pname = (row.product_name or "").strip() or sku

        order_set.add(row.order_number)
        total_qty = round(total_qty + qty, 4)
        total_amount = round(total_amount + amt, 2)

        eb = emp_map.setdefault(
            actor,
            {
                "employee_username": actor,
                "order_numbers": set(),
                "net_sale_qty": 0.0,
                "net_promo_qty": 0.0,
                "net_variance_qty": 0.0,
                "net_variance_amount": 0.0,
                "_skus": {},
                "history": [],
            },
        )
        eb["order_numbers"].add(row.order_number)
        eb["net_sale_qty"] = round(eb["net_sale_qty"] + sale_qty, 4)
        eb["net_promo_qty"] = round(eb["net_promo_qty"] + promo_qty, 4)
        eb["net_variance_qty"] = round(eb["net_variance_qty"] + qty, 4)
        eb["net_variance_amount"] = round(eb["net_variance_amount"] + amt, 2)
        eb["history"].append(
            {
                "id": row.id,
                "order_number": row.order_number,
                "original_order_number": row.original_order_number,
                "order_date": row.order_created_date.isoformat() if row.order_created_date else None,
                "synced_at": row.synced_at.isoformat() if row.synced_at else None,
                "product_code": sku,
                "product_name": pname,
                "variance_qty": qty,
                "variance_amount": amt,
                "variance_mode": raw.get("_variance_mode"),
                "is_returned": row.order_number in returned_negative_orders and open_units_by_order.get(row.order_number, 0.0) <= 1e-6,
            }
        )

        sb = eb["_skus"].setdefault(
            sku,
            {
                "product_code": sku,
                "product_name": pname,
                "net_sale_qty": 0.0,
                "net_promo_qty": 0.0,
                "net_variance_qty": 0.0,
                "net_variance_amount": 0.0,
            },
        )
        sb["net_sale_qty"] = round(sb["net_sale_qty"] + sale_qty, 4)
        sb["net_promo_qty"] = round(sb["net_promo_qty"] + promo_qty, 4)
        sb["net_variance_qty"] = round(sb["net_variance_qty"] + qty, 4)
        sb["net_variance_amount"] = round(sb["net_variance_amount"] + amt, 2)

    # Nạp các chứng từ kết chuyển On-Account (variance_debt_settlements) để đối chiếu tài chính
    from app.models.finance import VarianceDebtSettlement

    settled_by_staff: dict[str, float] = {}
    settlements_out: list[dict[str, Any]] = []
    total_settled_amount = 0.0
    try:
        from app.core.auth import resolve_distributor_scope

        user_dist_id = resolve_distributor_scope(current_user, None)
        settle_stmt = select(VarianceDebtSettlement).order_by(
            VarianceDebtSettlement.document_date.desc(),
            VarianceDebtSettlement.id.desc(),
        )
        if user_dist_id is not None:
            settle_stmt = settle_stmt.where(VarianceDebtSettlement.distributor_id == user_dist_id)
        settle_rows = db.scalars(settle_stmt.limit(200)).all()
        for sr in settle_rows:
            signed_amt = float(sr.amount or 0) if sr.direction == "TO_EMPLOYEE_DEBT" else -float(sr.amount or 0)
            if sr.status == "POSTED":
                key_staff = (sr.source_staff_label or "").strip().lower()
                settled_by_staff[key_staff] = round(settled_by_staff.get(key_staff, 0.0) + signed_amt, 2)
                total_settled_amount = round(total_settled_amount + signed_amt, 2)
            settlements_out.append(
                {
                    "id": sr.id,
                    "settlement_code": sr.settlement_code,
                    "document_date": sr.document_date.isoformat() if sr.document_date else "",
                    "source_staff_label": sr.source_staff_label,
                    "target_employee_id": sr.target_employee_id,
                    "target_employee_code": sr.target_employee_code,
                    "target_employee_name": sr.target_employee_name,
                    "direction": sr.direction,
                    "amount": float(sr.amount or 0),
                    "signed_amount": round(signed_amt, 2),
                    "reason": sr.reason,
                    "status": sr.status,
                    "created_by": sr.created_by or "",
                    "created_at": sr.created_at.isoformat() if sr.created_at else None,
                    "reversed_by": sr.reversed_by or "",
                    "reversed_at": sr.reversed_at.isoformat() if sr.reversed_at else None,
                    "reversal_reason": sr.reversal_reason or "",
                }
            )
    except Exception:
        settlements_out = []

    employees_out: list[dict[str, Any]] = []
    for eb in emp_map.values():
        skus_list = sorted(eb.pop("_skus").values(), key=lambda x: abs(x["net_variance_qty"]), reverse=True)
        order_nums = sorted(eb.pop("order_numbers"))
        eb["order_count"] = len(order_nums)
        eb["order_numbers"] = order_nums
        eb["skus"] = skus_list
        emp_settled = settled_by_staff.get(eb["employee_username"].strip().lower(), 0.0)
        eb["settled_to_debt_amount"] = emp_settled
        eb["remaining_variance_amount"] = round(eb["net_variance_amount"] - emp_settled, 2)
        employees_out.append(eb)

    employees_out.sort(key=lambda x: abs(x["net_variance_qty"]), reverse=True)
    return {
        "total_variance_orders": len(order_set),
        "total_net_variance_qty": total_qty,
        "total_net_variance_amount": total_amount,
        "total_settled_amount": round(total_settled_amount, 2),
        "total_remaining_variance_amount": round(total_amount - total_settled_amount, 2),
        "employees": employees_out,
        "settlements": settlements_out,
    }


class VarianceDebtSettlementCreateIn(BaseModel):
    source_staff_label: str = Field(..., min_length=1, max_length=200)
    target_employee_id: int | None = None
    target_employee_code: str | None = Field(default=None, max_length=40)
    direction: str = Field(default="TO_EMPLOYEE_DEBT", description="TO_EMPLOYEE_DEBT | FROM_EMPLOYEE_DEBT")
    amount: float = Field(..., gt=0)
    document_date: date | None = None
    reason: str = Field(..., min_length=3, max_length=500)


class VarianceDebtSettlementReverseIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=300)


@router.post("/vinamilk-orders/variance-settlements", status_code=201, dependencies=[Depends(require_permission("sales.stock_variance.create", "Chuyển công nợ Âm-Dương"))])
def create_variance_debt_settlement(
    payload: VarianceDebtSettlementCreateIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lập chứng từ Kết chuyển tiền từ Sổ Âm–Dương sang Công nợ Nhân viên (chuẩn ERP Immutable Double-Entry)."""
    from app.core.auth import is_admin_or_accountant_user
    from app.models.finance import DebtLedgerEntry, VarianceDebtSettlement
    from app.services.accounting_period_service import ensure_period_not_locked

    if not is_admin_or_accountant_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Quản trị viên hoặc Kế toán mới được lập chứng từ kết chuyển công nợ Âm–Dương.",
        )

    direction = (payload.direction or "TO_EMPLOYEE_DEBT").strip().upper()
    if direction not in ("TO_EMPLOYEE_DEBT", "FROM_EMPLOYEE_DEBT"):
        raise HTTPException(
            status_code=400,
            detail="Chiều kết chuyển không hợp lệ (TO_EMPLOYEE_DEBT hoặc FROM_EMPLOYEE_DEBT).",
        )

    emp: Employee | None = None
    if payload.target_employee_id:
        emp = db.get(Employee, payload.target_employee_id)
    elif payload.target_employee_code:
        emp = db.scalar(
            select(Employee).where(
                func.upper(func.trim(Employee.code)) == payload.target_employee_code.strip().upper()
            )
        )
    if emp is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhân viên nhận công nợ.")

    doc_date = payload.document_date or date.today()
    doc_dt = datetime.combine(doc_date, datetime.min.time())
    dist_id = emp.distributor_id if emp.distributor_id is not None else getattr(current_user, "distributor_id", None)
    ensure_period_not_locked(
        db,
        doc_dt,
        distributor_id=dist_id,
        action_label="kết chuyển công nợ Âm–Dương sang nhân viên",
    )

    # Sinh mã chứng từ duy nhất CNAD-YYMMDD-###
    prefix = f"CNAD-{doc_date.strftime('%y%m%d')}-"
    existing_codes = db.scalars(
        select(VarianceDebtSettlement.settlement_code).where(
            VarianceDebtSettlement.settlement_code.like(f"{prefix}%")
        )
    ).all()
    max_seq = 0
    for c in existing_codes:
        tail = (c or "")[len(prefix):]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    settlement_code = f"{prefix}{max_seq + 1:03d}"

    amt = round(float(payload.amount), 2)
    ledger_amount = amt if direction == "TO_EMPLOYEE_DEBT" else -amt
    now = datetime.utcnow()

    settlement = VarianceDebtSettlement(
        distributor_id=dist_id,
        settlement_code=settlement_code,
        document_date=doc_date,
        source_staff_label=payload.source_staff_label.strip(),
        target_employee_id=emp.id,
        target_employee_code=emp.code,
        target_employee_name=emp.name,
        direction=direction,
        amount=amt,
        reason=payload.reason.strip(),
        status="POSTED",
        created_by=current_user.username,
        created_at=now,
    )
    db.add(settlement)
    db.flush()

    dir_note = "Tăng nợ NV từ Sổ Âm–Dương" if direction == "TO_EMPLOYEE_DEBT" else "Giảm nợ NV từ Sổ Âm–Dương"
    ledger_entry = DebtLedgerEntry(
        distributor_id=dist_id,
        party_type="EMPLOYEE",
        party_id=emp.id,
        entry_type="ADJUSTMENT",
        amount=ledger_amount,
        source_type="VARIANCE_SETTLEMENT",
        source_id=settlement.id,
        source_code=settlement_code,
        document_date=doc_dt,
        note=f"[{settlement_code}] {dir_note} ({payload.source_staff_label.strip()}): {payload.reason.strip()}"[:255],
        created_by=current_user.username,
        created_at=now,
    )
    db.add(ledger_entry)
    db.flush()
    settlement.debt_ledger_entry_id = ledger_entry.id
    db.commit()
    db.refresh(settlement)

    # Tính công nợ hiện tại của NV sau khi ghi sổ để báo cảnh báo hạn mức nếu vượt
    current_debt = float(
        db.scalar(
            select(func.coalesce(func.sum(DebtLedgerEntry.amount), 0)).where(
                DebtLedgerEntry.party_type == "EMPLOYEE",
                DebtLedgerEntry.party_id == emp.id,
            )
        )
        or 0.0
    )
    debt_limit = float(emp.debt_limit if emp.debt_limit is not None else 500_000_000.0)
    return {
        "id": settlement.id,
        "settlement_code": settlement.settlement_code,
        "target_employee_code": emp.code,
        "target_employee_name": emp.name,
        "direction": direction,
        "amount": amt,
        "current_employee_debt": round(current_debt, 2),
        "debt_limit": round(debt_limit, 2),
        "over_debt_limit": current_debt > debt_limit,
        "message": f"Đã lập chứng từ {settlement_code}: chuyển {amt:,.0f} đ ({dir_note}) cho {emp.code} - {emp.name}.",
    }


@router.post("/vinamilk-orders/variance-settlements/{settlement_id}/reverse", dependencies=[Depends(require_permission("sales.stock_variance.delete", "Đảo bút toán chuyển công nợ"))])
def reverse_variance_debt_settlement(
    settlement_id: int,
    payload: VarianceDebtSettlementReverseIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Đảo bút toán (Reversal) chứng từ kết chuyển công nợ Âm–Dương — bất biến, không xóa cứng."""
    from app.core.auth import is_admin_or_accountant_user
    from app.models.finance import DebtLedgerEntry, VarianceDebtSettlement
    from app.services.accounting_period_service import ensure_period_not_locked

    if not is_admin_or_accountant_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Quản trị viên hoặc Kế toán mới được đảo bút toán kết chuyển công nợ.",
        )

    settlement = db.get(VarianceDebtSettlement, settlement_id)
    if settlement is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy chứng từ kết chuyển công nợ.")
    if settlement.status == "REVERSED":
        raise HTTPException(status_code=400, detail=f"Chứng từ {settlement.settlement_code} đã được đảo trước đó.")

    ensure_period_not_locked(
        db,
        datetime.combine(settlement.document_date, datetime.min.time()),
        distributor_id=settlement.distributor_id,
        action_label="đảo bút toán kết chuyển công nợ Âm–Dương",
    )

    amt = round(float(settlement.amount), 2)
    reversal_amount = -amt if settlement.direction == "TO_EMPLOYEE_DEBT" else amt
    now = datetime.utcnow()

    rev_entry = DebtLedgerEntry(
        distributor_id=settlement.distributor_id,
        party_type="EMPLOYEE",
        party_id=settlement.target_employee_id,
        entry_type="REVERSAL",
        amount=reversal_amount,
        source_type="VARIANCE_SETTLEMENT",
        source_id=settlement.id,
        source_code=f"REV-{settlement.settlement_code}",
        document_date=now,
        note=f"[ĐẢO {settlement.settlement_code}] {payload.reason.strip()}"[:255],
        created_by=current_user.username,
        created_at=now,
    )
    db.add(rev_entry)
    db.flush()

    settlement.status = "REVERSED"
    settlement.reversal_ledger_entry_id = rev_entry.id
    settlement.reversed_by = current_user.username
    settlement.reversed_at = now
    settlement.reversal_reason = payload.reason.strip()
    db.commit()

    return {
        "reversed": True,
        "settlement_code": settlement.settlement_code,
        "message": f"Đã đảo bút toán chứng từ {settlement.settlement_code} và khôi phục số dư trên Sổ Âm–Dương.",
    }


@router.get("/vinamilk-orders/split-requests")
def list_vinamilk_split_order_requests(
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    user_dist_code = _resolve_user_distributor_code(db, current_user)
    stmt = select(VinamilkOrderSplitRequest).order_by(
        VinamilkOrderSplitRequest.requested_at.desc(),
        VinamilkOrderSplitRequest.id.desc(),
    )
    if user_dist_code:
        scoped_orders_subq = select(func.upper(VinamilkOrderSnapshot.order_number)).where(
            func.upper(VinamilkOrderSnapshot.distributor_code) == user_dist_code
        )
        stmt = stmt.where(func.upper(VinamilkOrderSplitRequest.source_order_number).in_(scoped_orders_subq))
    if status and status.strip() and status.strip().upper() != "ALL":
        stmt = stmt.where(VinamilkOrderSplitRequest.status == status.strip().upper())
    rows = db.scalars(stmt.limit(limit)).all()
    pending_stmt = (
        select(func.count())
        .select_from(VinamilkOrderSplitRequest)
        .where(VinamilkOrderSplitRequest.status == "PENDING")
    )
    if user_dist_code:
        pending_stmt = pending_stmt.where(
            func.upper(VinamilkOrderSplitRequest.source_order_number).in_(scoped_orders_subq)
        )
    pending_count = db.scalar(pending_stmt) or 0
    return {
        "requests": [_serialize_split_order_request(r) for r in rows],
        "pending_count": int(pending_count),
    }


@router.post("/vinamilk-orders/split-requests")
def create_vinamilk_split_order_request(
    payload: SplitOrderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_snapshot_order_in_scope(db, payload.source_order_number, current_user)
    return _create_split_order_request(
        db,
        payload,
        requested_by=getattr(current_user, "username", None),
        is_admin=_is_admin_user(current_user),
    )


@router.post("/vinamilk-orders/split-requests/{request_id}/approve")
def approve_vinamilk_split_order_request(
    request_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not _is_approver_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ tài khoản Admin hoặc Kế toán mới được duyệt yêu cầu tách đơn.",
        )
    req_obj = db.get(VinamilkOrderSplitRequest, request_id)
    if req_obj is not None:
        _ensure_snapshot_order_in_scope(db, req_obj.source_order_number, current_user)
    return _approve_split_order_request(
        db,
        request_id,
        reviewed_by=getattr(current_user, "username", None),
        is_admin=_is_admin_user(current_user),
    )


@router.post("/vinamilk-orders/split-requests/{request_id}/reject")
def reject_vinamilk_split_order_request(
    request_id: int,
    payload: RejectSplitOrderRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not _is_approver_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ tài khoản Admin hoặc Kế toán mới được từ chối yêu cầu tách đơn.",
        )
    req_obj = db.get(VinamilkOrderSplitRequest, request_id)
    if req_obj is not None:
        _ensure_snapshot_order_in_scope(db, req_obj.source_order_number, current_user)
    return _reject_split_order_request(
        db,
        request_id,
        reason=payload.reason if payload else None,
        reviewed_by=getattr(current_user, "username", None),
    )


@router.post("/vinamilk-orders/merge", dependencies=[Depends(require_permission("sales.orders.update", "Gộp đơn hàng"))])
def merge_vinamilk_orders(
    payload: MergeOrdersRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not _is_approver_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Admin hoặc Kế toán được gộp đơn trực tiếp. Vui lòng gửi yêu cầu gộp đơn chờ duyệt.",
        )
    for src_num in payload.source_order_numbers or payload.order_numbers:
        _ensure_snapshot_order_in_scope(db, src_num, current_user)
    return _merge_vinamilk_orders(
        db,
        payload,
        performed_by=getattr(current_user, "username", None),
        is_admin=_is_admin_user(current_user),
    )


@router.post("/vinamilk-orders/merge-requests")
def create_vinamilk_merge_order_request(
    payload: MergeOrdersRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    for src_num in payload.source_order_numbers or payload.order_numbers:
        _ensure_snapshot_order_in_scope(db, src_num, current_user)
    return _create_merge_order_request(
        db,
        payload,
        requested_by=getattr(current_user, "username", None),
        is_admin=_is_admin_user(current_user),
    )


@router.delete("/vinamilk-orders/split-merge/{order_number}")
def revert_split_or_merge_order(
    order_number: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_snapshot_order_in_scope(db, order_number, current_user)
    return _revert_split_or_merge_order(
        db,
        order_number,
        is_admin=_is_admin_user(current_user),
    )


MANUAL_ORDER_PREFIX = "TC"
MANUAL_ORDER_STATUS = "Đơn Tự Tạo"


class ManualOrderLine(BaseModel):
    product_code: str
    quantity: float = Field(gt=0)
    cartons: int | None = Field(default=None, ge=0)
    boxes: int | None = Field(default=None, ge=0)
    promo_quantity: float = Field(default=0, ge=0)
    unit_price: float | None = Field(default=None, ge=0)
    discount_amount: float = Field(default=0, ge=0)
    promotion_id: int | None = Field(default=None, gt=0)


class ManualOrderRequest(BaseModel):
    customer_code: str
    order_type: str = "001-Xuất hàng"
    order_date: date | None = None
    entry_date: date | None = None
    delivery_date: date | None = None
    sales_route: str | None = None
    staff_code: str | None = None
    staff_name: str | None = None
    delivery_employee_code: str | None = None
    delivery_employee_name: str | None = None
    customer_address: str | None = None
    note: str | None = None
    lines: list[ManualOrderLine] = Field(min_length=1)


def _lock_manual_order_sequence(db: Session, ref_date: date) -> None:
    """Serialize manual order number allocation per date on PostgreSQL."""
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    digest = hashlib.sha256(f"manual-order-seq:{ref_date.isoformat()}".encode()).digest()
    lock_key = int.from_bytes(digest[:8], "big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})


def _next_manual_order_number(db: Session, ref_date: date) -> str:
    prefix = f"{MANUAL_ORDER_PREFIX}-{ref_date:%y%m%d}-"
    existing = db.scalars(
        select(VinamilkOrderSnapshot.order_number)
        .where(VinamilkOrderSnapshot.order_number.like(f"{prefix}%"))
        .distinct()
    ).all()
    max_seq = 0
    for code in existing:
        tail = (code or "")[len(prefix):]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{prefix}{max_seq + 1:03d}"


def _build_manual_order_snapshots(
    db: Session,
    payload: ManualOrderRequest,
    *,
    order_number: str,
    performed_by: str | None = None,
    current_employee: Employee | None = None,
    distributor_code: str | None = None,
) -> tuple[list[VinamilkOrderSnapshot], dict[str, Any]]:
    actor = (performed_by or "").strip() or "Hệ thống"
    effective_dist_id: int | None = None
    norm_dist_code = (distributor_code or "").strip().upper()
    if norm_dist_code:
        effective_dist_id = db.scalar(
            select(Distributor.id).where(func.upper(func.trim(Distributor.code)) == norm_dist_code)
        )
    if effective_dist_id is None:
        from app.core.auth import get_request_distributor_id_header
        effective_dist_id = get_request_distributor_id_header()
        if effective_dist_id is not None and not norm_dist_code:
            resolved_code = db.scalar(select(Distributor.code).where(Distributor.id == effective_dist_id))
            if resolved_code:
                distributor_code = str(resolved_code).strip().upper()
                norm_dist_code = distributor_code

    cust_code = (payload.customer_code or "").strip()
    customer = None
    if cust_code:
        cust_stmt = select(Customer).where(Customer.code == cust_code)
        if effective_dist_id is not None:
            customer = db.scalar(cust_stmt.where(Customer.distributor_id == effective_dist_id))
        if customer is None:
            customer = db.scalar(cust_stmt)
    if customer is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy khách hàng {cust_code}.")

    codes = [line.product_code.strip().upper() for line in payload.lines]
    if len(set(codes)) != len(codes):
        raise HTTPException(status_code=400, detail="Mỗi sản phẩm chỉ được xuất hiện một lần trong đơn.")
    dp_stmt = select(DistributorProduct).where(
        func.upper(func.trim(DistributorProduct.distributor_sku)).in_(codes)
    )
    if effective_dist_id is not None:
        dp_stmt = dp_stmt.where(DistributorProduct.distributor_id == effective_dist_id)
    dp_rows = db.scalars(dp_stmt.order_by(DistributorProduct.id.asc())).all()
    if not dp_rows and effective_dist_id is not None:
        dp_rows = db.scalars(
            select(DistributorProduct)
            .where(func.upper(func.trim(DistributorProduct.distributor_sku)).in_(codes))
            .order_by(DistributorProduct.id.asc())
        ).all()
    products: dict[str, DistributorProduct] = {}
    for p in dp_rows:
        k = (p.sku or "").strip().upper()
        if not k:
            continue
        existing_p = products.get(k)
        if existing_p is None:
            products[k] = p
        else:
            # Ưu tiên bản ghi đã đăng ký quy cách (boxes_per_carton > 1), đang active, có giá bán
            p_score = (
                1 if int(p.boxes_per_carton or 0) > 1 else 0,
                1 if (p.status or "").strip().lower() == "active" else 0,
                1 if float(p.unit_price or 0) > 0 else 0,
            )
            e_score = (
                1 if int(existing_p.boxes_per_carton or 0) > 1 else 0,
                1 if (existing_p.status or "").strip().lower() == "active" else 0,
                1 if float(existing_p.unit_price or 0) > 0 else 0,
            )
            if p_score > e_score:
                products[k] = p
    missing = [code for code in codes if code not in products]
    if missing:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy sản phẩm trong Danh sách SKU: {', '.join(missing)}.")

    order_type = (payload.order_type or "001-Xuất hàng").strip()
    if order_type not in ("001-Xuất hàng", "002-Dương Số"):
        order_type = "001-Xuất hàng"

    order_date = payload.order_date or date.today()
    entry_date = payload.entry_date or date.today()
    delivery_date = payload.delivery_date or order_date
    staff_code = (payload.staff_code or "").strip()
    staff_name = (payload.staff_name or "").strip()
    if not staff_code and current_employee is not None:
        staff_code = current_employee.code or ""
        staff_name = staff_name or current_employee.name or ""
    if not staff_code:
        staff_code = (customer.staff_code or "").strip()
        staff_name = staff_name or (customer.staff_name or "").strip()

    delivery_code = (payload.delivery_employee_code or "").strip()
    delivery_name = (payload.delivery_employee_name or "").strip()
    if delivery_code:
        delivery_employee = db.scalar(select(Employee).where(func.upper(func.trim(Employee.code)) == delivery_code.upper()))
        if delivery_employee is None or (delivery_employee.status or "").strip().lower() != "active":
            raise HTTPException(status_code=404, detail=f"Không tìm thấy NVGH đang hoạt động {delivery_code}.")
        delivery_code = delivery_employee.code
        delivery_name = delivery_employee.name
    address = (payload.customer_address or "").strip()
    if not address and customer.addresses:
        default_addr = next((a for a in customer.addresses if a.is_default), customer.addresses[0])
        address = ", ".join(part for part in (default_addr.address, default_addr.district, default_addr.city) if part)
    note = (payload.note or "").strip()
    sales_route = (payload.sales_route or customer.store_route or "").strip()
    now = datetime.utcnow()
    total_value = 0.0
    snapshots: list[VinamilkOrderSnapshot] = []

    # Nguồn quy cách & ĐVT chuẩn từ bảng distributor_products đã lọc theo đúng NPP
    dp_by_sku = products

    for line_idx, line in enumerate(payload.lines, start=1):
        sku_upper = line.product_code.strip().upper()
        product = products[sku_upper]
        dp_row = dp_by_sku.get(sku_upper)
        dp_bpc = int(dp_row.boxes_per_carton or 1) if dp_row and dp_row.boxes_per_carton else 1
        boxes_per_carton = dp_bpc if dp_bpc > 1 else max(int(product.boxes_per_carton or 1), 1)
        if line.cartons is not None and line.boxes is not None:
            expected_quantity = line.boxes if boxes_per_carton <= 1 else line.cartons * boxes_per_carton + line.boxes
            if boxes_per_carton > 1 and line.boxes >= boxes_per_carton:
                raise HTTPException(status_code=400, detail=f"Số hộp của {product.sku} phải nhỏ hơn {boxes_per_carton}.")
            if abs(float(line.quantity) - expected_quantity) > 1e-6:
                raise HTTPException(status_code=400, detail=f"Số lượng quy đổi của {product.sku} không khớp thùng/hộp.")
        if line.unit_price is not None:
            price = float(line.unit_price)
        elif dp_row is not None and float(dp_row.unit_price or 0) > 0:
            dp_price = float(dp_row.unit_price)
            dp_unit_upper = (dp_row.unit or "").strip().upper()
            price = (
                round(dp_price / boxes_per_carton, 2)
                if boxes_per_carton > 1 and dp_unit_upper in ("THUNG", "THÙNG", "CARTON", "CTN")
                else dp_price
            )
        else:
            raw_base_price = float(product.base_price or 0)
            raw_unit_upper = (product.unit or "").strip().upper()
            if boxes_per_carton > 1 and raw_unit_upper in ("THUNG", "THÙNG", "CARTON", "CTN") and raw_base_price > 0:
                price = round(raw_base_price / boxes_per_carton, 2)
            else:
                price = raw_base_price
        value = round(price * line.quantity, 2)
        promo_quantity = float(line.promo_quantity or 0)
        discount = float(line.discount_amount or 0)
        promotion = None
        promotion_reward_products: list[dict[str, Any]] = []
        if line.promotion_id is not None:
            if order_type != "001-Xuất hàng":
                raise HTTPException(status_code=400, detail="Đơn Dương Số không áp dụng chương trình khuyến mãi.")
            promotion = db.scalar(
                select(Promotion)
                .options(
                    selectinload(Promotion.rules).selectinload(PromotionRule.reward_product_links),
                    selectinload(Promotion.items),
                    selectinload(Promotion.store_links),
                )
                .where(Promotion.id == line.promotion_id)
            )
            if promotion is None:
                raise HTTPException(status_code=404, detail=f"Không tìm thấy chương trình khuyến mãi ID {line.promotion_id}.")
            if not promotion.is_active or promotion.is_locked:
                raise HTTPException(status_code=400, detail=f"Chương trình {promotion.name} đã ngừng áp dụng hoặc bị khóa.")
            if promotion.promotion_type != "ORDER":
                raise HTTPException(status_code=400, detail=f"Chương trình {promotion.name} không áp dụng trực tiếp trong đơn hàng.")
            if promotion.promotion_kind != "GENERAL" or promotion.applied_quantity_unit != "STANDARD":
                raise HTTPException(
                    status_code=400,
                    detail=f"Chương trình {promotion.name} dùng kiểu tính khuyến mại chưa được hỗ trợ.",
                )
            if promotion.start_date.date() > order_date or promotion.end_date.date() < order_date:
                raise HTTPException(status_code=400, detail=f"Chương trình {promotion.name} không áp dụng trong ngày đặt hàng.")
            if not promotion_matches_customer(promotion, customer):
                raise HTTPException(status_code=400, detail=f"Khách hàng không thuộc đối tượng áp dụng chương trình {promotion.name}.")
            if promotion.employee_code and promotion.employee_code.strip().casefold() != staff_code.strip().casefold():
                raise HTTPException(status_code=400, detail=f"Chương trình {promotion.name} không áp dụng cho nhân viên này.")
            if promotion.product_scope == "SUPPLIER":
                if not promotion.supplier or (product.supplier or "").strip().casefold() != promotion.supplier.strip().casefold():
                    raise HTTPException(status_code=400, detail=f"Sản phẩm {product.sku} không thuộc nhà cung cấp áp dụng của chương trình {promotion.name}.")
            elif not any(item.product_id == product.id for item in promotion.items):
                raise HTTPException(status_code=400, detail=f"Sản phẩm {product.sku} không thuộc chương trình {promotion.name}.")

            selected_product_ids = {item.product_id for item in promotion.items}
            qualifying_product_count = 0
            for candidate_line in payload.lines:
                candidate_product = products[candidate_line.product_code.strip().upper()]
                matches_scope = (
                    (promotion.product_scope == "SUPPLIER"
                     and (candidate_product.supplier or "").strip().casefold() == (promotion.supplier or "").strip().casefold())
                    or (promotion.product_scope == "SELECTED" and candidate_product.id in selected_product_ids)
                )
                if not matches_scope:
                    continue
                product_minimum = next(
                    (item.min_quantity for item in promotion.items if item.product_id == candidate_product.id),
                    1,
                )
                if candidate_line.quantity >= max(1, int(product_minimum or 1)):
                    qualifying_product_count += 1
            if qualifying_product_count < max(1, int(promotion.minimum_product_quantity or 1)):
                raise HTTPException(
                    status_code=400,
                    detail=f"Đơn hàng chưa đủ số lượng sản phẩm áp dụng cho chương trình {promotion.name}.",
                )

            promo_quantity = 0
            discount = 0
            boxes_per_carton = max(int(product.boxes_per_carton or 1), 1)
            best_reward_value = -1.0
            for rule in promotion.rules:
                if rule.trigger_type in ("QUANTITY", "CARTON"):
                    quantity_unit = getattr(rule, "quantity_unit", "CARTON") or "CARTON"
                    threshold = int(
                        getattr(rule, "min_quantity", None)
                        or rule.min_cartons
                        or rule.min_qty
                        or 1
                    )
                    eligible_quantity = (
                        int(line.quantity // boxes_per_carton)
                        if quantity_unit == "CARTON"
                        else int(line.quantity)
                    )
                    maximum = getattr(rule, "max_quantity", None)
                    if maximum is not None and eligible_quantity > maximum:
                        continue
                    repeats = eligible_quantity // threshold
                else:
                    threshold = float(rule.min_amount or 0)
                    maximum = getattr(rule, "max_amount", None)
                    if maximum is not None and value > maximum:
                        continue
                    repeats = int(value // threshold) if threshold > 0 else 0
                if repeats <= 0:
                    continue
                if rule.reward_type == "FREE_QUANTITY":
                    candidate_reward_products: list[dict[str, Any]] = []
                    candidate_reward_value = 0.0
                    reward_groups = getattr(rule, "reward_product_details", []) or []
                    if reward_groups:
                        for group_index, group in enumerate(reward_groups):
                            if not group:
                                continue
                            reward_detail = group[0]
                            reward_product = db.get(DistributorProduct, int(reward_detail["product_id"]))
                            if reward_product is None:
                                continue
                            reward_unit = str(reward_detail.get("unit") or "BOX")
                            reward_item_quantity = int(reward_detail.get("quantity") or 0) * repeats
                            reward_boxes_per_carton = max(int(reward_product.boxes_per_carton or 1), 1)
                            base_quantity = (
                                reward_item_quantity * reward_boxes_per_carton
                                if reward_unit == "CARTON"
                                else reward_item_quantity
                            )
                            candidate_reward_value += base_quantity * float(reward_product.base_price or 0)
                            candidate_reward_products.append({
                                "product_id": reward_product.id,
                                "product_code": reward_product.sku,
                                "product_name": reward_product.name,
                                "quantity": reward_item_quantity,
                                "unit": reward_unit,
                                "group_index": group_index,
                                "base_quantity": base_quantity,
                            })
                    if candidate_reward_products:
                        candidate_quantity = sum(int(detail["base_quantity"]) for detail in candidate_reward_products)
                    else:
                        free_quantity = int(rule.reward_value or rule.free_quantity) * repeats
                        reward_unit = getattr(rule, "reward_unit", "BOX") or "BOX"
                        candidate_quantity = free_quantity * boxes_per_carton if reward_unit == "CARTON" else free_quantity
                        candidate_reward_value = candidate_quantity * price
                    candidate_discount = 0
                elif rule.reward_type == "DISCOUNT_PERCENT":
                    candidate_quantity = 0
                    pct = min(max(float(rule.reward_value or rule.discount_percent or 0), 0.0), 100.0)
                    candidate_discount = round(value * pct / 100.0, 2)
                    candidate_reward_products = []
                    candidate_reward_value = 0.0
                else:
                    candidate_quantity = 0
                    candidate_discount = float(rule.reward_value or rule.discount_amount) * repeats
                    candidate_reward_products = []
                    candidate_reward_value = 0.0
                reward_value = candidate_reward_value + min(value, candidate_discount)
                if reward_value > best_reward_value:
                    best_reward_value = reward_value
                    promo_quantity = candidate_quantity
                    discount = candidate_discount
                    promotion_reward_products = [
                        {key: value for key, value in detail.items() if key != "base_quantity"}
                        for detail in candidate_reward_products
                    ]
            if best_reward_value < 0:
                raise HTTPException(
                    status_code=400,
                    detail=f"Sản phẩm {product.sku} chưa đạt điều kiện của chương trình {promotion.name}.",
                )
        discount = min(discount, value)
        total_value += value - discount
        dp_unit_clean = (dp_row.unit or "").strip() if dp_row else ""
        unit_name = dp_unit_clean or (product.unit or "").strip() or ""
        raw = {
            "Số đơn hàng gốc": "",
            "Số đơn hàng": order_number,
            "Trạng thái tạo đơn": order_type,
            "orderType": order_type,
            "_order_type": order_type,
            "Mã CTKM": promotion.code if promotion else "",
            "Tên CTKM": promotion.name if promotion else "",
            "Ngày": order_date.strftime("%d/%m/%Y"),
            "Ngày nhập": entry_date.strftime("%d/%m/%Y"),
            "Tuyến bán hàng": sales_route,
            "Mã NVBH": staff_code,
            "Tên NVBH": staff_name,
            "Mã NVGH": delivery_code,
            "Tên NVGH": delivery_name,
            "Mã KH": customer.code,
            "Tên KH": customer.name,
            "Địa chỉ": address,
            "Mã sản phẩm": product.sku,
            "Sản phẩm": product.name,
            "Nhà cung cấp": (product.supplier or "").strip(),
            "ĐVT": unit_name,
            "Số lượng": float(line.quantity),
            "Số thùng": line.cartons if line.cartons is not None else int(line.quantity // max(int(product.boxes_per_carton or 1), 1)),
            "Số hộp": line.boxes if line.boxes is not None else float(line.quantity % max(int(product.boxes_per_carton or 1), 1)),
            "Số lượng KM": promo_quantity,
            "Sản phẩm khuyến mãi": promotion_reward_products,
            "Giá trị": value,
            "Tỉ lệ CK": round(discount / value * 100, 2) if value and discount else "",
            "Số tiền CK": discount if discount else "",
            "Đơn giá": price,
            "Thời gian xác nhận giao hàng": "",
            "Ngày đơn hàng gốc": "",
            "Ghi chú": note,
            "promotion_id": promotion.id if promotion else None,
            "Người thực hiện": actor,
            "performedBy": actor,
            "_manual_order": True,
            **({"Mã NPP": distributor_code} if distributor_code else {}),
        }
        snapshots.append(VinamilkOrderSnapshot(
            remote_key=hashlib.sha256(f"MANUAL|{order_number}|{product.sku}|{line_idx}".encode()).hexdigest(),
            order_number=order_number,
            customer_code=customer.code,
            customer_name=customer.name,
            product_code=product.sku,
            product_name=product.name,
            status=MANUAL_ORDER_STATUS,
            processing_status=MANUAL_ORDER_STATUS,
            performed_by=actor,
            distributor_code=(distributor_code or "").strip().upper() or None,
            sync_source="TỰ TẠO",
            is_synthetic=True,
            order_created_date=order_date,
            delivery_date=delivery_date,
            synced_from=order_date,
            synced_to=order_date,
            synced_at=now,
            raw_payload=raw,
        ))

    summary = {
        "order_number": order_number,
        "customer_code": customer.code,
        "line_count": len(payload.lines),
        "total_value": total_value,
        "performed_by": actor,
    }
    return snapshots, summary


def _evaluate_store_credit_limit(
    db: Session,
    customer_code: str | None,
    order_amount: float,
) -> dict[str, Any]:
    """Check Store credit limit against active ledger debt for Soft Block + Approval."""
    code = (customer_code or "").strip()
    if not code:
        return {"exceeded": False, "credit_limit": None, "current_debt": 0.0, "remaining_credit": None, "excess_amount": 0.0, "store_id": None}

    from app.models.customer import Store
    from app.crud.debt_ledger import get_store_balance

    store = db.scalar(select(Store).where(func.upper(Store.code) == code.upper()))
    if not store:
        cust = db.scalar(select(Customer).where(func.upper(Customer.code) == code.upper()))
        if cust and getattr(cust, "store_id", None):
            store = db.get(Store, cust.store_id)
    if not store:
        return {"exceeded": False, "credit_limit": None, "current_debt": 0.0, "remaining_credit": None, "excess_amount": 0.0, "store_id": None}

    current_debt = round(float(get_store_balance(db, store.id) or 0.0), 2)
    limit_val = float(store.credit_limit) if store.credit_limit is not None else None
    if limit_val is None or limit_val <= 0:
        return {
            "exceeded": False,
            "credit_limit": limit_val,
            "current_debt": current_debt,
            "remaining_credit": None,
            "excess_amount": 0.0,
            "store_id": store.id,
            "store_name": store.name,
        }

    projected = round(current_debt + max(0.0, float(order_amount or 0.0)), 2)
    excess = round(max(0.0, projected - limit_val), 2)
    return {
        "exceeded": excess > 0.01,
        "credit_limit": limit_val,
        "current_debt": current_debt,
        "remaining_credit": round(max(0.0, limit_val - current_debt), 2),
        "excess_amount": excess,
        "store_id": store.id,
        "store_name": store.name,
    }


def _create_manual_order(
    db: Session,
    payload: ManualOrderRequest,
    performed_by: str | None = None,
    current_employee: Employee | None = None,
    distributor_code: str | None = None,
) -> dict[str, Any]:
    """Tạo đơn hàng tự tạo (không từ DMS), lưu cùng bảng snapshot để hiển thị chung danh sách Đơn hàng.

    NVBH mặc định là nhân viên gắn với tài khoản đang đăng nhập (nếu không truyền staff_code).
    """
    from app.services.accounting_period_service import ensure_period_not_locked

    order_date = payload.order_date or date.today()
    ensure_period_not_locked(db, order_date, action_label="tạo đơn hàng thủ công")
    _lock_manual_order_sequence(db, order_date)
    order_number = _next_manual_order_number(db, order_date)
    snapshots, summary = _build_manual_order_snapshots(
        db,
        payload,
        order_number=order_number,
        performed_by=performed_by,
        current_employee=current_employee,
        distributor_code=distributor_code,
    )
    credit_check = _evaluate_store_credit_limit(db, summary.get("customer_code"), float(summary.get("total_value") or 0.0))
    if credit_check["exceeded"]:
        for snap in snapshots:
            snap.credit_approval_status = "PENDING_APPROVAL"
            snap.credit_excess_amount = credit_check["excess_amount"]
        summary["credit_approval_status"] = "PENDING_APPROVAL"
        summary["credit_warning"] = credit_check
    else:
        summary["credit_approval_status"] = "NONE"
        summary["credit_warning"] = credit_check

    db.add_all(snapshots)

    # Nếu là đơn 002-Dương Số: tự động ghi đối ứng +SL Dương kho vào Sổ Âm_Dương NVBH
    if (payload.order_type or "").strip() == "002-Dương Số":
        ad_ds_num = _next_unique_snapshot_order_number(db, f"AD-DS-{order_number}")
        staff_c = (payload.staff_code or (current_employee.code if current_employee else "") or "").strip()
        staff_n = (payload.staff_name or (current_employee.name if current_employee else "") or "").strip()
        actor_ds = f"{staff_c} - {staff_n}".strip(" -") or (performed_by or "Hệ thống")
        ad_cust_code = f"AMDUONG-{staff_c}" if staff_c else "AMDUONG"
        ad_cust_name = f"NVBH: {actor_ds} — Xuất Dương số ({order_number})"
        now_ds = datetime.now(timezone.utc)
        for idx_s, s in enumerate(snapshots):
            s_raw = dict(s.raw_payload) if isinstance(s.raw_payload, dict) else {}
            qty_pos = round(abs(float(s_raw.get("Số lượng") or 0)), 4)
            val_pos = round(abs(float(s_raw.get("Giá trị") or 0)) - abs(float(s_raw.get("Số tiền CK") or 0)), 2)
            s_raw["Số đơn hàng"] = ad_ds_num
            s_raw["orderNumber"] = ad_ds_num
            s_raw["orderNo"] = ad_ds_num
            s_raw["Mã KH"] = ad_cust_code
            s_raw["customerCode"] = ad_cust_code
            s_raw["Tên KH"] = ad_cust_name
            s_raw["customerName"] = ad_cust_name
            s_raw["orderStatus"] = "Đơn Âm_Dương"
            s_raw["status"] = "Đơn Âm_Dương"
            s_raw["_is_variance_order"] = True
            s_raw["_variance_mode"] = "POSITIVE_ADVANCE"
            s_raw["_variance_qty"] = qty_pos
            s_raw["_variance_promo_qty"] = 0.0
            s_raw["_variance_amount"] = val_pos
            s_raw["Lượng Âm_Dương"] = qty_pos
            s_raw["Người thực hiện"] = actor_ds
            s_raw["performedBy"] = actor_ds
            db.add(
                VinamilkOrderSnapshot(
                    remote_key=hashlib.sha256(f"MANUAL_DS_AD|{ad_ds_num}|{idx_s}".encode()).hexdigest(),
                    order_number=ad_ds_num,
                    original_order_number=order_number,
                    customer_code=ad_cust_code,
                    customer_name=ad_cust_name,
                    product_code=s.product_code,
                    product_name=s.product_name,
                    status="Đơn Âm_Dương",
                    processing_status="Đơn Âm_Dương",
                    performed_by=actor_ds,
                    distributor_code=s.distributor_code,
                    sync_source=s.sync_source,
                    is_synthetic=True,
                    order_created_date=order_date,
                    delivery_date=s.delivery_date,
                    synced_from=order_date,
                    synced_to=order_date,
                    synced_at=now_ds,
                    raw_payload=s_raw,
                )
            )
    db.commit()
    if not credit_check["exceeded"]:
        try:
            from app.services.delivery_order_service import auto_create_dos_for_orders
            auto_create_dos_for_orders(
                db,
                [order_number],
                only_recent_days=None,
                performed_by=performed_by or "Hệ thống",
                commit=True,
            )
        except Exception as exc:
            logger.warning("auto_create_dos_for_orders failed for %s: %s", order_number, exc)
    return summary


def _manual_order_in_active_delivery(db: Session, order_number: str) -> bool:
    return db.scalar(
        select(DeliveryRequestOrder.id)
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
        .where(func.upper(DeliveryRequestOrder.order_number) == order_number.upper(), DeliveryRequest.status != "CANCELLED")
        .limit(1)
    ) is not None


def _get_manual_order_detail(db: Session, order_number: str) -> dict[str, Any]:
    target = order_number.strip()
    if not target.upper().startswith(f"{MANUAL_ORDER_PREFIX}-"):
        raise HTTPException(status_code=400, detail="Chỉ hỗ trợ lấy thông tin sửa cho đơn hàng tự tạo.")
    rows = db.scalars(
        select(VinamilkOrderSnapshot)
        .where(
            VinamilkOrderSnapshot.order_number == target,
            VinamilkOrderSnapshot.is_synthetic.is_(True),
        )
        .order_by(VinamilkOrderSnapshot.id.asc())
    ).all()
    if not rows:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy đơn hàng {target}.")
    first = rows[0]
    first_raw = first.raw_payload or {}
    entry_date_raw = str(first_raw.get("Ngày nhập") or "").strip()
    entry_date_iso = first.order_created_date.isoformat() if first.order_created_date else date.today().isoformat()
    if entry_date_raw:
        for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
            try:
                entry_date_iso = datetime.strptime(entry_date_raw, fmt).date().isoformat()
                break
            except ValueError:
                pass
    in_delivery = _manual_order_in_active_delivery(db, target)
    lines: list[dict[str, Any]] = []
    for row in rows:
        raw = row.raw_payload or {}
        lines.append({
            "product_code": row.product_code or str(raw.get("Mã sản phẩm") or ""),
            "quantity": float(raw.get("Số lượng") or 0),
            "cartons": int(raw.get("Số thùng") or 0) if raw.get("Số thùng") is not None else None,
            "boxes": float(raw.get("Số hộp") or 0) if raw.get("Số hộp") is not None else None,
            "promo_quantity": float(raw.get("Số lượng KM") or 0),
            "unit_price": float(raw.get("Đơn giá") or 0),
            "discount_amount": float(raw.get("Số tiền CK") or 0),
            "promotion_id": raw.get("promotion_id"),
        })
    return {
        "order_number": target,
        "customer_code": first.customer_code or str(first_raw.get("Mã KH") or ""),
        "order_type": str(first_raw.get("Trạng thái tạo đơn") or first_raw.get("orderType") or "001-Xuất hàng"),
        "order_date": first.order_created_date.isoformat() if first.order_created_date else date.today().isoformat(),
        "entry_date": entry_date_iso,
        "delivery_date": first.delivery_date.isoformat() if first.delivery_date else (first.order_created_date.isoformat() if first.order_created_date else date.today().isoformat()),
        "sales_route": str(first_raw.get("Tuyến bán hàng") or ""),
        "staff_code": str(first_raw.get("Mã NVBH") or ""),
        "staff_name": str(first_raw.get("Tên NVBH") or ""),
        "delivery_employee_code": str(first_raw.get("Mã NVGH") or ""),
        "delivery_employee_name": str(first_raw.get("Tên NVGH") or ""),
        "note": str(first_raw.get("Ghi chú") or ""),
        "can_edit": not in_delivery,
        "edit_blocked_reason": f"Đơn {target} đã nằm trong yêu cầu xuất hàng, không thể sửa." if in_delivery else None,
        "lines": lines,
    }


def _update_manual_order(
    db: Session,
    order_number: str,
    payload: ManualOrderRequest,
    performed_by: str | None = None,
    current_employee: Employee | None = None,
    distributor_code: str | None = None,
) -> dict[str, Any]:
    target = order_number.strip()
    if not target.upper().startswith(f"{MANUAL_ORDER_PREFIX}-"):
        raise HTTPException(status_code=400, detail="Chỉ sửa được đơn hàng tự tạo.")
    existing = db.scalars(
        select(VinamilkOrderSnapshot)
        .where(
            VinamilkOrderSnapshot.order_number == target,
            VinamilkOrderSnapshot.is_synthetic.is_(True),
        )
    ).all()
    if not existing:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy đơn hàng {target}.")
    if _manual_order_in_active_delivery(db, target):
        raise HTTPException(status_code=400, detail=f"Đơn {target} đã nằm trong yêu cầu xuất hàng, không thể sửa.")

    from app.services.accounting_period_service import ensure_period_not_locked
    ensure_period_not_locked(
        db,
        payload.order_date or existing[0].order_created_date or date.today(),
        action_label=f"sửa đơn hàng {target}",
    )
    existing_dist = (existing[0].raw_payload or {}).get("Mã NPP")
    effective_dist = distributor_code or (str(existing_dist).strip().upper() if existing_dist else None)
    snapshots, summary = _build_manual_order_snapshots(
        db,
        payload,
        order_number=target,
        performed_by=performed_by,
        current_employee=current_employee,
        distributor_code=effective_dist,
    )
    credit_check = _evaluate_store_credit_limit(db, summary.get("customer_code"), float(summary.get("total_value") or 0.0))
    if credit_check["exceeded"]:
        for snap in snapshots:
            snap.credit_approval_status = "PENDING_APPROVAL"
            snap.credit_excess_amount = credit_check["excess_amount"]
        summary["credit_approval_status"] = "PENDING_APPROVAL"
        summary["credit_warning"] = credit_check
    else:
        summary["credit_approval_status"] = "NONE"
        summary["credit_warning"] = credit_check
    db.execute(
        delete(VinamilkOrderSnapshot).where(
            VinamilkOrderSnapshot.order_number == target,
            VinamilkOrderSnapshot.is_synthetic.is_(True),
        )
    )
    db.add_all(snapshots)

    # Nếu là đơn 002-Dương Số: tự động ghi đối ứng +SL Dương kho vào Sổ Âm_Dương NVBH
    if (payload.order_type or "").strip() == "002-Dương Số":
        ad_ds_num = _next_unique_snapshot_order_number(db, f"AD-DS-{order_number}")
        staff_c = (payload.staff_code or (current_employee.code if current_employee else "") or "").strip()
        staff_n = (payload.staff_name or (current_employee.name if current_employee else "") or "").strip()
        actor_ds = f"{staff_c} - {staff_n}".strip(" -") or (performed_by or "Hệ thống")
        ad_cust_code = f"AMDUONG-{staff_c}" if staff_c else "AMDUONG"
        ad_cust_name = f"NVBH: {actor_ds} — Xuất Dương số ({order_number})"
        now_ds = datetime.now(timezone.utc)
        for idx_s, s in enumerate(snapshots):
            s_raw = dict(s.raw_payload) if isinstance(s.raw_payload, dict) else {}
            qty_pos = round(abs(float(s_raw.get("Số lượng") or 0)), 4)
            val_pos = round(abs(float(s_raw.get("Giá trị") or 0)) - abs(float(s_raw.get("Số tiền CK") or 0)), 2)
            s_raw["Số đơn hàng"] = ad_ds_num
            s_raw["orderNumber"] = ad_ds_num
            s_raw["orderNo"] = ad_ds_num
            s_raw["Mã KH"] = ad_cust_code
            s_raw["customerCode"] = ad_cust_code
            s_raw["Tên KH"] = ad_cust_name
            s_raw["customerName"] = ad_cust_name
            s_raw["orderStatus"] = "Đơn Âm_Dương"
            s_raw["status"] = "Đơn Âm_Dương"
            s_raw["_is_variance_order"] = True
            s_raw["_variance_mode"] = "POSITIVE_ADVANCE"
            s_raw["_variance_qty"] = qty_pos
            s_raw["_variance_promo_qty"] = 0.0
            s_raw["_variance_amount"] = val_pos
            s_raw["Lượng Âm_Dương"] = qty_pos
            s_raw["Người thực hiện"] = actor_ds
            s_raw["performedBy"] = actor_ds
            db.add(
                VinamilkOrderSnapshot(
                    remote_key=hashlib.sha256(f"MANUAL_DS_AD|{ad_ds_num}|{idx_s}".encode()).hexdigest(),
                    order_number=ad_ds_num,
                    original_order_number=order_number,
                    customer_code=ad_cust_code,
                    customer_name=ad_cust_name,
                    product_code=s.product_code,
                    product_name=s.product_name,
                    status="Đơn Âm_Dương",
                    processing_status="Đơn Âm_Dương",
                    performed_by=actor_ds,
                    distributor_code=s.distributor_code,
                    sync_source=s.sync_source,
                    is_synthetic=True,
                    order_created_date=order_date,
                    delivery_date=s.delivery_date,
                    synced_from=order_date,
                    synced_to=order_date,
                    synced_at=now_ds,
                    raw_payload=s_raw,
                )
            )
    db.commit()
    if not credit_check["exceeded"]:
        try:
            from app.services.delivery_order_service import (
                auto_create_dos_for_orders,
                sync_draft_dos_from_snapshots,
            )
            sync_draft_dos_from_snapshots(
                db,
                [target],
                performed_by=performed_by or "Hệ thống",
                commit=True,
            )
            auto_create_dos_for_orders(
                db,
                [target],
                only_recent_days=None,
                performed_by=performed_by or "Hệ thống",
                commit=True,
            )
        except Exception as exc:
            logger.warning("DO sync after manual order update failed for %s: %s", target, exc)
    return summary


def _delete_manual_order(db: Session, order_number: str) -> dict[str, Any]:
    target = order_number.strip()
    if not target.upper().startswith(f"{MANUAL_ORDER_PREFIX}-"):
        raise HTTPException(status_code=400, detail="Chỉ xóa được đơn hàng tự tạo.")
    if _manual_order_in_active_delivery(db, target):
        raise HTTPException(status_code=400, detail=f"Đơn {target} đã nằm trong yêu cầu xuất hàng, không thể xóa.")
    result = db.execute(
        delete(VinamilkOrderSnapshot).where(
            VinamilkOrderSnapshot.order_number == target,
            VinamilkOrderSnapshot.is_synthetic.is_(True),
        )
    )
    if not result.rowcount:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy đơn hàng {target}.")
    db.commit()
    return {"deleted_order_number": target, "deleted_lines": result.rowcount}


@router.post("/vinamilk-orders/manual", status_code=201, dependencies=[Depends(require_permission("sales.orders.create", "Tạo đơn hàng thủ công"))])
def create_manual_order(
    payload: ManualOrderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    dist_code = (
        (current_user.distributor.code or "").strip().upper()
        if current_user and getattr(current_user, "distributor", None)
        else None
    )
    return _create_manual_order(
        db,
        payload,
        performed_by=getattr(current_user, "username", None),
        current_employee=resolve_user_employee(db, current_user),
        distributor_code=dist_code,
    )


@router.get("/vinamilk-orders/manual/next-number")
def get_next_manual_order_number(
    order_date: date | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return {"order_number": _next_manual_order_number(db, order_date or date.today())}


@router.get("/vinamilk-orders/manual/{order_number}")
def get_manual_order(
    order_number: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_snapshot_order_in_scope(db, order_number, current_user)
    return _get_manual_order_detail(db, order_number)


@router.put("/vinamilk-orders/manual/{order_number}", dependencies=[Depends(require_permission("sales.orders.update", "Sửa đơn hàng thủ công"))])
def update_manual_order(
    order_number: str,
    payload: ManualOrderRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.core.auth import is_admin_or_accountant_user

    if not is_admin_or_accountant_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Nhân viên bán hàng không được phép sửa đơn hàng. Vui lòng xóa đơn và tạo đơn mới.",
        )
    _ensure_snapshot_order_in_scope(db, order_number, current_user)
    dist_code = _resolve_user_distributor_code(db, current_user)
    return _update_manual_order(
        db,
        order_number,
        payload,
        performed_by=getattr(current_user, "username", None),
        current_employee=resolve_user_employee(db, current_user),
        distributor_code=dist_code,
    )


class BulkDeleteOrderTarget(BaseModel):
    order_number: str = Field(min_length=1)
    distributor_code: str | None = None


class BulkDeleteOrdersRequest(BaseModel):
    orders: list[BulkDeleteOrderTarget] = Field(min_length=1)


def _bulk_delete_orders(db: Session, payload: BulkDeleteOrdersRequest) -> dict[str, Any]:
    targets: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in payload.orders:
        num = (item.order_number or "").strip()
        if not num:
            continue
        dist = (item.distributor_code or "").strip().upper()
        key = (num.upper(), dist)
        if key not in seen:
            seen.add(key)
            targets.append((num, dist))
    if not targets:
        raise HTTPException(status_code=400, detail="Vui lòng chọn ít nhất 1 đơn hàng để xóa.")

    target_upper_nums = sorted({num.upper() for num, _ in targets})
    locked_nums = db.scalars(
        select(DeliveryRequestOrder.order_number)
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
        .where(
            func.upper(DeliveryRequestOrder.order_number).in_(target_upper_nums),
            DeliveryRequest.status != "CANCELLED",
        )
        .distinct()
    ).all()
    if locked_nums:
        locked_list = ", ".join(sorted({str(n) for n in locked_nums if n}))
        raise HTTPException(
            status_code=400,
            detail=f"Không thể xóa vì các đơn sau đã nằm trong yêu cầu xuất hàng: {locked_list}.",
        )

    candidates = db.scalars(
        select(VinamilkOrderSnapshot).where(
            func.upper(VinamilkOrderSnapshot.order_number).in_(target_upper_nums)
        )
    ).all()

    delete_ids: list[int] = []
    deleted_order_numbers: set[str] = set()
    for snap in candidates:
        snap_num_upper = (snap.order_number or "").strip().upper()
        snap_raw = snap.raw_payload if isinstance(snap.raw_payload, dict) else {}
        snap_dist = (
            str(snap_raw.get("Mã NPP") or snap_raw.get("_distributor_code") or "").strip().upper()
            or (snap.performed_by or "").strip().upper()
        )
        matched = False
        for num, dist in targets:
            if snap_num_upper != num.upper():
                continue
            if not dist or snap_dist == dist or (snap.performed_by or "").strip().upper() == dist:
                matched = True
                break
        if matched:
            delete_ids.append(snap.id)
            if snap.order_number:
                deleted_order_numbers.add(snap.order_number)

    if not delete_ids:
        raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng nào khớp để xóa.")

    protected_comp_orders = sorted({
        snap.order_number
        for snap in candidates
        if snap.id in delete_ids
        and snap.order_number
        and (
            (snap.sync_source or "").strip().upper() == "RETURN_COMPENSATION"
            or (snap.processing_status or "").strip() == "Đơn bù/Đã giao"
        )
    })
    if protected_comp_orders:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Không thể xóa tự do Đơn bù/Đã giao ({', '.join(protected_comp_orders)}) "
                "vì đã hạch toán công nợ NVGH."
            ),
        )

    from app.services.accounting_period_service import ensure_period_not_locked
    for snap in candidates:
        if snap.id in delete_ids and snap.order_created_date is not None:
            ensure_period_not_locked(
                db,
                snap.order_created_date,
                distributor_id=_resolve_distributor_id_by_code(db, snap.distributor_code),
                action_label="xóa đơn hàng",
            )

    result = db.execute(
        delete(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.id.in_(delete_ids))
    )
    db.commit()
    return {
        "deleted_orders": sorted(deleted_order_numbers),
        "deleted_count": len(deleted_order_numbers),
        "deleted_lines": result.rowcount or len(delete_ids),
    }


@router.post("/vinamilk-orders/bulk-delete", dependencies=[Depends(require_permission("sales.orders.delete", "Xóa đơn hàng"))])
def bulk_delete_orders(
    payload: BulkDeleteOrdersRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    user_dist_code = _resolve_user_distributor_code(db, current_user)
    if user_dist_code:
        scoped_targets = []
        for target in payload.orders:
            _ensure_snapshot_order_in_scope(db, target.order_number, current_user)
            if target.distributor_code and target.distributor_code.strip().upper() != user_dist_code:
                raise HTTPException(
                    status_code=403,
                    detail="Bạn không có quyền xóa đơn hàng của Nhà phân phối khác.",
                )
            scoped_targets.append(
                target.model_copy(update={"distributor_code": user_dist_code})
            )
        payload = BulkDeleteOrdersRequest(orders=scoped_targets)
    return _bulk_delete_orders(db, payload)


@router.delete("/vinamilk-orders/manual/{order_number}", dependencies=[Depends(require_permission("sales.orders.delete", "Xóa đơn hàng thủ công"))])
def delete_manual_order(
    order_number: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _ensure_snapshot_order_in_scope(db, order_number, current_user)
    result = _delete_manual_order(db, order_number)
    try:
        from app.services.delivery_order_service import cancel_draft_dos_for_order
        cancel_draft_dos_for_order(
            db,
            order_number,
            reason=f"Đơn tự tạo {order_number} đã bị xóa",
            performed_by=getattr(current_user, "username", None),
            commit=True,
        )
    except Exception:
        pass
    return result


@router.get("/vinamilk-orders/allocations/template")
def download_allocation_template():
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Can doi don hang"
    sheet.append(["order_number", "line_key", "product_code", "quantity", "company_code", "distributor_sku"])
    sheet.append(["DH-001", "", "02HD14", 10, "001", "123456"])
    output = BytesIO()
    workbook.save(output)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="mau-can-doi-don-hang.xlsx"'},
    )


@router.post("/vinamilk-orders/allocations/upload")
def upload_order_allocations(
    file: UploadFile = File(...),
    uploaded_by: str | None = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="Vui lòng tải file Excel .xlsx hoặc .xlsm.")
    user_dist_code = _resolve_user_distributor_code(db, current_user)
    try:
        workbook = load_workbook(BytesIO(file.file.read()), read_only=True, data_only=True)
        rows = list(workbook.active.iter_rows(values_only=True))
        if not rows:
            raise ValueError("File Excel không có dữ liệu.")
        headers = [str(value).strip().lower() if value is not None else "" for value in rows[0]]
        required = {"order_number", "product_code", "quantity", "company_code"}
        if not required.issubset(headers):
            raise ValueError("File cần có order_number, product_code, quantity và company_code.")
        comp_stmt = select(Company)
        if getattr(current_user, "distributor_id", None) is not None:
            comp_stmt = comp_stmt.where(Company.distributor_id == current_user.distributor_id)
        companies = {company.code.casefold(): company for company in db.scalars(comp_stmt).all()}
        snap_stmt = select(VinamilkOrderSnapshot)
        if user_dist_code:
            snap_stmt = snap_stmt.where(
                func.upper(func.trim(VinamilkOrderSnapshot.distributor_code)) == user_dist_code
            )
        snapshots = db.scalars(snap_stmt).all()
        by_key: dict[tuple[str, str, str | None], VinamilkOrderSnapshot] = {}
        by_order_product: dict[tuple[str, str], list[VinamilkOrderSnapshot]] = {}
        for snapshot in snapshots:
            order = (snapshot.order_number or "").strip().casefold()
            product = (snapshot.product_code or "").strip().casefold()
            key = (order, product, _line_key(snapshot.raw_payload))
            by_key[key] = snapshot
            by_order_product.setdefault((order, product), []).append(snapshot)
        parsed: list[tuple[VinamilkOrderSnapshot, dict[str, Any]]] = []
        errors: list[str] = []
        totals: dict[int, int] = {}
        for row_number, values in enumerate(rows[1:], start=2):
            data = dict(zip(headers, values))
            if not any(value is not None and str(value).strip() for value in values):
                continue
            order_number = str(data.get("order_number") or "").strip()
            product_code = str(data.get("product_code") or "").strip().upper()
            line_key = str(data.get("line_key") or "").strip() or None
            company_code = str(data.get("company_code") or "").strip().casefold()
            snapshot = by_key.get((order_number.casefold(), product_code.casefold(), line_key)) if line_key else None
            candidates = by_order_product.get((order_number.casefold(), product_code.casefold()), [])
            if snapshot is None and not line_key and len(candidates) == 1:
                snapshot = candidates[0]
            if not snapshot:
                errors.append(f"Dòng {row_number}: không tìm thấy dòng đơn {order_number}/{product_code}.")
                continue
            company = companies.get(company_code)
            if not company:
                errors.append(f"Dòng {row_number}: không tìm thấy công ty {data.get('company_code')}.")
                continue
            try:
                quantity = _quantity(data.get("quantity"))
            except ValueError as exc:
                errors.append(f"Dòng {row_number}: {exc}")
                continue
            parsed.append((snapshot, {"order_number": order_number, "line_key": line_key, "product_code": product_code, "quantity": quantity, "company": company, "distributor_sku": str(data.get("distributor_sku") or "").strip() or None}))
            totals[snapshot.id] = totals.get(snapshot.id, 0) + quantity
        for snapshot_id, total in totals.items():
            snapshot = db.get(VinamilkOrderSnapshot, snapshot_id)
            expected = _quantity(_field(snapshot.raw_payload, ("quantity", "qty")) or 0)
            if total != expected:
                errors.append(f"Đơn {snapshot.order_number}, SKU {snapshot.product_code}: phân bổ {total}, số lượng gốc {expected}.")
        if errors:
            raise ValueError("; ".join(errors[:20]))
        affected = {snapshot.id for snapshot, _ in parsed}
        if affected:
            db.query(VinamilkOrderAllocation).filter(VinamilkOrderAllocation.snapshot_id.in_(affected)).delete(synchronize_session=False)
        for snapshot, item in parsed:
            company = item["company"]
            db.add(VinamilkOrderAllocation(
                snapshot_id=snapshot.id,
                order_number=item["order_number"],
                line_key=item["line_key"],
                product_code=item["product_code"],
                allocated_quantity=item["quantity"],
                company_id=company.id,
                company_code=company.code,
                company_name=company.name,
                distributor_sku=item["distributor_sku"],
                source_file=file.filename,
                uploaded_by=uploaded_by,
            ))
        db.commit()
        return {"uploaded": len(parsed), "orders": len(affected), "replaced": len(affected)}
    except HTTPException:
        db.rollback()
        raise
    except (ValueError, TypeError, InvalidFileException, BadZipFile, OSError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/vinamilk-orders/allocations/bulk-delete")
def bulk_delete_order_allocations(
    payload: AllocationBulkDeleteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Xóa các dòng cân đối upload thủ công.

    Hỗ trợ hai chế độ:
    - Chọn nhiều dòng: truyền ``allocation_ids``.
    - Chọn tất cả: đặt ``delete_all=True`` kèm ``from_date``/``to_date`` để xóa
      toàn bộ dòng cân đối thuộc khoảng ngày đang xem.
    """
    user_dist_code = _resolve_user_distributor_code(db, current_user)
    try:
        if payload.delete_all:
            if not payload.from_date or not payload.to_date:
                raise HTTPException(status_code=400, detail="Cần có from_date và to_date khi xóa toàn bộ.")
            snap_stmt = select(VinamilkOrderSnapshot.id).where(
                VinamilkOrderSnapshot.order_created_date >= payload.from_date,
                VinamilkOrderSnapshot.order_created_date <= payload.to_date,
            )
            if user_dist_code:
                snap_stmt = snap_stmt.where(
                    func.upper(func.trim(VinamilkOrderSnapshot.distributor_code)) == user_dist_code
                )
            deleted = db.query(VinamilkOrderAllocation).filter(
                VinamilkOrderAllocation.snapshot_id.in_(snap_stmt)
            ).delete(synchronize_session=False)
        else:
            allocation_ids = sorted({int(item) for item in payload.allocation_ids if item})
            if not allocation_ids:
                raise HTTPException(status_code=400, detail="Chưa chọn dòng cân đối nào để xóa.")
            if user_dist_code:
                allocs = db.scalars(
                    select(VinamilkOrderAllocation).where(VinamilkOrderAllocation.id.in_(allocation_ids))
                ).all()
                for alloc in allocs:
                    _ensure_snapshot_order_in_scope(db, alloc.order_number, current_user)
            deleted = db.query(VinamilkOrderAllocation).filter(
                VinamilkOrderAllocation.id.in_(allocation_ids)
            ).delete(synchronize_session=False)
        db.commit()
        return {"deleted": deleted, "delete_all": payload.delete_all}
    except HTTPException:
        db.rollback()
        raise
    except (ValueError, TypeError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/vinamilk-orders/allocations/{allocation_id}")
def update_order_allocation(
    allocation_id: int,
    payload: AllocationUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Chỉnh sửa một dòng cân đối upload thủ công (số lượng, công ty, SKU NPP, ghi chú)."""
    allocation = db.get(VinamilkOrderAllocation, allocation_id)
    if not allocation:
        raise HTTPException(status_code=404, detail="Không tìm thấy dòng cân đối cần chỉnh sửa.")
    _ensure_snapshot_order_in_scope(db, allocation.order_number, current_user)
    try:
        if payload.company_code is not None:
            company_code = payload.company_code.strip()
            if not company_code:
                raise ValueError("Mã công ty không được để trống.")
            company = db.scalar(select(Company).where(func.lower(Company.code) == company_code.casefold()))
            if not company:
                raise ValueError(f"Không tìm thấy công ty {company_code}.")
            allocation.company_id = company.id
            allocation.company_code = company.code
            allocation.company_name = company.name
        if payload.allocated_quantity is not None:
            allocation.allocated_quantity = _quantity(payload.allocated_quantity)
        if payload.distributor_sku is not None:
            allocation.distributor_sku = payload.distributor_sku.strip() or None
        if payload.note is not None:
            allocation.note = payload.note.strip() or None
        db.commit()
        db.refresh(allocation)
        snapshot = db.get(VinamilkOrderSnapshot, allocation.snapshot_id)
        expected_quantity = _quantity(_field(snapshot.raw_payload, ("quantity", "qty")) or 0) if snapshot else None
        allocated_total = db.scalar(select(func.coalesce(func.sum(VinamilkOrderAllocation.allocated_quantity), 0)).where(
            VinamilkOrderAllocation.snapshot_id == allocation.snapshot_id
        ))
        return {
            "id": allocation.id,
            "snapshot_id": allocation.snapshot_id,
            "order_number": allocation.order_number,
            "product_code": allocation.product_code,
            "allocated_quantity": allocation.allocated_quantity,
            "company_code": allocation.company_code,
            "company_name": allocation.company_name,
            "distributor_sku": allocation.distributor_sku,
            "note": allocation.note,
            "status": allocation.status,
            "expected_quantity": expected_quantity,
            "allocated_total": int(allocated_total or 0),
        }
    except HTTPException:
        db.rollback()
        raise
    except (ValueError, TypeError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# =========================================================================
# TIẾN TRÌNH CHẠY NGẦM & HÀNG ĐỢI XỬ LÝ ĐỒNG BỘ THỜI GIAN THỰC (JOB QUEUE)
# =========================================================================

from app.core.job_queue import job_manager, JobInfo


async def _run_vinamilk_sync_background(job_id: str, form_dict: dict, days: list[date]):
    from app.core.database import SessionLocal
    db = SessionLocal()
    try:
        job_manager.start_job(job_id, f"Khởi tạo kết nối cào dữ liệu {len(days)} ngày từ cổng Vinamilk...")
        session_cookie = read_cookie()
        saved_total = 0
        total_days = len(days)

        for idx, day in enumerate(days, start=1):
            day_str = day.strftime("%d/%m/%Y")
            job_manager.update_progress(
                job_id,
                current_step=idx - 1,
                message=f"Đang đồng bộ ngày {day_str} ({idx}/{total_days})...",
            )
            day_form = {**form_dict, "fromDate": day_str, "toDate": day_str}
            try:
                session_cookie, row_count = await sync_vinamilk_day(db, day_form, day, session_cookie)
                saved_total += row_count
                job_manager.update_progress(
                    job_id,
                    current_step=idx,
                    message=f"Đã lưu ngày {day_str} (+{row_count} đơn, tổng cộng {saved_total} đơn).",
                )
            except Exception as day_exc:
                db.rollback()
                job_manager.update_progress(
                    job_id,
                    current_step=idx,
                    message=f"Ngày {day_str} gặp sự cố: {day_exc}",
                )

        job_manager.set_success(
            job_id,
            result_summary={"saved_total": saved_total, "days_total": total_days},
            message=f"Đồng bộ hoàn tất! Đã lưu {saved_total} dòng đơn hàng từ Vinamilk DMS.",
        )
    except Exception as exc:
        db.rollback()
        job_manager.set_failed(job_id, str(exc))
    finally:
        db.close()


@router.post("/vinamilk/async")
async def trigger_sync_async(request: VinamilkSearchRequest):
    """Kích hoạt cào đơn Vinamilk vào Hàng Đợi Ngầm (Queue) - phản hồi 0ms không làm đơ trang."""
    form = request.model_dump()
    form["page"] = str(form["page"])
    form["rows"] = str(form["rows"])
    from_date = _date_value(request.fromDate)
    to_date = _date_value(request.toDate)

    try:
        days = list(iter_inclusive_dates(from_date, to_date))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    title = f"Đồng bộ đơn Vinamilk ({from_date:%d/%m} → {to_date:%d/%m})"
    job = job_manager.create_job(
        job_type="SYNC_VINAMILK",
        title=title,
        total_steps=len(days),
    )

    # Đưa tác vụ vào hàng đợi ngầm asyncio
    asyncio.create_task(_run_vinamilk_sync_background(job.id, form, days))

    return {
        "job_id": job.id,
        "status": "RUNNING",
        "title": job.title,
        "total_days": len(days),
        "message": "Đã đưa tiến trình cào đơn vào hàng đợi xử lý ngầm thành công.",
    }


@router.get("/jobs/active", response_model=list[JobInfo])
def get_active_sync_jobs():
    """Lấy danh sách các tiến trình ngầm đang xử lý hoặc vừa hoàn tất để hiển thị % tiến độ."""
    return job_manager.list_active_jobs()


@router.get("/jobs/{job_id}", response_model=JobInfo)
def get_sync_job_status(job_id: str):
    """Kiểm tra chi tiết % tiến độ của một tác vụ ngầm."""
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy tác vụ.")
    return job


@router.get("/vinamilk-orders/customer-credit-status")
def get_customer_credit_status(
    customer_code: str = Query(..., min_length=1),
    order_amount: float = Query(default=0.0, ge=0.0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Trả về hạn mức công nợ & dư nợ hiện tại của khách hàng để hiển thị cảnh báo lúc bấm đơn."""
    return _evaluate_store_credit_limit(db, customer_code, order_amount)


@router.get("/vinamilk-orders/credit-approvals")
def list_credit_approval_orders(
    status_filter: str = Query(default="PENDING_APPROVAL"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    """Danh sách các đơn hàng vượt hạn mức đang chờ Quản lý/Kế toán duyệt."""
    user_dist_code = _resolve_user_distributor_code(db, current_user)
    credit_stmt = (
        select(VinamilkOrderSnapshot)
        .where(VinamilkOrderSnapshot.credit_approval_status == status_filter.strip().upper())
        .order_by(VinamilkOrderSnapshot.synced_at.desc())
    )
    if user_dist_code:
        credit_stmt = credit_stmt.where(
            func.upper(VinamilkOrderSnapshot.distributor_code) == user_dist_code
        )
    rows = db.scalars(credit_stmt).all()
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        onum = (row.order_number or "").strip()
        if not onum:
            continue
        raw = row.raw_payload or {}
        line_val = float(raw.get("Thành tiền") or raw.get("Giá trị") or 0.0)
        entry = grouped.get(onum)
        if not entry:
            grouped[onum] = {
                "order_number": onum,
                "customer_code": row.customer_code,
                "customer_name": row.customer_name,
                "order_date": row.order_created_date.isoformat() if row.order_created_date else None,
                "performed_by": row.performed_by,
                "credit_approval_status": row.credit_approval_status,
                "credit_excess_amount": float(row.credit_excess_amount or 0.0),
                "credit_approval_note": row.credit_approval_note,
                "credit_approved_by": row.credit_approved_by,
                "credit_approved_at": row.credit_approved_at.isoformat() if row.credit_approved_at else None,
                "total_amount": round(line_val, 2),
                "line_count": 1,
            }
        else:
            entry["total_amount"] = round(entry["total_amount"] + line_val, 2)
            entry["line_count"] += 1
    return list(grouped.values())


@router.post("/vinamilk-orders/{order_number}/credit-approve")
def review_credit_approval_order(
    order_number: str,
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Duyệt hoặc Từ chối đơn hàng vượt hạn mức công nợ. Nếu duyệt sẽ tự động sinh DO."""
    target = order_number.strip()
    _ensure_snapshot_order_in_scope(db, target, current_user)
    decision = str(payload.get("decision") or "APPROVE").strip().upper()
    if decision not in ("APPROVE", "REJECT"):
        raise HTTPException(status_code=400, detail="decision phải là APPROVE hoặc REJECT.")
    note = str(payload.get("note") or "").strip() or None

    rows = db.scalars(
        select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.order_number == target)
    ).all()
    if not rows:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy đơn hàng {target}.")

    now = datetime.utcnow()
    actor = getattr(current_user, "username", None) or "admin"
    new_status = "APPROVED" if decision == "APPROVE" else "REJECTED"
    for r in rows:
        r.credit_approval_status = new_status
        r.credit_approval_note = note
        r.credit_approved_by = actor
        r.credit_approved_at = now
    db.commit()

    created_dos = []
    if new_status == "APPROVED":
        try:
            from app.services.delivery_order_service import auto_create_dos_for_orders
            dos = auto_create_dos_for_orders(
                db,
                [target],
                only_recent_days=None,
                performed_by=actor,
                commit=True,
            )
            created_dos = [d.code for d in dos]
        except Exception as exc:
            logger.warning("auto_create_dos_for_orders after credit approve failed for %s: %s", target, exc)

    return {
        "order_number": target,
        "credit_approval_status": new_status,
        "credit_approved_by": actor,
        "credit_approved_at": now.isoformat(),
        "credit_approval_note": note,
        "created_delivery_orders": created_dos,
    }


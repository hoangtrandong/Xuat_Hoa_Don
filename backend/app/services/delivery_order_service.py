"""Service quản lý Lệnh Giao Hàng (DO), Gộp DO Tổng theo Cửa hàng, Tách DO & Xếp DO lên Chuyến xe."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
import logging
import math
import re
from typing import Any
from uuid import uuid4

logger = logging.getLogger(__name__)

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.quantity import split_carton_qty
from app.crud import delivery_request as dr_crud
from app.crud.delivery_request import _fefo_picks
from app.crud.npp import NppDirectory, canonical_product_id
from app.models.customer import Customer, Store
from app.models.employee import Employee
from app.models.finance import DeliveryReturn
from app.models.inventory import (
    DeliveryOrder,
    DeliveryOrderItem,
    DeliveryOrderSource,
    DeliveryRequest,
    DeliveryRequestOrder,
    DeliveryRequestOrderItem,
    Warehouse,
)
from app.models.product import DistributorProduct, InvoiceProduct
from app.models.vinamilk import VinamilkOrderReplacement, VinamilkOrderSnapshot
from app.schemas.delivery_request import (
    DeliveryRequestCreate,
    DeliveryRequestEmployeeSummaryCreate,
    DeliveryRequestItemCreate,
    DeliveryRequestOrderCreate,
    DeliveryRequestOrderItemCreate,
)

VALID_DO_STATUSES = {
    "DRAFT",
    "ASSIGNED",
    "IN_TRANSIT",
    "DELIVERED",
    "PARTIAL_DELIVERED",
    "FAILED",
    "CANCELLED",
    "OFFSET",
}


def _do_code(prefix: str = "DO") -> str:
    return f"{prefix}-{datetime.utcnow():%y%m%d%H%M%S}-{uuid4().hex[:4].upper()}"


def _to_decimal(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    try:
        return Decimal(str(value).replace(",", "").strip())
    except Exception:
        return Decimal("0")


def _snapshot_line_metrics(snap: VinamilkOrderSnapshot) -> tuple[int, int, int, Decimal, Decimal, Decimal]:
    """Trả về (sale_qty, promo_qty, total_qty, gross_amount, discount_amount, net_amount)."""
    payload = snap.raw_payload if isinstance(snap.raw_payload, dict) else {}
    sale_d = _to_decimal(
        next((payload[k] for k in ("Số lượng", "quantity", "qty") if payload.get(k) not in (None, "")), 0)
    )
    promo_d = _to_decimal(
        next((payload[k] for k in ("Số lượng KM", "promotionQuantity", "freeQuantity") if payload.get(k) not in (None, "")), 0)
    )
    gross_d = _to_decimal(
        next((payload[k] for k in ("Giá trị", "totalValue", "amount") if payload.get(k) not in (None, "")), 0)
    )
    disc_d = _to_decimal(
        next((payload[k] for k in ("Số tiền CK", "discountAmount", "discount", "Tiền chiết khấu") if payload.get(k) not in (None, "")), 0)
    )
    sale_qty = max(0, int(round(float(sale_d))))
    promo_qty = max(0, int(round(float(promo_d))))
    total_qty = sale_qty + promo_qty
    gross = max(Decimal("0"), gross_d)
    disc = max(Decimal("0"), disc_d)
    net = max(Decimal("0"), gross - disc)
    return sale_qty, promo_qty, total_qty, gross, disc, net


def _snapshot_qty_amount(snap: VinamilkOrderSnapshot) -> tuple[int, Decimal]:
    _, _, total_qty, _, _, net = _snapshot_line_metrics(snap)
    return total_qty, net


def _eager_do_query():
    return select(DeliveryOrder).options(
        selectinload(DeliveryOrder.store),
        selectinload(DeliveryOrder.employee),
        selectinload(DeliveryOrder.delivery_request),
        selectinload(DeliveryOrder.sources),
        selectinload(DeliveryOrder.items)
        .selectinload(DeliveryOrderItem.product)
        .selectinload(DistributorProduct.invoice_product),
    )


def _resolve_bpc(
    dp: DistributorProduct | None,
    prod: DistributorProduct | None = None,
    item_bpc: int | None = None,
) -> int:
    """Lấy quy cách thùng (SL/Thùng) duy nhất từ bảng distributor_products (Sản phẩm DMS).
    Không fallback sang bảng products hay nguồn khác."""
    val = getattr(dp, "boxes_per_carton", None) if dp else None
    if val and int(val) > 1:
        return int(val)
    return 1


def _enrich_dos_with_invoice_products(db: Session, dos: list[DeliveryOrder]) -> list[DeliveryOrder]:
    """Bổ sung tên/mã SP XHĐ & quy cách Thùng/Hộp từ bảng DistributorProduct (Sản phẩm DMS) cho các DO."""
    if not dos:
        return dos
    skus: set[str] = set()
    for d in dos:
        for it in d.items or []:
            s = (it.sku or "").strip().upper()
            if s:
                skus.add(s)
    dp_by_sku: dict[str, DistributorProduct] = {}
    if skus:
        for dp in db.scalars(
            select(DistributorProduct)
            .options(selectinload(DistributorProduct.invoice_product))
            .where(func.upper(DistributorProduct.distributor_sku).in_(skus))
        ).all():
            k = (dp.distributor_sku or "").strip().upper()
            if k and (k not in dp_by_sku or dp.invoice_product_id is not None):
                dp_by_sku[k] = dp

    for d in dos:
        for it in d.items or []:
            k = (it.sku or "").strip().upper()
            dp = dp_by_sku.get(k)
            inv_p = dp.invoice_product if (dp and dp.invoice_product) else (
                getattr(it.product, "invoice_product", None) if it.product else None
            )
            if inv_p:
                it._resolved_invoice_product_code = inv_p.code
                it._resolved_invoice_product_name = inv_p.name
                if getattr(inv_p, "unit", None):
                    it._resolved_unit_name = inv_p.unit
            elif dp and dp.invoice_product_code:
                it._resolved_invoice_product_code = dp.invoice_product_code
                it._resolved_invoice_product_name = dp.invoice_product_name or it.product_name
            it._resolved_boxes_per_carton = _resolve_bpc(
                dp,
                it.product,
                it.boxes_per_carton,
            )

    # Phân biệt DO PARTIAL_DELIVERED đã chốt SL (có đơn -TT / PARTIAL_RETURN) vs mới báo giao 1 phần (chờ chốt SL)
    partial_dos = [d for d in dos if d.status == "PARTIAL_DELIVERED"]
    settled_by_source: dict[str, list[str]] = {}
    if partial_dos:
        from app.models.vinamilk import VinamilkOrderReplacement

        partial_src_nums = {
            (s.order_number or "").strip().upper()
            for d in partial_dos
            for s in (d.sources or [])
            if (s.order_number or "").strip()
        }
        if partial_src_nums:
            for rep in db.scalars(
                select(VinamilkOrderReplacement).where(
                    VinamilkOrderReplacement.replacement_type.in_(("SPLIT", "PARTIAL_RETURN"))
                )
            ).all():
                new_num = (rep.new_order_number or "").strip()
                if not new_num:
                    continue
                for old_part in (rep.replaced_order_number or "").split(","):
                    ou = old_part.strip().upper()
                    if ou in partial_src_nums:
                        settled_by_source.setdefault(ou, [])
                        if new_num not in settled_by_source[ou]:
                            settled_by_source[ou].append(new_num)

    for d in dos:
        if d.status == "PARTIAL_DELIVERED":
            matched_new: list[str] = []
            for s in d.sources or []:
                ou = (s.order_number or "").strip().upper()
                for n_ord in settled_by_source.get(ou, []):
                    if n_ord not in matched_new:
                        matched_new.append(n_ord)
            d.settled_order_numbers = matched_new
            d.partial_settled = len(matched_new) > 0
        else:
            d.settled_order_numbers = []
            d.partial_settled = False

    return dos


def _get_do(db: Session, do_id: int) -> DeliveryOrder | None:
    obj = db.scalar(_eager_do_query().where(DeliveryOrder.id == do_id))
    if obj is not None:
        _enrich_dos_with_invoice_products(db, [obj])
    return obj


def _build_customer_store_map(db: Session) -> dict[str, tuple[Customer, Store | None]]:
    customers = db.scalars(select(Customer).options(selectinload(Customer.store))).all()
    mapping: dict[str, tuple[Customer, Store | None]] = {}
    for c in customers:
        if c.code:
            mapping[c.code.strip().upper()] = (c, c.store)
    return mapping


def _build_product_lookup(db: Session) -> dict[str, DistributorProduct]:
    lookup: dict[str, DistributorProduct] = {}
    for p in db.scalars(select(DistributorProduct).order_by(DistributorProduct.id.asc())).all():
        if p.distributor_sku:
            lookup.setdefault(p.distributor_sku.strip().upper(), p)
    return lookup


VN_OFFSET = timedelta(hours=7)


def _vn_today() -> date:
    """Ngày hiện tại theo múi giờ Việt Nam (UTC+7), tránh lệch 1 ngày trong khung 00:00-06:59 trên container UTC."""
    return (datetime.utcnow() + VN_OFFSET).date()


def _build_distributor_id_by_code(db: Session) -> dict[str, int]:
    from app.models.multi_tenant_invoice import Distributor
    mapping: dict[str, int] = {}
    for d in db.scalars(select(Distributor)).all():
        if d.code:
            mapping[d.code.strip().upper()] = d.id
    return mapping


def _store_group_key(store_id: int | None, customer_code: str | None) -> str:
    if store_id is not None:
        return f"STORE:{store_id}"
    return f"CUST:{(customer_code or '').strip().upper()}"


def _do_merge_date(d: DeliveryOrder) -> date:
    """Xác định ngày chuẩn của Lệnh Giao Hàng để làm khóa gộp theo ngày.
    Ưu tiên planned_date; fallback về ngày tạo theo giờ Việt Nam (UTC+7)."""
    if d.planned_date is not None:
        return d.planned_date
    if d.created_at is not None:
        return (d.created_at + VN_OFFSET).date()
    for src in d.sources or []:
        if src.order_date is not None:
            return src.order_date
    return (datetime.utcnow() + VN_OFFSET).date()


def list_delivery_orders(
    db: Session,
    status: str | None = None,
    variance_type: str | None = None,
    approval_status: str | None = None,
    search: str | None = None,
    order_number: str | None = None,
    employee_id: int | None = None,
    store_id: int | None = None,
    route: str | None = None,
    supplier: str | None = None,
    is_master: bool | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    date_field: str = "planned_date",
    include_backlog: bool = True,
    limit: int = 500,
    distributor_id: int | None = None,
) -> list[DeliveryOrder]:
    stmt = _eager_do_query().order_by(DeliveryOrder.created_at.desc(), DeliveryOrder.id.desc())
    if distributor_id is not None:
        stmt = stmt.where(DeliveryOrder.distributor_id == distributor_id)
    if status:
        stmt = stmt.where(DeliveryOrder.status == status.strip().upper())
    else:
        # Không trả về DO đã hủy khi lọc mặc định để tránh chiếm chỗ limit=500
        stmt = stmt.where(DeliveryOrder.status != "CANCELLED")
    if variance_type:
        stmt = stmt.where(DeliveryOrder.variance_type == variance_type.strip().upper())
    if approval_status:
        stmt = stmt.where(DeliveryOrder.approval_status == approval_status.strip().upper())
    if employee_id:
        stmt = stmt.where(DeliveryOrder.employee_id == employee_id)
    if store_id:
        stmt = stmt.where(DeliveryOrder.store_id == store_id)
    if is_master is not None:
        stmt = stmt.where(DeliveryOrder.is_master.is_(is_master))

    order_tokens = [
        tok.strip().upper()
        for tok in re.split(r"[\s,;]+", (order_number or "").strip())
        if tok and tok.strip()
    ]
    if order_tokens:
        token_clauses = []
        for tok in order_tokens:
            like_pat = f"%{tok}%"
            token_clauses.append(
                DeliveryOrder.sources.any(
                    func.upper(DeliveryOrderSource.order_number).like(like_pat)
                )
            )
            token_clauses.append(
                DeliveryOrder.items.any(
                    func.upper(DeliveryOrderItem.source_order_number).like(like_pat)
                )
            )
        stmt = stmt.where(or_(*token_clauses))

    # Khi tìm trực tiếp theo số đơn hàng, bỏ qua khoảng ngày để tìm xuyên toàn bộ lịch sử DO
    if (date_from or date_to) and not order_tokens:
        from sqlalchemy import and_
        date_conditions = []
        if date_field == "created_at":
            vn_offset = timedelta(hours=7)
            if date_from:
                date_conditions.append(
                    DeliveryOrder.created_at >= datetime.combine(date_from, datetime.min.time()) - vn_offset
                )
            if date_to:
                date_conditions.append(
                    DeliveryOrder.created_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()) - vn_offset
                )
        elif date_field == "order_date":
            src_conds = []
            fallback_conds = []
            if date_from:
                src_conds.append(DeliveryOrderSource.order_date >= date_from)
                fallback_conds.append(DeliveryOrder.planned_date >= date_from)
            if date_to:
                src_conds.append(DeliveryOrderSource.order_date <= date_to)
                fallback_conds.append(DeliveryOrder.planned_date <= date_to)
            if src_conds:
                date_conditions.append(
                    or_(
                        DeliveryOrder.sources.any(and_(*src_conds)),
                        and_(~DeliveryOrder.sources.any(), *fallback_conds),
                    )
                )
        else:
            if date_from:
                date_conditions.append(DeliveryOrder.planned_date >= date_from)
            if date_to:
                date_conditions.append(DeliveryOrder.planned_date <= date_to)
        if date_conditions:
            in_range = and_(*date_conditions)
            if include_backlog:
                backlog_statuses = ("DRAFT", "ASSIGNED", "IN_TRANSIT", "PARTIAL_DELIVERED", "FAILED")
                backlog_clause = DeliveryOrder.status.in_(backlog_statuses)
                # Chỉ kéo DO tồn đọng từ ngày <= date_to (tuyệt đối không kéo DO của ngày tương lai vào "Hôm qua")
                if date_to:
                    if date_field == "created_at":
                        backlog_clause = and_(
                            backlog_clause,
                            DeliveryOrder.created_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()) - timedelta(hours=7),
                        )
                    elif date_field == "order_date":
                        backlog_clause = and_(
                            backlog_clause,
                            or_(
                                DeliveryOrder.sources.any(
                                    or_(DeliveryOrderSource.order_date.is_(None), DeliveryOrderSource.order_date <= date_to)
                                ),
                                and_(
                                    ~DeliveryOrder.sources.any(),
                                    or_(DeliveryOrder.planned_date.is_(None), DeliveryOrder.planned_date <= date_to),
                                ),
                            ),
                        )
                    else:
                        backlog_clause = and_(
                            backlog_clause,
                            or_(DeliveryOrder.planned_date.is_(None), DeliveryOrder.planned_date <= date_to),
                        )
                stmt = stmt.where(or_(in_range, backlog_clause))
            else:
                stmt = stmt.where(in_range)
    needs_post_filter = bool(
        (search and search.strip())
        or (supplier and supplier.strip())
        or (route and route.strip())
    )
    rows = db.scalars(stmt.limit(max(limit * 3, 400) if needs_post_filter else limit)).all()
    if route and route.strip():
        route_q = route.strip()
        if route_q == "__NONE__":
            rows = [r for r in rows if not (r.store_route or "").strip()]
        else:
            route_lower = route_q.lower()
            rows = [r for r in rows if (r.store_route or "").strip().lower() == route_lower]
    if supplier and supplier.strip():
        sup_q = supplier.strip().lower()
        rows = [
            r for r in rows
            if any(sup_q in s.lower() for s in r.suppliers)
        ]
    if search and search.strip():
        q = search.strip().lower()
        rows = [
            r for r in rows
            if q in (r.code or "").lower()
            or q in (r.customer_code or "").lower()
            or q in (r.customer_name or "").lower()
            or q in (r.store_name or "").lower()
            or q in (r.store_route or "").lower()
            or q in (r.employee_code or "").lower()
            or q in (r.employee_name or "").lower()
            or q in (r.delivery_request_code or "").lower()
            or any(q in s.lower() for s in r.suppliers)
            or any(q in (s.order_number or "").lower() for s in r.sources)
            or any(q in (it.source_order_number or "").lower() for it in (r.items or []))
        ]
    return _enrich_dos_with_invoice_products(db, rows[:limit])


def _resolve_distributor_code_for_id(db: Session, distributor_id: int | None) -> str | None:
    if distributor_id is None:
        return None
    from app.models.multi_tenant_invoice import Distributor
    code = db.scalar(select(Distributor.code).where(Distributor.id == distributor_id))
    return (code or "").strip().upper() or None


def list_pending_orders_for_do(
    db: Session,
    search: str | None = None,
    limit: int = 80,
    distributor_id: int | None = None,
) -> list[dict[str, Any]]:
    """Tìm các đơn hàng DMS chưa được tạo Lệnh Giao Hàng (DO) hiệu lực."""
    dist_code = _resolve_distributor_code_for_id(db, distributor_id)
    active_do_orders = {
        (num or "").strip().upper()
        for num in db.scalars(
            select(DeliveryOrderSource.order_number)
            .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
            .where(DeliveryOrder.status != "CANCELLED")
        ).all()
        if num
    }

    # Map đơn hàng đã nằm trong DeliveryRequest (nếu có)
    exported_map: dict[str, tuple[str, str | None]] = {}
    dr_rows = db.execute(
        select(
            DeliveryRequestOrder.order_number,
            DeliveryRequest.code,
            DeliveryRequestOrder.employee_code,
        )
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
        .where(DeliveryRequest.status != "CANCELLED")
    ).all()
    for o_num, dr_code, emp_code in dr_rows:
        if o_num:
            exported_map[o_num.strip().upper()] = (dr_code, emp_code)

    stmt = (
        select(VinamilkOrderSnapshot)
        .where(
            VinamilkOrderSnapshot.order_number.is_not(None),
            or_(VinamilkOrderSnapshot.returned.is_(None), VinamilkOrderSnapshot.returned.is_(False)),
            or_(VinamilkOrderSnapshot.status.is_(None), VinamilkOrderSnapshot.status.notin_(("Đơn Âm_Dương", "Đơn bù/Đã giao"))),
            or_(VinamilkOrderSnapshot.processing_status.is_(None), VinamilkOrderSnapshot.processing_status.notin_(("Đơn Âm_Dương", "Đơn bù/Đã giao"))),
            or_(VinamilkOrderSnapshot.sync_source.is_(None), VinamilkOrderSnapshot.sync_source != "RETURN_COMPENSATION"),
        )
        .order_by(VinamilkOrderSnapshot.order_created_date.desc(), VinamilkOrderSnapshot.id.desc())
    )
    if dist_code:
        stmt = stmt.where(func.upper(func.trim(VinamilkOrderSnapshot.distributor_code)) == dist_code)
    if search and search.strip():
        q = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                VinamilkOrderSnapshot.order_number.ilike(q),
                VinamilkOrderSnapshot.customer_code.ilike(q),
                VinamilkOrderSnapshot.customer_name.ilike(q),
            )
        )

    snapshots = db.scalars(stmt.limit(2000)).all()
    cust_store_map = _build_customer_store_map(db)

    grouped: dict[str, dict[str, Any]] = {}
    for snap in snapshots:
        ord_num = (snap.order_number or "").strip()
        if not ord_num or ord_num.upper() in active_do_orders:
            continue
        qty, amt = _snapshot_qty_amount(snap)
        if qty <= 0 and amt <= 0:
            continue
        entry = grouped.get(ord_num)
        if entry is None:
            cc = (snap.customer_code or "").strip().upper()
            cust_obj, store_obj = cust_store_map.get(cc, (None, None))
            payload = snap.raw_payload if isinstance(snap.raw_payload, dict) else {}
            addr = str(payload.get("Địa chỉ") or payload.get("address") or payload.get("customerAddress") or "").strip()
            exp_info = exported_map.get(ord_num.upper())
            entry = {
                "order_number": ord_num,
                "order_date": snap.order_created_date,
                "store_id": store_obj.id if store_obj else None,
                "store_code": store_obj.code if store_obj else None,
                "store_name": store_obj.name if store_obj else None,
                "customer_code": snap.customer_code,
                "customer_name": snap.customer_name or (cust_obj.name if cust_obj else None),
                "customer_address": addr or (store_obj.address if store_obj else None),
                "total_qty": 0,
                "total_amount": 0.0,
                "line_count": 0,
                "already_exported": exp_info is not None,
                "delivery_request_code": exp_info[0] if exp_info else None,
                "employee_code": exp_info[1] if exp_info else None,
            }
            grouped[ord_num] = entry
        entry["total_qty"] += qty
        entry["total_amount"] = round(entry["total_amount"] + float(amt), 2)
        entry["line_count"] += 1

    results = list(grouped.values())
    results.sort(
        key=lambda x: (
            0 if not x["already_exported"] else 1,
            -(x["order_date"].toordinal() if x.get("order_date") else 0),
            x["order_number"],
        )
    )
    return results[:limit]


def list_unregistered_dms_products(
    db: Session,
    days: int = 14,
    distributor_id: int | None = None,
) -> list[dict[str, Any]]:
    """Quét các đơn hàng DMS gần đây (chưa có DO hiệu lực) để phát hiện mã sản phẩm DMS mới
    chưa được đăng ký trong bảng `distributor_products`, giúp cảnh báo người dùng đăng ký kịp thời."""
    cutoff = (datetime.utcnow() + VN_OFFSET).date() - timedelta(days=max(1, min(90, int(days))))
    dist_code = _resolve_distributor_code_for_id(db, distributor_id)

    dp_sku_stmt = select(DistributorProduct.distributor_sku)
    if distributor_id is not None:
        dp_sku_stmt = dp_sku_stmt.where(DistributorProduct.distributor_id == distributor_id)
    registered_skus = {
        (sku or "").strip().upper()
        for sku in db.scalars(dp_sku_stmt).all()
        if sku and sku.strip()
    }

    active_do_orders = {
        (num or "").strip().upper()
        for num in db.scalars(
            select(DeliveryOrderSource.order_number)
            .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
            .where(DeliveryOrder.status != "CANCELLED")
        ).all()
        if num
    }

    snap_stmt = select(VinamilkOrderSnapshot).where(
        VinamilkOrderSnapshot.order_created_date >= cutoff,
        VinamilkOrderSnapshot.product_code.is_not(None),
        func.trim(VinamilkOrderSnapshot.product_code) != "",
    )
    if dist_code:
        snap_stmt = snap_stmt.where(
            func.upper(func.trim(VinamilkOrderSnapshot.distributor_code)) == dist_code
        )
    snaps = db.scalars(snap_stmt).all()

    grouped: dict[str, dict[str, Any]] = {}
    for snap in snaps:
        ord_num = (snap.order_number or "").strip()
        if not ord_num or ord_num.upper() in active_do_orders:
            continue
        if snap.returned is True:
            continue
        st = (snap.status or "").strip().lower()
        if st in ("đã hủy", "hủy", "cancelled", "canceled", "đơn âm_dương", "đơn bù/đã giao"):
            continue
        if (snap.processing_status or "").strip() in ("Đơn Âm_Dương", "Đơn bù/Đã giao"):
            continue
        if (snap.sync_source or "").strip().upper() == "RETURN_COMPENSATION":
            continue

        code = (snap.product_code or "").strip().upper()
        if not code or code in registered_skus:
            continue

        sale_qty, promo_qty, total_qty, gross_amt, _, net_amt = _snapshot_line_metrics(snap)
        if total_qty <= 0:
            continue

        payload = snap.raw_payload if isinstance(snap.raw_payload, dict) else {}
        raw_unit = str(
            payload.get("ĐVT") or payload.get("unitName") or payload.get("unit") or ""
        ).strip()
        raw_supplier = str(
            payload.get("Nguồn đồng bộ") or snap.sync_source or ""
        ).strip()
        unit_price = (
            round(float(gross_amt) / sale_qty, 2)
            if sale_qty > 0
            else (round(float(net_amt) / total_qty, 2) if total_qty > 0 else 0.0)
        )

        entry = grouped.get(code)
        if entry is None:
            entry = {
                "product_code": code,
                "product_name": (snap.product_name or code).strip(),
                "supplier": raw_supplier or None,
                "unit": raw_unit or None,
                "unit_price": unit_price,
                "order_numbers_set": set(),
                "total_qty": 0,
                "latest_order_date": snap.order_created_date,
            }
            grouped[code] = entry
        else:
            if not entry["unit"] and raw_unit:
                entry["unit"] = raw_unit
            if not entry["supplier"] and raw_supplier:
                entry["supplier"] = raw_supplier
            if entry["unit_price"] <= 0 and unit_price > 0:
                entry["unit_price"] = unit_price
            if snap.order_created_date and (
                entry["latest_order_date"] is None or snap.order_created_date > entry["latest_order_date"]
            ):
                entry["latest_order_date"] = snap.order_created_date

        entry["order_numbers_set"].add(ord_num)
        entry["total_qty"] += total_qty

    results: list[dict[str, Any]] = []
    for entry in grouped.values():
        sorted_orders = sorted(entry["order_numbers_set"])
        results.append({
            "product_code": entry["product_code"],
            "product_name": entry["product_name"],
            "supplier": entry["supplier"],
            "unit": entry["unit"],
            "unit_price": entry["unit_price"],
            "order_count": len(sorted_orders),
            "total_qty": entry["total_qty"],
            "order_numbers": sorted_orders[:50],
            "latest_order_date": entry["latest_order_date"],
        })

    results.sort(
        key=lambda x: (
            -(x["latest_order_date"].toordinal() if x.get("latest_order_date") else 0),
            -x["order_count"],
            x["product_code"],
        )
    )
    return results


def create_dos_from_orders(
    db: Session,
    order_numbers: list[str],
    auto_merge_by_store: bool = True,
    planned_date: date | None = None,
    note: str | None = None,
    created_by: str | None = None,
    commit: bool = True,
    distributor_id: int | None = None,
) -> list[DeliveryOrder]:
    """Tạo Lệnh Giao Hàng (DO) từ danh sách số đơn DMS (tùy chọn tự gộp thành DO Tổng theo Cửa hàng)."""
    clean_nums = list(dict.fromkeys(n.strip() for n in order_numbers if n and n.strip()))
    if not clean_nums:
        raise ValueError("Vui lòng chọn ít nhất 1 đơn hàng để tạo Lệnh Giao Hàng.")

    # Kiểm tra trùng DO đang hoạt động
    existing_active = db.scalars(
        select(DeliveryOrderSource.order_number)
        .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
        .where(
            func.upper(DeliveryOrderSource.order_number).in_([n.upper() for n in clean_nums]),
            DeliveryOrder.status != "CANCELLED",
        )
    ).all()
    if existing_active:
        raise ValueError(f"Các đơn hàng sau đã có Lệnh Giao Hàng hiệu lực: {', '.join(sorted(set(existing_active)))}.")

    snapshots = db.scalars(
        select(VinamilkOrderSnapshot).where(
            func.upper(VinamilkOrderSnapshot.order_number).in_([n.upper() for n in clean_nums])
        )
    ).all()
    snaps_by_order: dict[str, list[VinamilkOrderSnapshot]] = defaultdict(list)
    for snap in snapshots:
        if snap.order_number:
            snaps_by_order[snap.order_number.strip().upper()].append(snap)

    missing = [n for n in clean_nums if n.upper() not in snaps_by_order]
    if missing:
        raise ValueError(f"Không tìm thấy dữ liệu đơn hàng: {', '.join(missing)}.")

    comp_orders = [
        n
        for n in clean_nums
        if any(
            (s.sync_source or "").strip().upper() == "RETURN_COMPENSATION"
            or (s.processing_status or "").strip() == "Đơn bù/Đã giao"
            or (s.status or "").strip() == "Đơn bù/Đã giao"
            for s in snaps_by_order.get(n.upper(), [])
        )
    ]
    if comp_orders:
        raise ValueError(
            f"Các đơn sau là 'Đơn bù/Đã giao' (đã xuất kho từ đơn gốc), không được tạo Lệnh Giao Hàng (DO) để tránh trừ tồn kho lần 2: {', '.join(comp_orders)}."
        )

    variance_orders = [
        n
        for n in clean_nums
        if any(
            (s.status or "").strip() == "Đơn Âm_Dương"
            or (s.processing_status or "").strip() == "Đơn Âm_Dương"
            for s in snaps_by_order.get(n.upper(), [])
        )
    ]
    if variance_orders:
        raise ValueError(
            f"Không thể tạo Lệnh Giao Hàng cho Đơn Âm_Dương (dòng ghi sổ theo dõi): {', '.join(variance_orders)}."
        )

    cust_store_map = _build_customer_store_map(db)
    product_lookup = _build_product_lookup(db)
    dist_id_by_code = _build_distributor_id_by_code(db)
    directory = NppDirectory(db)

    # Kiểm tra đơn đã xuất kho chưa (để gắn sẵn delivery_request_id nếu có)
    dro_by_order: dict[str, DeliveryRequestOrder] = {}
    for dro in db.scalars(
        select(DeliveryRequestOrder)
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
        .options(selectinload(DeliveryRequestOrder.request))
        .where(
            func.upper(DeliveryRequestOrder.order_number).in_([n.upper() for n in clean_nums]),
            DeliveryRequest.status != "CANCELLED",
        )
    ).all():
        dro_by_order[dro.order_number.strip().upper()] = dro

    prepared_orders: list[dict[str, Any]] = []
    for raw_num in clean_nums:
        snaps = snaps_by_order[raw_num.upper()]
        first = snaps[0]
        canonical_num = first.order_number or raw_num
        cc = (first.customer_code or "").strip().upper()
        cust_obj, store_obj = cust_store_map.get(cc, (None, None))
        payload0 = first.raw_payload if isinstance(first.raw_payload, dict) else {}
        addr = str(payload0.get("Địa chỉ") or payload0.get("address") or payload0.get("customerAddress") or "").strip()

        order_items: list[dict[str, Any]] = []
        total_qty = 0
        total_amt = 0.0
        for snap in snaps:
            sale_qty, promo_qty, qty, gross_amt, disc_amt, net_amt = _snapshot_line_metrics(snap)
            if qty <= 0:
                continue
            code = (snap.product_code or "").strip().upper()
            prod = product_lookup.get(code)
            if not prod:
                raise ValueError(f"Đơn {canonical_num}: mã SP {snap.product_code} chưa tồn tại trong danh mục sản phẩm.")
            dms_sku = (snap.product_code or prod.sku or "").strip()
            dms_name = (snap.product_name or prod.name or "").strip()
            bpc = max(1, int(prod.boxes_per_carton or 1))
            disc_f = round(float(disc_amt), 2)
            net_f = round(float(net_amt), 2)
            gross_f = round(float(gross_amt), 2)
            unit_price = round(gross_f / sale_qty, 2) if sale_qty > 0 else (round(net_f / qty, 2) if qty > 0 else 0.0)
            order_items.append({
                "source_order_number": canonical_num,
                "source_order_line_id": snap.id,
                "product_id": prod.id,
                "sku": dms_sku,
                "product_name": dms_name,
                "boxes_per_carton": bpc,
                "sale_qty": sale_qty,
                "promo_qty": promo_qty,
                "quantity": qty,
                "unit_price": unit_price,
                "discount_amount": disc_f,
                "amount": net_f,
            })
            total_qty += qty
            total_amt = round(total_amt + net_f, 2)

        if not order_items:
            raise ValueError(f"Đơn {canonical_num} không có dòng hàng hóa hợp lệ (số lượng > 0).")

        dro = dro_by_order.get(canonical_num.upper())
        resolved_dist_id = (
            (store_obj.distributor_id if store_obj else None)
            or (cust_obj.distributor_id if cust_obj else None)
            or (dro.request.distributor_id if (dro and dro.request) else None)
            or dist_id_by_code.get((first.distributor_code or "").strip().upper())
            or distributor_id
        )
        prepared_orders.append({
            "order_number": canonical_num,
            "order_date": first.order_created_date,
            "distributor_id": resolved_dist_id,
            "store_id": store_obj.id if store_obj else (dro.store_id if dro else None),
            "customer_code": first.customer_code,
            "customer_name": first.customer_name or (cust_obj.name if cust_obj else None),
            "customer_address": addr or (store_obj.address if store_obj else None),
            "dro": dro,
            "items": order_items,
            "total_qty": total_qty,
            "total_amount": total_amt,
        })

    # Gom nhóm theo Cửa hàng + Ngày nếu auto_merge_by_store=True (chỉ gộp các đơn trong cùng 1 ngày)
    buckets: list[list[dict[str, Any]]] = []
    if auto_merge_by_store:
        by_store: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for po in prepared_orders:
            key = _store_group_key(po["store_id"], po["customer_code"])
            # Không tự gộp chung đơn khác ngày hoặc khác phiếu xuất kho
            date_part = (po["order_date"] or planned_date or _vn_today()).isoformat()
            dr_key = po["dro"].delivery_request_id if po["dro"] else "NONE"
            by_store[f"{key}|DATE:{date_part}|DR:{dr_key}"].append(po)
        buckets = list(by_store.values())
    else:
        buckets = [[po] for po in prepared_orders]

    created_ids: list[int] = []
    now = datetime.utcnow()
    for group in buckets:
        is_master = len(group) >= 2
        lead = group[0]
        lead_dro = lead["dro"]
        initial_status = "DRAFT"
        dr_id = None
        emp_id = None
        emp_code = None
        emp_name = None
        if lead_dro and lead_dro.request:
            dr_id = lead_dro.delivery_request_id
            emp_id = lead_dro.employee_id
            emp_code = lead_dro.employee_code
            emp_name = lead_dro.employee_name
            if lead_dro.request.status == "COMPLETED":
                initial_status = "IN_TRANSIT"
            else:
                initial_status = "ASSIGNED"

        do_obj = DeliveryOrder(
            code=_do_code("DO-M" if is_master else "DO"),
            distributor_id=lead["distributor_id"],
            is_master=is_master,
            store_id=lead["store_id"],
            customer_code=lead["customer_code"],
            customer_name=lead["customer_name"],
            customer_address=lead["customer_address"],
            employee_id=emp_id,
            employee_code=emp_code,
            employee_name=emp_name,
            delivery_request_id=dr_id,
            status=initial_status,
            total_amount=round(sum(p["total_amount"] for p in group), 2),
            total_qty=sum(p["total_qty"] for p in group),
            order_count=len(group),
            planned_date=planned_date or lead["order_date"] or _vn_today(),
            note=note,
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
        db.add(do_obj)
        db.flush()

        for po in group:
            db.add(DeliveryOrderSource(
                delivery_order_id=do_obj.id,
                order_number=po["order_number"],
                delivery_request_order_id=po["dro"].id if po["dro"] else None,
                order_date=po["order_date"],
                customer_code=po["customer_code"],
                customer_name=po["customer_name"],
                amount=po["total_amount"],
                total_qty=po["total_qty"],
            ))
            for it in po["items"]:
                db.add(DeliveryOrderItem(
                    delivery_order_id=do_obj.id,
                    **it,
                ))
        created_ids.append(do_obj.id)

    if commit:
        db.commit()
    else:
        db.flush()
    return [_get_do(db, did) for did in created_ids]


def _do_date_for_field(d: DeliveryOrder, date_field: str = "planned_date") -> date:
    """Lấy ngày của DO theo trường lọc (order_date, created_at theo giờ VN UTC+7, hoặc planned_date)."""
    if date_field == "order_date":
        for src in d.sources or []:
            if src.order_date is not None:
                return src.order_date
    if date_field == "created_at" and d.created_at is not None:
        return (d.created_at + VN_OFFSET).date()
    return _do_merge_date(d)


def list_merge_suggestions(
    db: Session,
    date_from: date | None = None,
    date_to: date | None = None,
    date_field: str = "planned_date",
    distributor_id: int | None = None,
) -> list[dict[str, Any]]:
    """Tự động phát hiện các Cửa hàng đang có >= 2 Lệnh Giao Hàng lẻ có thể gộp thành 1 DO Tổng.
    - Nếu người dùng lọc theo khoảng ngày (date_from / date_to): chỉ xét các DO trong khoảng ngày đó
      và cho phép gộp các DO cùng Cửa hàng trong khoảng ngày đang lọc.
    - Nếu không lọc ngày (Tất cả): tự động tách nhóm gợi ý theo từng ngày để tránh gộp nhầm đơn cũ.
    """
    merge_stmt = (
        _eager_do_query()
        .where(DeliveryOrder.status == "DRAFT")
        .where(DeliveryOrder.is_master.is_(False))
    )
    if distributor_id is not None:
        merge_stmt = merge_stmt.where(DeliveryOrder.distributor_id == distributor_id)
    dos = db.scalars(merge_stmt.order_by(DeliveryOrder.id.asc())).all()
    _enrich_dos_with_invoice_products(db, dos)

    has_date_filter = date_from is not None or date_to is not None
    groups: dict[str, tuple[date, list[DeliveryOrder]]] = {}
    for d in dos:
        key = _store_group_key(d.store_id, d.customer_code)
        if not key or key == "CUST:":
            continue
        do_date = _do_date_for_field(d, date_field)
        if date_from and do_date < date_from:
            continue
        if date_to and do_date > date_to:
            continue
        dr_part = d.delivery_request_id or "NONE"
        if has_date_filter:
            gkey = f"{key}|DR:{dr_part}"
        else:
            gkey = f"{key}|DATE:{do_date.isoformat()}|DR:{dr_part}"
        if gkey not in groups:
            groups[gkey] = (do_date, [])
        else:
            prev_date, prev_list = groups[gkey]
            if do_date > prev_date:
                groups[gkey] = (do_date, prev_list)
        groups[gkey][1].append(d)

    suggestions: list[dict[str, Any]] = []
    for gkey, (merge_date, items) in groups.items():
        if len(items) < 2:
            continue
        first = items[0]
        suggestions.append({
            "group_key": gkey,
            "merge_date": merge_date,
            "store_id": first.store_id,
            "store_name": first.store_name,
            "customer_code": first.customer_code,
            "customer_name": first.customer_name,
            "delivery_order_ids": [d.id for d in items],
            "delivery_order_codes": [d.code for d in items],
            "order_count": sum(int(d.order_count or 1) for d in items),
            "total_qty": sum(int(d.total_qty or 0) for d in items),
            "total_amount": round(sum(float(d.total_amount or 0) for d in items), 2),
            "delivery_orders": [
                {
                    "id": d.id,
                    "code": d.code,
                    "status": d.status,
                    "order_count": int(d.order_count or len(d.sources or []) or 1),
                    "total_qty": int(d.total_qty or 0),
                    "total_amount": round(float(d.total_amount or 0), 2),
                    "planned_date": d.planned_date,
                    "created_at": d.created_at,
                    "orders": [
                        {
                            "order_number": src.order_number,
                            "order_date": src.order_date,
                            "total_qty": int(src.total_qty or 0),
                            "amount": round(float(src.amount or 0), 2),
                        }
                        for src in (d.sources or [])
                    ],
                    "items": [
                        {
                            "source_order_number": item.source_order_number,
                            "sku": item.sku,
                            "product_name": item.product_name,
                            "invoice_product_code": item.invoice_product_code,
                            "invoice_product_name": item.invoice_product_name,
                            "unit_name": item.unit_name,
                            "sale_qty": int(item.sale_qty or 0),
                            "promo_qty": int(item.promo_qty or 0),
                            "quantity": int(item.quantity or 0),
                            "unit_price": round(float(item.unit_price or 0), 2),
                            "discount_amount": round(float(item.discount_amount or 0), 2),
                            "amount": round(float(item.amount or 0), 2),
                        }
                        for item in (d.items or [])
                    ],
                }
                for d in items
            ],
        })
    suggestions.sort(
        key=lambda x: (
            -(x["merge_date"].toordinal() if x.get("merge_date") else 0),
            -x["order_count"],
            -x["total_amount"],
        )
    )
    return suggestions


def merge_delivery_orders(
    db: Session,
    delivery_order_ids: list[int],
    employee_id: int | None = None,
    note: str | None = None,
    performed_by: str | None = None,
) -> DeliveryOrder:
    """Gộp nhiều DO của cùng 1 Cửa hàng / Khách hàng thành 1 DO Tổng (Master DO)."""
    unique_ids = list(dict.fromkeys(delivery_order_ids))
    if len(unique_ids) < 2:
        raise ValueError("Cần chọn ít nhất 2 Lệnh Giao Hàng để gộp thành DO Tổng.")

    dos = db.scalars(
        _eager_do_query()
        .where(DeliveryOrder.id.in_(unique_ids))
        .with_for_update()
    ).all()
    if len(dos) != len(unique_ids):
        raise ValueError("Không tìm thấy đầy đủ các Lệnh Giao Hàng đã chọn.")

    for d in dos:
        if d.status != "DRAFT":
            raise ValueError(
                f"Lệnh {d.code} đang ở trạng thái {d.status}; chỉ được gộp DO đang chờ xếp xe."
            )

    # Kiểm tra cùng Cửa hàng / Khách hàng
    store_keys = {_store_group_key(d.store_id, d.customer_code) for d in dos}
    if len(store_keys) > 1:
        raise ValueError("Chỉ được gộp các Lệnh Giao Hàng thuộc CÙNG 1 Cửa hàng / Khách hàng.")

    # Kiểm tra cùng NPP (multi-tenant)
    dist_ids = {d.distributor_id for d in dos if d.distributor_id is not None}
    if len(dist_ids) > 1:
        raise ValueError("Không thể gộp các Lệnh Giao Hàng thuộc nhiều Nhà phân phối khác nhau.")

    merge_dates = {_do_merge_date(d) for d in dos}

    # Giữ các DO trong cùng nhóm ở cùng một phiếu xuất kho và một NVGH.
    dr_ids_all = {d.delivery_request_id for d in dos}
    if len(dr_ids_all) > 1:
        raise ValueError(
            "Không thể gộp Lệnh Giao Hàng đã xếp xe/xuất kho với Lệnh chưa xếp kho "
            "(hoặc thuộc 2 Phiếu xuất kho khác nhau). Vui lòng gộp trước khi gửi kho hoặc tách riêng chuyến."
        )
    shared_dr_id = next(iter(dr_ids_all), None)

    assigned_emp_ids = {d.employee_id for d in dos if d.employee_id is not None}
    if shared_dr_id is not None:
        if len(assigned_emp_ids) > 1:
            raise ValueError(
                "Các Lệnh Giao Hàng đã xuất kho thuộc nhiều NVGH khác nhau, không thể gộp làm lệch bảng kê giao hàng của từng NVGH."
            )
        if employee_id is not None and assigned_emp_ids and employee_id not in assigned_emp_ids:
            raise ValueError(
                "Không thể đổi NVGH khi gộp các Lệnh Giao Hàng đã xuất kho."
            )

    lead = dos[0]
    target_emp_id = employee_id or lead.employee_id
    target_emp_code = lead.employee_code
    target_emp_name = lead.employee_name
    if target_emp_id:
        emp = db.get(Employee, target_emp_id)
        if emp:
            target_emp_code = emp.code
            target_emp_name = emp.name

    merged_status = "IN_TRANSIT" if any(d.status == "IN_TRANSIT" for d in dos) else (
        "ASSIGNED" if any(d.status == "ASSIGNED" for d in dos) else "DRAFT"
    )
    now = datetime.utcnow()
    master = DeliveryOrder(
        code=_do_code("DO-M"),
        distributor_id=next(iter(dist_ids), lead.distributor_id),
        is_master=True,
        store_id=lead.store_id,
        customer_code=lead.customer_code,
        customer_name=lead.customer_name,
        customer_address=lead.customer_address,
        employee_id=target_emp_id,
        employee_code=target_emp_code,
        employee_name=target_emp_name,
        delivery_request_id=shared_dr_id,
        status=merged_status,
        total_amount=round(sum(float(d.total_amount or 0) for d in dos), 2),
        total_qty=sum(int(d.total_qty or 0) for d in dos),
        order_count=sum(int(d.order_count or len(d.sources) or 1) for d in dos),
        planned_date=max(merge_dates) if merge_dates else (lead.planned_date or date.today()),
        note=note or f"Gộp từ: {', '.join(d.code for d in dos)}",
        created_by=performed_by,
        created_at=now,
        updated_at=now,
    )
    db.add(master)
    db.flush()

    for d in dos:
        for src in d.sources:
            db.add(DeliveryOrderSource(
                delivery_order_id=master.id,
                order_number=src.order_number,
                delivery_request_order_id=src.delivery_request_order_id,
                order_date=src.order_date,
                customer_code=src.customer_code,
                customer_name=src.customer_name,
                amount=src.amount,
                total_qty=src.total_qty,
            ))
        for it in d.items:
            db.add(DeliveryOrderItem(
                delivery_order_id=master.id,
                source_order_number=it.source_order_number,
                source_order_line_id=it.source_order_line_id,
                product_id=it.product_id,
                sku=it.sku,
                product_name=it.product_name,
                boxes_per_carton=it.boxes_per_carton,
                sale_qty=int(it.sale_qty or 0),
                promo_qty=int(it.promo_qty or 0),
                quantity=it.quantity,
                unit_price=it.unit_price,
                discount_amount=float(it.discount_amount or 0),
                amount=it.amount,
            ))
        d.status = "CANCELLED"
        d.note = f"Đã gộp vào DO Tổng {master.code}"
        d.updated_at = now

    db.commit()
    return _get_do(db, master.id)


def unmerge_delivery_order(
    db: Session,
    do_id: int,
    performed_by: str | None = None,
) -> list[DeliveryOrder]:
    """Tách ngược DO Tổng (Master DO) về lại các DO lẻ theo từng đơn hàng con (khi chưa giao xong)."""
    master = db.scalar(_eager_do_query().where(DeliveryOrder.id == do_id).with_for_update())
    if not master:
        raise ValueError("Không tìm thấy Lệnh Giao Hàng.")
    if not master.is_master or len(master.sources) < 2:
        raise ValueError("Chỉ có thể hủy gộp đối với DO Tổng có từ 2 đơn hàng trở lên.")
    if master.status not in ("DRAFT", "ASSIGNED", "IN_TRANSIT"):
        raise ValueError(f"DO Tổng đang ở trạng thái {master.status}, không thể hủy gộp.")

    items_by_order: dict[str, list[DeliveryOrderItem]] = defaultdict(list)
    for it in master.items:
        items_by_order[(it.source_order_number or "").strip().upper()].append(it)

    now = datetime.utcnow()
    new_ids: list[int] = []
    for src in master.sources:
        src_items = items_by_order.get((src.order_number or "").strip().upper(), [])
        child = DeliveryOrder(
            code=_do_code("DO"),
            distributor_id=master.distributor_id,
            is_master=False,
            store_id=master.store_id,
            customer_code=src.customer_code or master.customer_code,
            customer_name=src.customer_name or master.customer_name,
            customer_address=master.customer_address,
            employee_id=master.employee_id,
            employee_code=master.employee_code,
            employee_name=master.employee_name,
            delivery_request_id=master.delivery_request_id,
            status=master.status,
            total_amount=float(src.amount or 0),
            total_qty=int(src.total_qty or 0),
            order_count=1,
            planned_date=master.planned_date,
            note=f"Tách từ DO Tổng {master.code}",
            created_by=performed_by,
            created_at=now,
            updated_at=now,
        )
        db.add(child)
        db.flush()
        db.add(DeliveryOrderSource(
            delivery_order_id=child.id,
            order_number=src.order_number,
            delivery_request_order_id=src.delivery_request_order_id,
            order_date=src.order_date,
            customer_code=src.customer_code,
            customer_name=src.customer_name,
            amount=src.amount,
            total_qty=src.total_qty,
        ))
        for it in src_items:
            db.add(DeliveryOrderItem(
                delivery_order_id=child.id,
                source_order_number=it.source_order_number,
                source_order_line_id=it.source_order_line_id,
                product_id=it.product_id,
                sku=it.sku,
                product_name=it.product_name,
                boxes_per_carton=it.boxes_per_carton,
                sale_qty=int(it.sale_qty or 0),
                promo_qty=int(it.promo_qty or 0),
                quantity=it.quantity,
                unit_price=it.unit_price,
                discount_amount=float(it.discount_amount or 0),
                amount=it.amount,
            ))
        new_ids.append(child.id)

    master.status = "CANCELLED"
    master.note = f"Đã tách lại thành {len(new_ids)} DO lẻ bởi {performed_by or 'Hệ thống'}"
    master.updated_at = now
    db.commit()
    return [_get_do(db, nid) for nid in new_ids]


def split_delivery_order(
    db: Session,
    do_id: int,
    split_items: list[dict[str, Any]],
    variance_type: str = "NORMAL",
    note: str | None = None,
    performed_by: str | None = None,
) -> list[DeliveryOrder]:
    """Tách 1 DO (chưa xếp xe) thành 2 DO nhỏ theo số lượng từng dòng hàng, hỗ trợ tách phần Âm kho (NEGATIVE_HOLD)."""
    normalized_vtype = (variance_type or "NORMAL").strip().upper()
    if normalized_vtype not in ("NORMAL", "NEGATIVE_HOLD"):
        raise ValueError("Loại tách DO không hợp lệ (chỉ hỗ trợ NORMAL hoặc NEGATIVE_HOLD).")

    orig = db.scalar(_eager_do_query().where(DeliveryOrder.id == do_id).with_for_update())
    if not orig:
        raise ValueError("Không tìm thấy Lệnh Giao Hàng.")
    if orig.status != "DRAFT":
        raise ValueError("Chỉ có thể tách Lệnh Giao Hàng khi đang ở trạng thái Mới tạo (chưa xếp xe).")

    item_map = {it.id: it for it in orig.items}
    move_plan: list[tuple[DeliveryOrderItem, int]] = []
    total_move_qty = 0
    for req in split_items:
        it_id = req["item_id"] if isinstance(req, dict) else req.item_id
        mq = int(req["move_qty"] if isinstance(req, dict) else req.move_qty)
        if it_id not in item_map:
            raise ValueError(f"Không tìm thấy dòng sản phẩm #{it_id} trong DO.")
        it = item_map[it_id]
        if mq <= 0 or mq > it.quantity:
            raise ValueError(f"SL tách của {it.sku} ({mq}) phải từ 1 đến {it.quantity}.")
        move_plan.append((it, mq))
        total_move_qty += mq

    if total_move_qty <= 0 or total_move_qty >= int(orig.total_qty or 0):
        raise ValueError("Phải giữ lại ít nhất 1 sản phẩm trên DO gốc và tách ít nhất 1 sản phẩm sang DO mới.")

    now = datetime.utcnow()
    default_note = (
        f"Tách Âm kho từ {orig.code}"
        if normalized_vtype == "NEGATIVE_HOLD"
        else f"Tách từ {orig.code}"
    )
    new_do = DeliveryOrder(
        code=_do_code("DO"),
        distributor_id=orig.distributor_id,
        is_master=False,
        store_id=orig.store_id,
        customer_code=orig.customer_code,
        customer_name=orig.customer_name,
        customer_address=orig.customer_address,
        employee_id=orig.employee_id,
        employee_code=orig.employee_code,
        employee_name=orig.employee_name,
        sales_employee_id=orig.sales_employee_id,
        sales_employee_code=orig.sales_employee_code,
        sales_employee_name=orig.sales_employee_name,
        status="DRAFT",
        variance_type=normalized_vtype,
        approval_status="APPROVED",
        planned_date=orig.planned_date,
        note=note or default_note,
        created_by=performed_by,
        created_at=now,
        updated_at=now,
    )
    db.add(new_do)
    db.flush()

    moved_orders: dict[str, dict[str, Any]] = {}
    new_total_qty = 0
    new_total_amt = 0.0
    for it, mq in move_plan:
        orig_qty = int(it.quantity or 0)
        orig_sale = int(it.sale_qty or 0)
        orig_promo = int(it.promo_qty or 0)
        orig_disc = round(float(it.discount_amount or 0), 2)
        orig_amt = round(float(it.amount or 0), 2)
        unit_p = float(it.unit_price or 0)
        if unit_p <= 0 and orig_qty > 0 and orig_amt > 0:
            unit_p = (orig_amt + orig_disc) / orig_qty

        if mq == orig_qty:
            move_sale = orig_sale
            move_promo = orig_promo
            move_disc = orig_disc
            move_amt = orig_amt
        else:
            ratio = mq / orig_qty if orig_qty > 0 else 0.0
            if orig_sale == 0 and orig_promo > 0:
                move_sale = 0
                move_promo = mq
            elif orig_promo == 0 and orig_sale > 0:
                move_sale = mq
                move_promo = 0
            elif orig_sale + orig_promo > 0:
                move_sale = min(orig_sale, max(0, int(round(orig_sale * ratio))))
                move_promo = min(orig_promo, max(0, mq - move_sale))
                if move_sale + move_promo < mq:
                    move_sale += mq - (move_sale + move_promo)
            else:
                move_sale = mq
                move_promo = 0
            move_disc = round(orig_disc * ratio, 2)
            move_amt = round(orig_amt * ratio, 2)

        db.add(DeliveryOrderItem(
            delivery_order_id=new_do.id,
            source_order_number=it.source_order_number,
            source_order_line_id=it.source_order_line_id,
            product_id=it.product_id,
            sku=it.sku,
            product_name=it.product_name,
            boxes_per_carton=it.boxes_per_carton,
            sale_qty=move_sale,
            promo_qty=move_promo,
            quantity=mq,
            unit_price=round(unit_p, 2),
            discount_amount=move_disc,
            amount=move_amt,
        ))
        new_total_qty += mq
        new_total_amt = round(new_total_amt + move_amt, 2)

        ord_key = it.source_order_number or (orig.sources[0].order_number if orig.sources else orig.code)
        mo = moved_orders.setdefault(ord_key, {"qty": 0, "amt": 0.0})
        mo["qty"] += mq
        mo["amt"] = round(mo["amt"] + move_amt, 2)

        rem_qty = orig_qty - mq
        if rem_qty == 0:
            db.delete(it)
        else:
            it.quantity = rem_qty
            it.sale_qty = max(0, orig_sale - move_sale)
            it.promo_qty = max(0, orig_promo - move_promo)
            it.discount_amount = max(0.0, round(orig_disc - move_disc, 2))
            it.amount = max(0.0, round(orig_amt - move_amt, 2))

    orig_src_by_num = {s.order_number: s for s in orig.sources}
    for ord_num, stat in moved_orders.items():
        ref_src = orig_src_by_num.get(ord_num)
        db.add(DeliveryOrderSource(
            delivery_order_id=new_do.id,
            order_number=ord_num,
            delivery_request_order_id=ref_src.delivery_request_order_id if ref_src else None,
            order_date=ref_src.order_date if ref_src else orig.planned_date,
            customer_code=orig.customer_code,
            customer_name=orig.customer_name,
            amount=stat["amt"],
            total_qty=stat["qty"],
        ))

    new_do.total_qty = new_total_qty
    new_do.total_amount = new_total_amt
    new_do.order_count = len(moved_orders)

    db.flush()
    db.refresh(orig)
    orig.total_qty = sum(int(i.quantity) for i in orig.items)
    orig.total_amount = round(sum(float(i.amount or 0) for i in orig.items), 2)
    orig.updated_at = now

    db.commit()
    return [_get_do(db, orig.id), _get_do(db, new_do.id)]


def _resolve_do_items_to_invoice_products(
    db: Session,
    dos: list[DeliveryOrder],
    warehouse_id: int,
    default_employee_code: str | None = None,
    employee_code_by_id: dict[int, str] | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Quy đổi toàn bộ sản phẩm DMS trên các DO sang Mã & Tên SP XHĐ (InvoiceProduct) để kiểm kho & chạy FEFO."""
    dms_skus = {
        (it.sku or "").strip().upper()
        for d in dos
        for it in d.items
        if it.sku
    }
    wh_obj = db.get(Warehouse, warehouse_id)
    scope_dist_id = wh_obj.distributor_id if wh_obj and wh_obj.distributor_id is not None else next(
        (d.distributor_id for d in dos if d.distributor_id is not None), None
    )
    dp_by_sku: dict[str, DistributorProduct] = {}
    if dms_skus:
        dp_stmt = (
            select(DistributorProduct)
            .options(selectinload(DistributorProduct.invoice_product))
            .where(func.upper(DistributorProduct.distributor_sku).in_(dms_skus))
        )
        if scope_dist_id is not None:
            dp_stmt = dp_stmt.where(DistributorProduct.distributor_id == scope_dist_id)
        dp_rows = db.scalars(dp_stmt).all()
        for dp in dp_rows:
            k = (dp.distributor_sku or "").strip().upper()
            if k and (k not in dp_by_sku or dp.invoice_product_id is not None):
                dp_by_sku[k] = dp

    # Map InvoiceProduct.id -> Product.id đại diện tồn kho (ưu tiên Product có sẵn tồn kho tại warehouse_id)
    inv_prod_ids: set[int] = set()
    for dp in dp_by_sku.values():
        if dp.invoice_product_id:
            inv_prod_ids.add(dp.invoice_product_id)
    for d in dos:
        for it in d.items:
            if it.product and it.product.invoice_product_id:
                inv_prod_ids.add(it.product.invoice_product_id)

    products_by_inv_id: dict[int, list[DistributorProduct]] = defaultdict(list)
    if inv_prod_ids:
        linked_stmt = (
            select(DistributorProduct)
            .where(DistributorProduct.invoice_product_id.in_(inv_prod_ids))
            .order_by(DistributorProduct.id.asc())
        )
        if scope_dist_id is not None:
            linked_stmt = linked_stmt.where(DistributorProduct.distributor_id == scope_dist_id)
        linked_prods = db.scalars(linked_stmt).all()
        for p in linked_prods:
            if p.invoice_product_id:
                products_by_inv_id[p.invoice_product_id].append(p)

    warnings: list[str] = []
    errors: list[str] = []
    warned_skus: set[str] = set()
    grouped: dict[str, dict[str, Any]] = {}

    for d in dos:
        canonical_emp_code = (
            employee_code_by_id.get(int(d.employee_id))
            if (employee_code_by_id and d.employee_id is not None)
            else None
        )
        do_emp_code = (canonical_emp_code or d.employee_code or default_employee_code or "").strip().upper()
        for it in d.items:
            raw_sku = (it.sku or "").strip()
            sku_key = raw_sku.upper()
            dp = dp_by_sku.get(sku_key)
            inv_prod: InvoiceProduct | None = dp.invoice_product if (dp and dp.invoice_product) else None
            conv_num = int(dp.conversion_num or 0) if dp else 1
            conv_den = int(dp.conversion_den or 0) if dp else 1
            if conv_num <= 0 or conv_den <= 0:
                errors.append(f"Mã DMS {raw_sku or '(trống)'} có tỷ lệ quy đổi không hợp lệ.")
                conv_num = conv_den = 1

            if inv_prod is None and it.product and it.product.invoice_product_id:
                inv_prod = db.get(InvoiceProduct, it.product.invoice_product_id)

            raw_qty = int(it.quantity or 0)
            if raw_qty <= 0:
                continue
            dms_unit = ((dp.unit if dp else None) or "").strip().lower()
            inv_unit = ((inv_prod.unit_name if inv_prod else None) or "").strip().lower()
            is_dms_carton = any(k in dms_unit for k in ("thùng", "thung", "carton", "ctn", "lốc", "loc", "dây", "day", "bịch", "bich"))
            same_base_unit = bool(dms_unit and inv_unit and dms_unit == inv_unit)
            if (
                is_dms_carton
                and inv_unit
                and not same_base_unit
                and conv_num == conv_den
            ):
                errors.append(
                    f"Mã DMS {raw_sku} dùng đơn vị thùng nhưng chưa khai báo tỷ lệ quy đổi sang {inv_prod.unit_name}."
                )
            should_convert = conv_num != conv_den and not same_base_unit and (is_dms_carton or conv_den > conv_num)
            converted_qty = (
                max(1, math.ceil(raw_qty * conv_num / conv_den))
                if should_convert
                else raw_qty
            )

            if inv_prod is not None:
                # Chọn Product.id có tồn kho khả dụng lớn nhất trong nhóm sản phẩm gắn với InvoiceProduct này
                candidates = products_by_inv_id.get(inv_prod.id, [])
                stock_prod_id = it.product_id
                if candidates:
                    best_pid = candidates[0].id
                    best_avail = -1
                    for cand in candidates:
                        av = dr_crud.available_for_product(db, warehouse_id, cand.id)
                        if av > best_avail:
                            best_avail = av
                            best_pid = cand.id
                    stock_prod_id = best_pid
                gkey = f"INV:{inv_prod.id}"
                bucket = grouped.get(gkey)
                if bucket is None:
                    bpc = _resolve_bpc(dp)
                    inv_unit_name = (getattr(inv_prod, "unit_name", None) or "").strip() or None
                    dp_unit_name = (getattr(dp, "unit", None) or "").strip() or None
                    unit_name = inv_unit_name or dp_unit_name
                    bucket = {
                        "product_id": stock_prod_id,
                        "invoice_product_id": inv_prod.id,
                        "sku": inv_prod.code,
                        "product_name": inv_prod.name,
                        "unit_name": unit_name,
                        "mapped_to_invoice_product": True,
                        "source_dms_skus": [],
                        "boxes_per_carton": bpc,
                        "quantity": 0,
                        "employee_allocations": {},
                    }
                    grouped[gkey] = bucket
                bucket["quantity"] += converted_qty
                if do_emp_code:
                    bucket["employee_allocations"][do_emp_code] = (
                        bucket["employee_allocations"].get(do_emp_code, 0) + converted_qty
                    )
                if raw_sku and raw_sku not in bucket["source_dms_skus"]:
                    bucket["source_dms_skus"].append(raw_sku)
            else:
                if raw_sku and sku_key not in warned_skus:
                    warned_skus.add(sku_key)
                    warnings.append(f"Mã DMS {raw_sku} ({it.product_name}) chưa được gán vào Mã SP XHĐ.")
                gkey = f"RAW:{it.product_id}"
                bucket = grouped.get(gkey)
                if bucket is None:
                    bpc = _resolve_bpc(dp)
                    raw_unit_name = (getattr(dp, "unit", None) or "").strip() or None
                    bucket = {
                        "product_id": it.product_id,
                        "invoice_product_id": None,
                        "sku": raw_sku or (it.product.sku if it.product else str(it.product_id)),
                        "product_name": it.product_name or (it.product.name if it.product else ""),
                        "unit_name": raw_unit_name,
                        "mapped_to_invoice_product": False,
                        "source_dms_skus": [raw_sku] if raw_sku else [],
                        "boxes_per_carton": bpc,
                        "quantity": 0,
                        "employee_allocations": {},
                    }
                    grouped[gkey] = bucket
                bucket["quantity"] += converted_qty
                if do_emp_code:
                    bucket["employee_allocations"][do_emp_code] = (
                        bucket["employee_allocations"].get(do_emp_code, 0) + converted_qty
                    )

    return list(grouped.values()), warnings, errors


def preview_dispatch_dos(
    db: Session,
    delivery_order_ids: list[int],
    warehouse_id: int,
    employee_id: int | None = None,
) -> dict[str, Any]:
    """Quy đổi sản phẩm trên DO sang Mã SP XHĐ, kiểm tra tồn kho khả dụng, lập kế hoạch FEFO & check công nợ NVGH."""
    unique_ids = list(dict.fromkeys(delivery_order_ids))
    if not unique_ids:
        raise ValueError("Vui lòng chọn ít nhất 1 Lệnh Giao Hàng.")

    dos = db.scalars(_eager_do_query().where(DeliveryOrder.id.in_(unique_ids))).all()
    if len(dos) != len(unique_ids):
        raise ValueError("Không tìm thấy đầy đủ các Lệnh Giao Hàng đã chọn.")

    errors: list[str] = []
    warnings: list[str] = []

    for d in dos:
        if d.status != "DRAFT" or d.delivery_request_id is not None:
            errors.append(f"Lệnh {d.code} đã được xếp xe hoặc không ở trạng thái Mới tạo.")
    missing_route_codes = [
        d.code for d in dos if not (d.store_route or "").strip()
    ]
    if missing_route_codes:
        sample = ", ".join(missing_route_codes[:5])
        more = f" (+{len(missing_route_codes) - 5} lệnh khác)" if len(missing_route_codes) > 5 else ""
        errors.append(
            f"Các DO chưa có tuyến theo cửa hàng: {sample}{more}. Vui lòng gán tuyến cho cửa hàng trước khi yêu cầu xuất kho."
        )

    unassigned_codes = [d.code for d in dos if not d.employee_id]
    if unassigned_codes:
        sample = ", ".join(unassigned_codes[:5])
        more = f" (+{len(unassigned_codes) - 5} lệnh khác)" if len(unassigned_codes) > 5 else ""
        errors.append(
            f"Có {len(unassigned_codes)} Lệnh Giao Hàng chưa được gán nhân viên giao hàng (NVGH): {sample}{more}. Vui lòng gán NVGH trước khi gửi yêu cầu xuất kho."
        )

    total_qty = sum(int(d.total_qty or 0) for d in dos)
    total_amount = round(sum(float(d.total_amount or 0) for d in dos), 2)
    total_orders = sum(int(d.order_count or len(d.sources) or 1) for d in dos)

    resolved_rows, map_warnings, mapping_errors = _resolve_do_items_to_invoice_products(
        db, dos, warehouse_id
    )
    warnings.extend(map_warnings)
    errors.extend(mapping_errors)

    if not resolved_rows:
        errors.append("Không có mặt hàng nào để xuất kho.")

    preview_items: list[dict[str, Any]] = []
    for row in resolved_rows:
        pid = row["product_id"]
        qty = row["quantity"]
        bpc = row["boxes_per_carton"]
        if bpc <= 1:
            warnings.append(
                f"Mã {row['sku']} ({row['product_name']}) chưa đăng ký quy cách (SL/Thùng) tại màn hình Sản phẩm DMS."
            )
        picks, remaining = _fefo_picks(db, warehouse_id, pid, qty)
        avail = dr_crud.available_for_product(db, warehouse_id, pid)
        if remaining > 0:
            errors.append(
                f"SP XHĐ {row['sku']} ({row['product_name']}) thiếu {remaining} đơn vị (yêu cầu {qty}, khả dụng FEFO {qty - remaining})."
            )
        pick_out = []
        for location_id, lot_id, expiry_date, take, strategy in picks:
            from app.models.inventory import InventoryLot, WarehouseLocation
            loc = db.get(WarehouseLocation, location_id) if location_id is not None else None
            lot = db.get(InventoryLot, lot_id) if lot_id is not None else None
            pick_out.append({
                "lot_id": lot_id,
                "location_code": loc.code if loc else None,
                "lot_number": lot.lot_number if lot else None,
                "expiry_date": expiry_date,
                "quantity": take,
                "cartons": take // bpc if bpc > 1 else 0,
                "loose_boxes": take % bpc if bpc > 1 else take,
                "allocation_strategy": strategy,
            })
        preview_items.append({
            "product_id": pid,
            "invoice_product_id": row["invoice_product_id"],
            "sku": row["sku"],
            "product_name": row["product_name"],
            "unit_name": row.get("unit_name"),
            "mapped_to_invoice_product": row["mapped_to_invoice_product"],
            "source_dms_skus": row["source_dms_skus"],
            "boxes_per_carton": bpc,
            "quantity": qty,
            "cartons": qty // bpc if bpc > 1 else 0,
            "loose_boxes": qty % bpc if bpc > 1 else qty,
            "available_quantity": avail,
            "planned_quantity": qty - remaining,
            "shortage_quantity": remaining,
            "picks": pick_out,
        })

    employee_debt = None
    if employee_id:
        emp = db.get(Employee, employee_id)
        if not emp:
            errors.append("Không tìm thấy nhân viên giao hàng (NVGH).")
        else:
            from app.crud.debt_ledger import get_employee_balance
            from app.models.inventory import DeliveryRequestEmployeeSummary

            current_debt = get_employee_balance(db, emp.id)
            pending_debt = float(
                db.scalar(
                    select(func.coalesce(func.sum(DeliveryRequestEmployeeSummary.amount), 0))
                    .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestEmployeeSummary.delivery_request_id)
                    .where(
                        DeliveryRequestEmployeeSummary.employee_id == emp.id,
                        DeliveryRequest.status.in_(("SUBMITTED", "RECEIVED")),
                    )
                )
                or 0.0
            )
            debt_limit = float(emp.debt_limit if emp.debt_limit is not None else 500000000.0)
            projected = round(current_debt + pending_debt + total_amount, 2)
            is_over = projected > debt_limit + 0.01
            if is_over:
                warnings.append(
                    f"NVGH {emp.code} ({emp.name}) dự kiến vượt hạn mức công nợ ({projected:,.0f}đ > {debt_limit:,.0f}đ)."
                )
            employee_debt = {
                "employee_id": emp.id,
                "employee_code": emp.code,
                "employee_name": emp.name,
                "current_debt": round(current_debt, 2),
                "pending_delivery_debt": round(pending_debt, 2),
                "trip_amount": total_amount,
                "projected_debt": projected,
                "debt_limit": debt_limit,
                "is_over_limit": is_over,
            }

    return {
        "warehouse_id": warehouse_id,
        "total_dos": len(dos),
        "total_orders": total_orders,
        "total_qty": total_qty,
        "total_amount": total_amount,
        "items": preview_items,
        "employee_debt": employee_debt,
        "can_submit": len(errors) == 0 and len(preview_items) > 0,
        "errors": errors,
        "warnings": warnings,
    }


def dispatch_dos_to_delivery_request(
    db: Session,
    delivery_order_ids: list[int],
    warehouse_id: int,
    employee_id: int | None = None,
    vehicle_id: int | None = None,
    driver_id: int | None = None,
    route_code: str | None = None,
    note: str | None = None,
    created_by: str | None = None,
    submit_to_warehouse: bool = True,
) -> dict[str, Any]:
    """Xếp danh sách DO (DRAFT) lên Xe & tự động sinh Phiếu Xuất Kho (DeliveryRequest) không cần Excel."""
    unique_ids = list(dict.fromkeys(delivery_order_ids))
    if not unique_ids:
        raise ValueError("Vui lòng chọn ít nhất 1 Lệnh Giao Hàng để xếp xe.")

    dos = db.scalars(
        _eager_do_query()
        .where(DeliveryOrder.id.in_(unique_ids))
        .with_for_update()
    ).all()
    if len(dos) != len(unique_ids):
        raise ValueError("Không tìm thấy đầy đủ các Lệnh Giao Hàng đã chọn.")

    for d in dos:
        if d.status != "DRAFT" or d.delivery_request_id is not None:
            raise ValueError(f"Lệnh {d.code} đã được xếp xe hoặc không ở trạng thái Mới tạo.")
        if (d.variance_type or "NORMAL") == "NEGATIVE_HOLD":
            raise ValueError(
                f"Lệnh {d.code} đang ở trạng thái Âm kho (Chờ giao). Vui lòng mở giao trước khi đẩy xuống kho."
            )
        if (d.approval_status or "APPROVED") != "APPROVED":
            raise ValueError(
                f"Lệnh {d.code} chưa được Admin duyệt xuất Dương kho."
            )

    missing_route_codes = [d.code for d in dos if not (d.store_route or "").strip()]
    if missing_route_codes:
        sample = ", ".join(missing_route_codes[:5])
        more = f" (+{len(missing_route_codes) - 5} lệnh khác)" if len(missing_route_codes) > 5 else ""
        raise ValueError(
            f"Các DO chưa có tuyến theo cửa hàng: {sample}{more}. Vui lòng gán tuyến cho cửa hàng trước khi yêu cầu xuất kho."
        )
    routes_by_key = {
        (d.store_route or "").strip().casefold(): (d.store_route or "").strip()
        for d in dos
    }
    if len(routes_by_key) != 1:
        raise ValueError(
            "Mỗi Phiếu Xuất Kho chỉ được chứa DO thuộc cùng một tuyến. Vui lòng tách DO theo tuyến."
        )
    resolved_route_code = next(iter(routes_by_key.values()))

    unassigned_codes = [d.code for d in dos if not d.employee_id]
    if unassigned_codes:
        sample = ", ".join(unassigned_codes[:5])
        more = f" (+{len(unassigned_codes) - 5} lệnh khác)" if len(unassigned_codes) > 5 else ""
        raise ValueError(
            f"Vui lòng gán nhân viên giao hàng (NVGH) cho tất cả Lệnh Giao Hàng trước khi gửi yêu cầu xuất kho. Chưa gán NVGH: {sample}{more}."
        )

    assigned_emp_ids = {int(d.employee_id) for d in dos if d.employee_id is not None}
    assigned_emps = {
        e.id: e
        for e in db.scalars(select(Employee).where(Employee.id.in_(assigned_emp_ids))).all()
    }
    missing_emp_dos = [d.code for d in dos if d.employee_id not in assigned_emps]
    if missing_emp_dos:
        raise ValueError(
            f"Không tìm thấy nhân viên giao hàng đã gán trên Lệnh: {', '.join(missing_emp_dos[:5])}."
        )

    fallback_emp_id = employee_id or dos[0].employee_id
    emp = assigned_emps.get(fallback_emp_id) or (db.get(Employee, fallback_emp_id) if fallback_emp_id else None)
    if not emp:
        raise ValueError("Không tìm thấy nhân viên giao hàng (NVGH).")

    # 1. Quy đổi toàn bộ SKU trên DO sang Mã SP XHĐ & lập kế hoạch FEFO (Lô / Vị trí / HSD)
    emp_code_by_id = {
        eid: (e.code or "").strip().upper()
        for eid, e in assigned_emps.items()
        if e.code
    }
    resolved_rows, _, mapping_errors = _resolve_do_items_to_invoice_products(
        db,
        dos,
        warehouse_id,
        default_employee_code=emp.code,
        employee_code_by_id=emp_code_by_id,
    )
    if mapping_errors:
        raise ValueError("; ".join(mapping_errors))
    req_items: list[DeliveryRequestItemCreate] = []
    expected_total_by_emp: dict[str, int] = defaultdict(int)
    for row in resolved_rows:
        pid = row["product_id"]
        qty = row["quantity"]
        bpc = max(1, int(row.get("boxes_per_carton") or 1))
        picks, remaining = _fefo_picks(db, warehouse_id, pid, qty)
        if submit_to_warehouse and remaining > 0:
            raise ValueError(
                f"SP XHĐ {row['sku']} ({row['product_name']}) thiếu {remaining} đơn vị tồn kho FEFO."
            )
        planned = [
            {
                "location_id": location_id,
                "lot_id": lot_id,
                "quantity": take,
            }
            for location_id, lot_id, _, take, _ in picks
            if location_id is not None and take > 0
        ]
        emp_allocs_raw: dict[str, int] = row.get("employee_allocations") or {}
        emp_allocs: dict[str, dict[str, int]] = {}
        alloc_sum = 0
        for emp_code_key, emp_qty in emp_allocs_raw.items():
            if emp_qty <= 0:
                continue
            norm_emp_key = emp_code_key.strip().upper()
            emp_allocs[norm_emp_key] = {
                "quantity": emp_qty,
                "cartons": 0 if bpc <= 1 else emp_qty // bpc,
                "boxes": emp_qty if bpc <= 1 else emp_qty % bpc,
            }
            alloc_sum += emp_qty
            expected_total_by_emp[norm_emp_key] += emp_qty
        if not emp_allocs:
            fallback_code = emp.code.strip().upper()
            emp_allocs[fallback_code] = {
                "quantity": qty,
                "cartons": 0 if bpc <= 1 else qty // bpc,
                "boxes": qty if bpc <= 1 else qty % bpc,
            }
            alloc_sum = qty
            expected_total_by_emp[fallback_code] += qty
        # Đối chiếu cứng ERP: tổng phân bổ theo từng NVGH trên mỗi SKU phải bằng đúng SL xuất kho
        if alloc_sum != qty:
            raise ValueError(
                f"Lệch đối chiếu phân bổ NVGH cho SP {row['sku']}: tổng theo NVGH ({alloc_sum}) ≠ SL xuất kho ({qty})."
            )
        req_items.append(
            DeliveryRequestItemCreate(
                product_id=pid,
                quantity=qty,
                employee_allocations=emp_allocs,
                planned_allocations=planned or None,
            )
        )

    # 2. Tạo danh sách DeliveryRequestOrder cho từng đơn hàng con trên các DO (giữ đúng NVGH chuẩn từ bảng Employee)
    req_orders: list[DeliveryRequestOrderCreate] = []
    emp_summary_map: dict[str, dict[str, Any]] = {}
    total_amount = 0.0
    total_qty = sum(int(it.quantity) for it in req_items)
    for d in dos:
        do_emp = assigned_emps[int(d.employee_id)]
        do_emp_id = do_emp.id
        do_emp_code = (do_emp.code or d.employee_code or "").strip().upper()
        do_emp_name = do_emp.name or d.employee_name or do_emp_code
        # Đồng bộ ngược employee_code chuẩn trên DO nếu trước đó bị lệch casing/trống
        if d.employee_code != do_emp_code:
            d.employee_code = do_emp_code
        if d.employee_name != do_emp_name:
            d.employee_name = do_emp_name
        items_by_src: dict[str, list[DeliveryOrderItem]] = defaultdict(list)
        for it in d.items:
            items_by_src[(it.source_order_number or "").strip()].append(it)

        if d.sources:
            for src in d.sources:
                src_items = items_by_src.get(src.order_number.strip(), [])
                order_amt = round(sum(float(i.amount or 0) for i in src_items), 2) if src_items else float(src.amount or 0)
                req_orders.append(DeliveryRequestOrderCreate(
                    source_type="VINAMILK",
                    store_id=d.store_id,
                    order_date=src.order_date or d.planned_date or date.today(),
                    order_number=src.order_number,
                    employee_id=do_emp_id,
                    employee_code=do_emp_code,
                    employee_name=do_emp_name,
                    customer_code=src.customer_code or d.customer_code,
                    customer_name=src.customer_name or d.customer_name,
                    amount=order_amt,
                    order_items=[
                        DeliveryRequestOrderItemCreate(
                            product_id=i.product_id,
                            ordered_qty=int(i.quantity),
                            unit_price=float(i.unit_price or 0),
                            line_total=float(i.amount or 0),
                        )
                        for i in src_items
                    ],
                ))
                es = emp_summary_map.setdefault(
                    do_emp_code,
                    {
                        "employee_id": do_emp_id,
                        "employee_code": do_emp_code,
                        "employee_name": do_emp_name,
                        "order_count": 0,
                        "amount": 0.0,
                    },
                )
                es["order_count"] += 1
                es["amount"] = round(es["amount"] + order_amt, 2)
        else:
            # DO Xuất Dương kho (POSITIVE_ADVANCE) chưa có đơn DMS nguồn -> vẫn ghi nhận vào quyết toán chuyến theo mã DO
            order_amt = round(sum(float(i.amount or 0) for i in d.items), 2) or float(d.total_amount or 0)
            req_orders.append(DeliveryRequestOrderCreate(
                source_type="POSITIVE_ADVANCE",
                store_id=d.store_id,
                order_date=d.planned_date or date.today(),
                order_number=d.code,
                employee_id=do_emp_id,
                employee_code=do_emp_code,
                employee_name=do_emp_name,
                customer_code=d.customer_code or d.sales_employee_code,
                customer_name=d.customer_name or f"Xuất Dương kho ({d.sales_employee_name or do_emp_name})",
                amount=order_amt,
                order_items=[
                    DeliveryRequestOrderItemCreate(
                        product_id=i.product_id,
                        ordered_qty=int(i.quantity),
                        unit_price=float(i.unit_price or 0),
                        line_total=float(i.amount or 0),
                    )
                    for i in d.items
                ],
            ))
            es = emp_summary_map.setdefault(
                do_emp_code,
                {
                    "employee_id": do_emp_id,
                    "employee_code": do_emp_code,
                    "employee_name": do_emp_name,
                    "order_count": 0,
                    "amount": 0.0,
                },
            )
            es["order_count"] += 1
            es["amount"] = round(es["amount"] + order_amt, 2)
        total_amount = round(total_amount + float(d.total_amount or 0), 2)

    # Đối chiếu cứng ERP: mọi NVGH có phân bổ hàng xuất kho phải khớp 1-1 với danh sách NVGH trên DO
    summary_emp_codes = {k.strip().upper() for k in emp_summary_map.keys()}
    alloc_emp_codes = {k.strip().upper() for k, v in expected_total_by_emp.items() if v > 0}
    if alloc_emp_codes - summary_emp_codes:
        missing_codes = ", ".join(sorted(alloc_emp_codes - summary_emp_codes))
        raise ValueError(
            f"Lệch đối chiếu NVGH giữa DO và Phiếu xuất kho: NVGH [{missing_codes}] có hàng xuất nhưng thiếu trong bảng kê đơn giao."
        )

    emp_summaries = [
        DeliveryRequestEmployeeSummaryCreate(**es)
        for es in emp_summary_map.values()
    ] or [
        DeliveryRequestEmployeeSummaryCreate(
            employee_id=emp.id,
            employee_code=emp.code,
            employee_name=emp.name,
            order_count=len(req_orders),
            amount=total_amount,
        )
    ]

    dr_payload = DeliveryRequestCreate(
        warehouse_id=warehouse_id,
        vehicle_id=vehicle_id,
        driver_id=driver_id,
        route_code=resolved_route_code,
        note=note or f"Tạo từ {len(dos)} Lệnh Giao Hàng ({', '.join(d.code for d in dos[:4])})",
        created_by=created_by,
        items=req_items,
        employee_summaries=emp_summaries,
        orders=req_orders,
    )

    dr = dr_crud.create(db, dr_payload, created_by=created_by)
    submitted_ok = False
    if submit_to_warehouse:
        dr = dr_crud.transition(db, dr.id, action="submit", performed_by=created_by)
        submitted_ok = True

    # 3. Gắn ngược delivery_request_id + delivery_request_order_id vào từng DO
    dro_by_num = {
        o.order_number.strip().upper(): o.id
        for o in db.scalars(
            select(DeliveryRequestOrder).where(DeliveryRequestOrder.delivery_request_id == dr.id)
        ).all()
    }
    now = datetime.utcnow()
    for d in dos:
        d_locked = db.get(DeliveryOrder, d.id)
        if not d_locked:
            continue
        d_locked.delivery_request_id = dr.id
        if d_locked.employee_id is None:
            d_locked.employee_id = emp.id
            d_locked.employee_code = emp.code
            d_locked.employee_name = emp.name
        d_locked.status = "ASSIGNED"
        d_locked.updated_at = now
        for src in d_locked.sources:
            matched_dro_id = dro_by_num.get(src.order_number.strip().upper())
            if matched_dro_id:
                src.delivery_request_order_id = matched_dro_id

    db.commit()
    return {
        "delivery_request_id": dr.id,
        "delivery_request_code": dr.code,
        "delivery_request_status": dr.status,
        "submitted_to_warehouse": submitted_ok,
        "assigned_do_count": len(dos),
        "total_qty": total_qty,
        "total_amount": total_amount,
    }


ALLOWED_DO_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"ASSIGNED", "CANCELLED", "OFFSET"},
    "ASSIGNED": {"IN_TRANSIT", "DELIVERED", "PARTIAL_DELIVERED", "FAILED", "DRAFT", "CANCELLED"},
    "IN_TRANSIT": {"ASSIGNED", "DELIVERED", "PARTIAL_DELIVERED", "FAILED"},
    "PARTIAL_DELIVERED": {"DELIVERED"},
    "FAILED": {"DRAFT", "CANCELLED"},
    "OFFSET": {"DRAFT"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}

_DR_STATUS_VI: dict[str, str] = {
    "DRAFT": "Nháp (chưa gửi thủ kho)",
    "SUBMITTED": "Chờ thủ kho tiếp nhận",
    "RECEIVED": "Thủ kho đang soạn hàng (chưa xuất kho)",
    "COMPLETED": "Đã xuất kho",
    "CANCELLED": "Đã hủy",
}


def _create_failed_delivery_returns(
    db: Session,
    do_obj: DeliveryOrder,
    fail_reason: str,
    performed_by: str | None,
) -> None:
    from app.crud.debt_ledger import create_delivery_return

    source_tag = f"[DO-ID:{do_obj.id}]"
    existing_do_return = db.scalar(
        select(DeliveryReturn.id).where(
            DeliveryReturn.return_type == "DELIVERY_FAILED",
            DeliveryReturn.delivery_request_id == do_obj.delivery_request_id,
            DeliveryReturn.note.contains(source_tag),
            DeliveryReturn.status.in_(("PENDING_WAREHOUSE", "WAREHOUSE_RECEIVED", "APPROVED")),
        )
    )
    if existing_do_return is not None:
        return

    order_rows = db.scalars(
        select(DeliveryRequestOrder).where(
            DeliveryRequestOrder.delivery_request_id == do_obj.delivery_request_id
        )
    ).all()
    rows_by_number = {row.order_number.strip().upper(): row for row in order_rows}
    sources_by_number = {
        source.order_number.strip().upper(): source
        for source in do_obj.sources
        if source.order_number and source.order_number.strip()
    }
    if not sources_by_number:
        raise ValueError("DO giao thất bại chưa liên kết đơn hàng để tạo phiếu trả kho.")

    items_by_order: dict[str, list[DeliveryOrderItem]] = defaultdict(list)
    sole_order_number = next(iter(sources_by_number)) if len(sources_by_number) == 1 else None
    for item in do_obj.items:
        order_number = (item.source_order_number or "").strip().upper() or sole_order_number
        if not order_number or order_number not in sources_by_number:
            raise ValueError(
                f"Không xác định được đơn nguồn của sản phẩm {item.sku} trong DO {do_obj.code}; "
                "không thể tạo phiếu trả kho an toàn."
            )
        items_by_order[order_number].append(item)

    if not items_by_order:
        raise ValueError(f"DO {do_obj.code} không có dòng hàng để tạo phiếu trả kho.")

    created_count = 0
    for order_number, source in sources_by_number.items():
        order_row = (
            db.get(DeliveryRequestOrder, source.delivery_request_order_id)
            if source.delivery_request_order_id
            else rows_by_number.get(order_number)
        )
        if not order_row:
            raise ValueError(f"Không tìm thấy đơn {order_number} trong phiếu xuất kho.")
        if (
            order_row.delivery_request_id != do_obj.delivery_request_id
            or order_row.order_number.strip().upper() != order_number
        ):
            raise ValueError(f"Liên kết đơn {order_number} trong DO không khớp phiếu xuất kho.")

        pending_return = db.scalar(
            select(DeliveryReturn.id).where(
                DeliveryReturn.order_id == order_row.id,
                DeliveryReturn.status == "PENDING_WAREHOUSE",
            )
        )
        if pending_return is not None:
            raise ValueError(
                f"Đơn {order_number} đang có phiếu trả chờ kho xác nhận; "
                "hãy xử lý phiếu đó trước khi đánh dấu giao thất bại."
            )

        grouped: dict[int, dict[str, Any]] = {}
        for item in items_by_order.get(order_number, []):
            product_id = canonical_product_id(db, item.product_id)
            bucket = grouped.setdefault(product_id, {
                "quantity": 0,
                "amount": 0.0,
                "boxes_per_carton": max(1, int(item.boxes_per_carton or 1)),
            })
            bucket["quantity"] += int(item.quantity or 0)
            bucket["amount"] += float(item.amount or 0)

        order_items = db.scalars(
            select(DeliveryRequestOrderItem).where(
                DeliveryRequestOrderItem.delivery_request_order_id == order_row.id
            )
        ).all()
        remaining_by_product: dict[int, int] = defaultdict(int)
        for order_item in order_items:
            product_id = canonical_product_id(db, order_item.product_id)
            remaining_by_product[product_id] += max(
                0, int(order_item.ordered_qty or 0) - int(order_item.returned_qty or 0)
            )

        return_items: list[dict[str, Any]] = []
        for product_id, bucket in grouped.items():
            do_qty = int(bucket["quantity"])
            return_qty = min(do_qty, remaining_by_product.get(product_id, 0))
            if return_qty <= 0:
                continue
            return_amount = round(float(bucket["amount"]) * return_qty / do_qty, 2) if do_qty else 0.0
            cartons, loose_boxes = split_carton_qty(return_qty, bucket["boxes_per_carton"])
            return_items.append({
                "product_id": product_id,
                "quantity": return_qty,
                "cartons": cartons,
                "loose_boxes": loose_boxes,
                "unit_price": round(return_amount / return_qty, 2),
                "amount": return_amount,
                "reason": f"Giao thất bại DO {do_obj.code}",
                "item_condition": "GOOD",
            })

        if not return_items:
            continue

        return_employee_id = order_row.employee_id or do_obj.employee_id
        if not return_employee_id:
            raise ValueError(f"Đơn {order_number} chưa được gán nhân viên giao hàng.")

        total_amount = round(sum(item["amount"] for item in return_items), 2)
        create_delivery_return(
            db=db,
            delivery_request_id=do_obj.delivery_request_id,
            employee_id=return_employee_id,
            amount=total_amount,
            order_id=order_row.id,
            items=return_items,
            restore_stock=True,
            note=f"{source_tag} Giao thất bại DO {do_obj.code}: {fail_reason}"[:255],
            created_by=performed_by or "Hệ thống",
            auto_receive=False,
            settlement_party_type="EMPLOYEE",
            settlement_party_id=return_employee_id,
            return_type="DELIVERY_FAILED",
            commit=False,
        )
        created_count += 1

    if created_count == 0:
        raise ValueError(
            f"Không còn số lượng hàng hợp lệ để trả kho cho DO giao thất bại {do_obj.code}."
        )


def update_delivery_order_status(
    db: Session,
    do_id: int,
    status: str,
    fail_reason: str | None = None,
    pod_image_url: str | None = None,
    note: str | None = None,
    performed_by: str | None = None,
) -> DeliveryOrder:
    new_status = (status or "").strip().upper()
    if new_status not in VALID_DO_STATUSES:
        raise ValueError(f"Trạng thái Lệnh Giao Hàng không hợp lệ: {new_status}.")

    do_obj = db.scalar(_eager_do_query().where(DeliveryOrder.id == do_id).with_for_update())
    if not do_obj:
        raise ValueError("Không tìm thấy Lệnh Giao Hàng.")
    if do_obj.status == "CANCELLED":
        raise ValueError("Lệnh Giao Hàng đã bị hủy, không thể cập nhật trạng thái.")
    if new_status != do_obj.status:
        allowed = ALLOWED_DO_TRANSITIONS.get(do_obj.status, set())
        if new_status not in allowed:
            raise ValueError(
                f"Không thể chuyển Lệnh Giao Hàng từ trạng thái {do_obj.status} sang {new_status}."
            )
    if new_status in ("IN_TRANSIT", "DELIVERED", "PARTIAL_DELIVERED", "FAILED"):
        if not do_obj.delivery_request_id:
            raise ValueError(
                "Lệnh Giao Hàng chưa có Phiếu xuất kho (PXK). Vui lòng xếp xe & xuất kho trước khi giao hàng."
            )
        linked_dr = db.get(DeliveryRequest, do_obj.delivery_request_id)
        if not linked_dr or linked_dr.status != "COMPLETED":
            dr_code = linked_dr.code if linked_dr else f"#{do_obj.delivery_request_id}"
            dr_label = _DR_STATUS_VI.get(linked_dr.status, linked_dr.status) if linked_dr else "Chưa tồn tại"
            raise ValueError(
                f"Phiếu xuất kho {dr_code} đang ở trạng thái '{dr_label}' (chưa xuất kho). "
                "Thủ kho cần hoàn tất xuất kho trước khi chuyển sang Đang đi giao hoặc cập nhật kết quả giao hàng."
            )
    if new_status == "ASSIGNED" and do_obj.status == "IN_TRANSIT":
        linked_dr = db.get(DeliveryRequest, do_obj.delivery_request_id) if do_obj.delivery_request_id else None
        if linked_dr and linked_dr.status == "COMPLETED":
            raise ValueError(
                f"Phiếu xuất kho {linked_dr.code} đã hoàn tất xuất kho, không thể đưa DO quay lại trạng thái Chờ xuất kho."
            )
    if new_status == "CANCELLED" and do_obj.delivery_request_id:
        active_dr = db.get(DeliveryRequest, do_obj.delivery_request_id)
        if active_dr and active_dr.status != "CANCELLED":
            raise ValueError(
                f"Lệnh Giao Hàng đang gắn với phiếu xuất {active_dr.code} ({active_dr.status}), "
                "vui lòng hủy phiếu xuất trước khi hủy DO."
            )
    if new_status == "FAILED" and not (fail_reason or "").strip():
        raise ValueError("Vui lòng nhập lý do giao hàng thất bại.")

    previous_status = do_obj.status
    if new_status == "FAILED" and previous_status != "FAILED":
        _create_failed_delivery_returns(
            db,
            do_obj,
            fail_reason.strip(),
            performed_by,
        )

    now = datetime.utcnow()
    do_obj.status = new_status
    if new_status == "DELIVERED":
        do_obj.delivered_at = now
    if fail_reason is not None:
        do_obj.fail_reason = fail_reason.strip() or None
    if pod_image_url is not None:
        do_obj.pod_image_url = pod_image_url.strip() or None
    if note:
        do_obj.note = f"{do_obj.note} | {note.strip()}" if do_obj.note else note.strip()
    do_obj.updated_at = now

    # Đồng bộ delivery_status sang các DeliveryRequestOrder con (nếu đã gắn phiếu xuất kho)
    if new_status in ("IN_TRANSIT", "DELIVERED", "PARTIAL_DELIVERED", "FAILED"):
        dro_ids = [s.delivery_request_order_id for s in do_obj.sources if s.delivery_request_order_id]
        if dro_ids:
            for dro in db.scalars(select(DeliveryRequestOrder).where(DeliveryRequestOrder.id.in_(dro_ids))).all():
                dro.delivery_status = new_status
                if new_status == "DELIVERED":
                    dro.delivered_at = now
                if pod_image_url and not dro.pod_image_url:
                    dro.pod_image_url = pod_image_url.strip()

    db.commit()
    return _get_do(db, do_obj.id)


def auto_create_dos_for_orders(
    db: Session,
    order_numbers: list[str],
    only_recent_days: int | None = 2,
    performed_by: str = "Hệ thống",
    commit: bool = True,
) -> list[DeliveryOrder]:
    """Tự động tạo DO lẻ (DRAFT) cho các đơn hàng mới đồng bộ hoặc đơn tự tạo TC-.

    Áp dụng đầy đủ 6 quy tắc an toàn:
    1. Bỏ qua đơn đã có DO hiệu lực (idempotent).
    2. Chỉ tạo DO cho đơn trong `only_recent_days` ngày gần nhất (tránh đẻ DO rác khi sync lịch sử).
    3. Bỏ qua đơn đã nằm trong Phiếu xuất kho (DeliveryRequest), đơn đã trả, hoặc đơn đã hủy/tách/gộp/thay thế.
    4. Bỏ qua mềm từng đơn nếu thiếu mã SKU (không làm lỗi luồng đồng bộ).
    """
    clean_nums = list(dict.fromkeys(n.strip() for n in order_numbers if n and n.strip()))
    if not clean_nums:
        return []

    upper_nums = [n.upper() for n in clean_nums]

    # 1. Đơn đã có DO hiệu lực
    existing_do_orders = {
        (num or "").strip().upper()
        for num in db.scalars(
            select(DeliveryOrderSource.order_number)
            .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
            .where(
                func.upper(DeliveryOrderSource.order_number).in_(upper_nums),
                DeliveryOrder.status != "CANCELLED",
            )
        ).all()
        if num
    }

    # 2. Đơn đã nằm trong DeliveryRequest hiệu lực
    exported_orders = {
        (num or "").strip().upper()
        for num in db.scalars(
            select(DeliveryRequestOrder.order_number)
            .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
            .where(
                func.upper(DeliveryRequestOrder.order_number).in_(upper_nums),
                DeliveryRequest.status != "CANCELLED",
            )
        ).all()
        if num
    }

    # 3. Đơn thay thế PARTIAL_RETURN / RECONCILE_REPLACED hoặc đơn gốc SPLIT/MERGE + Đơn chờ duyệt vượt hạn mức công nợ
    excluded_replacement_orders: set[str] = set()
    for rep in db.scalars(select(VinamilkOrderReplacement)).all():
        rtype = (getattr(rep, "replacement_type", None) or "MANUAL").upper()
        if rtype in ("PARTIAL_RETURN", "RECONCILE_REPLACED") and rep.new_order_number:
            excluded_replacement_orders.add(rep.new_order_number.strip().upper())
        if rtype in ("SPLIT", "MERGE"):
            for old_part in (rep.replaced_order_number or "").split(","):
                if old_part.strip():
                    excluded_replacement_orders.add(old_part.strip().upper())

    blocked_credit_orders = {
        (num or "").strip().upper()
        for num in db.scalars(
            select(VinamilkOrderSnapshot.order_number).where(
                func.upper(VinamilkOrderSnapshot.order_number).in_(upper_nums),
                VinamilkOrderSnapshot.credit_approval_status.in_(("PENDING_APPROVAL", "REJECTED")),
            )
        ).all()
        if num
    }
    excluded_replacement_orders |= blocked_credit_orders

    skip_set = existing_do_orders | exported_orders | excluded_replacement_orders
    candidates = [n for n in clean_nums if n.upper() not in skip_set]
    if not candidates:
        return []

    cutoff_date = (
        _vn_today() - timedelta(days=only_recent_days)
        if only_recent_days is not None
        else None
    )

    snaps = db.scalars(
        select(VinamilkOrderSnapshot).where(
            func.upper(VinamilkOrderSnapshot.order_number).in_([n.upper() for n in candidates])
        )
    ).all()
    snaps_by_order: dict[str, list[VinamilkOrderSnapshot]] = defaultdict(list)
    for s in snaps:
        if s.order_number:
            snaps_by_order[s.order_number.strip().upper()].append(s)

    eligible_nums: list[str] = []
    for num in candidates:
        order_snaps = snaps_by_order.get(num.upper(), [])
        if not order_snaps:
            continue
        if any(s.returned is True for s in order_snaps):
            continue
        if any((s.status or "").strip().lower() in ("đã hủy", "hủy", "cancelled", "canceled") for s in order_snaps):
            continue
        if any(
            (s.status or "").strip() == "Đơn Âm_Dương"
            or (s.processing_status or "").strip() == "Đơn Âm_Dương"
            for s in order_snaps
        ):
            continue
        if cutoff_date is not None:
            created_d = order_snaps[0].order_created_date
            if created_d is not None and created_d < cutoff_date:
                continue
        eligible_nums.append(num)

    created: list[DeliveryOrder] = []
    for num in eligible_nums:
        try:
            with db.begin_nested():
                dos = create_dos_from_orders(
                    db,
                    order_numbers=[num],
                    auto_merge_by_store=False,
                    planned_date=None,
                    note="Tự động tạo từ đơn hàng mới",
                    created_by=performed_by,
                    commit=False,
                )
                created.extend(dos)
        except Exception as exc:
            # Bỏ qua mềm nếu đơn thiếu map SKU hoặc dữ liệu chưa đủ, không làm lỗi luồng sync
            logger.warning("auto_create_dos_for_orders skipped order %s: %s", num, exc)
            continue

    if commit and created:
        db.commit()
    return created


def cancel_draft_dos_for_order(
    db: Session,
    order_number: str,
    reason: str = "Hủy DO nháp tự động",
    performed_by: str | None = None,
    commit: bool = False,
) -> int:
    """Tự động hủy hoặc gỡ đơn khỏi các DO ở trạng thái DRAFT (khi xóa, tách, gộp hoặc thay thế đơn)."""
    target = (order_number or "").strip().upper()
    if not target:
        return 0
    matching_dos = db.scalars(
        _eager_do_query()
        .join(DeliveryOrderSource, DeliveryOrderSource.delivery_order_id == DeliveryOrder.id)
        .where(
            func.upper(DeliveryOrderSource.order_number) == target,
            DeliveryOrder.status == "DRAFT",
        )
    ).all()
    cancelled_count = 0
    now = datetime.utcnow()
    for d in matching_dos:
        if len(d.sources) <= 1:
            d.status = "CANCELLED"
            d.note = reason
            d.updated_at = now
            cancelled_count += 1
        else:
            # DO Tổng đang ở trạng thái DRAFT: gỡ riêng đơn nguồn này và các dòng hàng của nó
            for src in list(d.sources):
                if (src.order_number or "").strip().upper() == target:
                    db.delete(src)
            for it in list(d.items):
                if (it.source_order_number or "").strip().upper() == target:
                    db.delete(it)
            db.flush()
            remaining_sources = [s for s in d.sources if (s.order_number or "").strip().upper() != target]
            remaining_items = [it for it in d.items if (it.source_order_number or "").strip().upper() != target]
            if not remaining_sources or not remaining_items:
                d.status = "CANCELLED"
                d.note = reason
            else:
                d.order_count = len(remaining_sources)
                d.is_master = d.order_count >= 2
                d.total_qty = sum(int(it.quantity or 0) for it in remaining_items)
                d.total_amount = round(sum(float(it.amount or 0) for it in remaining_items), 2)
                d.note = f"{d.note} | {reason}".strip(" |") if d.note else reason
            d.updated_at = now
            cancelled_count += 1
    if commit and cancelled_count:
        db.commit()
    return cancelled_count


def ensure_orders_not_dispatched_in_do(
    db: Session,
    order_numbers: list[str],
    action_label: str = "thao tác",
) -> None:
    """Chặn tách/gộp/hoàn tác nếu đơn đã nằm trong DO đã điều phối/gửi kho (khác DRAFT và CANCELLED)."""
    upper_nums = list(dict.fromkeys(n.strip().upper() for n in order_numbers if n and n.strip()))
    if not upper_nums:
        return
    rows = db.execute(
        select(DeliveryOrderSource.order_number, DeliveryOrder.code, DeliveryOrder.status)
        .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
        .where(
            func.upper(DeliveryOrderSource.order_number).in_(upper_nums),
            DeliveryOrder.status.notin_(("DRAFT", "CANCELLED")),
        )
    ).all()
    if rows:
        locked_orders = sorted({str(r[0]) for r in rows if r[0]})
        locked_dos = sorted({f"{r[1]} ({r[2]})" for r in rows if r[1]})
        raise ValueError(
            f"Không thể {action_label} vì đơn {', '.join(locked_orders)} đã được điều phối/gửi kho "
            f"trong Lệnh Giao Hàng: {', '.join(locked_dos)}. Vui lòng hủy phiếu xuất kho / hoàn tác DO trước."
        )


def sync_draft_dos_from_snapshots(
    db: Session,
    order_numbers: list[str],
    performed_by: str = "Hệ thống",
    commit: bool = False,
) -> dict[str, int]:
    """Đồng bộ lại các Lệnh Giao Hàng (DO) khi đơn DMS thay đổi sau khi re-sync hoặc sửa đơn thủ công:
    - DO ở trạng thái DRAFT: tự cập nhật lại dòng hàng/số lượng/tổng tiền (hoặc hủy nếu đơn DMS đã hủy).
    - DO đã điều phối (ASSIGNED/IN_TRANSIT/DELIVERED): giữ nguyên không sửa ngầm, chỉ gắn cảnh báo vào note.
    """
    clean_upper = list(dict.fromkeys(n.strip().upper() for n in order_numbers if n and n.strip()))
    if not clean_upper:
        return {"updated": 0, "cancelled": 0, "warned": 0}

    affected_dos = db.scalars(
        _eager_do_query()
        .join(DeliveryOrderSource, DeliveryOrderSource.delivery_order_id == DeliveryOrder.id)
        .where(
            func.upper(DeliveryOrderSource.order_number).in_(clean_upper),
            DeliveryOrder.status != "CANCELLED",
        )
    ).unique().all()
    if not affected_dos:
        return {"updated": 0, "cancelled": 0, "warned": 0}

    snaps = db.scalars(
        select(VinamilkOrderSnapshot).where(
            func.upper(VinamilkOrderSnapshot.order_number).in_(clean_upper)
        )
    ).all()
    snaps_by_order: dict[str, list[VinamilkOrderSnapshot]] = defaultdict(list)
    for s in snaps:
        if s.order_number:
            snaps_by_order[s.order_number.strip().upper()].append(s)

    product_lookup = _build_product_lookup(db)
    target_set = set(clean_upper)
    updated_count = 0
    cancelled_count = 0
    warned_count = 0
    now = datetime.utcnow()
    warn_tag = "[Cảnh báo: Đơn DMS thay đổi sau khi điều phối]"

    for do_obj in affected_dos:
        if do_obj.status != "DRAFT":
            # Không tự sửa ngầm DO đã gửi kho / đang giao; chỉ gắn cảnh báo nếu phát hiện lệch
            changed = False
            for src in do_obj.sources:
                key = (src.order_number or "").strip().upper()
                if key not in target_set:
                    continue
                o_snaps = snaps_by_order.get(key, [])
                if not o_snaps:
                    changed = True
                    break
                if any(s.returned is True for s in o_snaps) or any(
                    (s.status or "").strip().lower() in ("đã hủy", "hủy", "cancelled", "canceled")
                    for s in o_snaps
                ):
                    changed = True
                    break
                new_qty = sum(_snapshot_line_metrics(s)[2] for s in o_snaps)
                if new_qty != int(src.total_qty or 0):
                    changed = True
                    break
            if changed and warn_tag not in (do_obj.note or ""):
                do_obj.note = f"{do_obj.note} | {warn_tag}".strip(" |") if do_obj.note else warn_tag
                do_obj.updated_at = now
                warned_count += 1
            continue

        # DO ở trạng thái DRAFT: đồng bộ lại chính xác các nguồn bị thay đổi
        do_modified = False
        removed_source_keys: set[str] = set()
        for src in list(do_obj.sources):
            key = (src.order_number or "").strip().upper()
            if key not in target_set:
                continue
            o_snaps = snaps_by_order.get(key, [])
            is_cancelled_order = (
                not o_snaps
                or any(s.returned is True for s in o_snaps)
                or any(
                    (s.status or "").strip().lower() in ("đã hủy", "hủy", "cancelled", "canceled")
                    for s in o_snaps
                )
            )
            if is_cancelled_order:
                removed_source_keys.add(key)
                db.delete(src)
                for it in list(do_obj.items):
                    if (it.source_order_number or "").strip().upper() == key:
                        db.delete(it)
                do_modified = True
                continue

            rebuilt_items: list[dict[str, Any]] = []
            new_total_qty = 0
            new_total_amt = 0.0
            canonical_num = o_snaps[0].order_number or src.order_number
            for snap in o_snaps:
                sale_qty, promo_qty, qty, gross_amt, disc_amt, net_amt = _snapshot_line_metrics(snap)
                if qty <= 0:
                    continue
                code = (snap.product_code or "").strip().upper()
                prod = product_lookup.get(code)
                if not prod:
                    continue
                dms_sku = (snap.product_code or prod.sku or "").strip()
                dms_name = (snap.product_name or prod.name or "").strip()
                bpc = max(1, int(prod.boxes_per_carton or 1))
                disc_f = round(float(disc_amt), 2)
                net_f = round(float(net_amt), 2)
                gross_f = round(float(gross_amt), 2)
                unit_price = (
                    round(gross_f / sale_qty, 2)
                    if sale_qty > 0
                    else (round(net_f / qty, 2) if qty > 0 else 0.0)
                )
                rebuilt_items.append({
                    "source_order_number": canonical_num,
                    "source_order_line_id": snap.id,
                    "product_id": prod.id,
                    "sku": dms_sku,
                    "product_name": dms_name,
                    "boxes_per_carton": bpc,
                    "sale_qty": sale_qty,
                    "promo_qty": promo_qty,
                    "quantity": qty,
                    "unit_price": unit_price,
                    "discount_amount": disc_f,
                    "amount": net_f,
                })
                new_total_qty += qty
                new_total_amt = round(new_total_amt + net_f, 2)

            if not rebuilt_items:
                removed_source_keys.add(key)
                db.delete(src)
                for it in list(do_obj.items):
                    if (it.source_order_number or "").strip().upper() == key:
                        db.delete(it)
                do_modified = True
                continue

            # Xóa dòng cũ của đơn này và ghi lại dòng mới
            for it in list(do_obj.items):
                if (it.source_order_number or "").strip().upper() == key:
                    db.delete(it)
            db.flush()
            for item_data in rebuilt_items:
                db.add(DeliveryOrderItem(delivery_order_id=do_obj.id, **item_data))
            src.total_qty = new_total_qty
            src.amount = new_total_amt
            do_modified = True

        if do_modified:
            db.flush()
            db.refresh(do_obj)
            if not do_obj.sources or not do_obj.items:
                do_obj.status = "CANCELLED"
                do_obj.note = "Tự động hủy DO nháp do đơn DMS đã hủy/không còn dòng hàng"
                do_obj.updated_at = now
                cancelled_count += 1
            else:
                do_obj.order_count = len(do_obj.sources)
                do_obj.is_master = do_obj.order_count >= 2
                do_obj.total_qty = sum(int(it.quantity or 0) for it in do_obj.items)
                do_obj.total_amount = round(sum(float(it.amount or 0) for it in do_obj.items), 2)
                do_obj.updated_at = now
                updated_count += 1

    if commit and (updated_count or cancelled_count or warned_count):
        db.commit()
    return {"updated": updated_count, "cancelled": cancelled_count, "warned": warned_count}


def sync_dos_after_split_or_merge(
    db: Session,
    old_order_numbers: list[str],
    new_order_numbers: list[str],
    reason: str = "Cập nhật DO theo thao tác Tách/Gộp đơn",
    performed_by: str = "Hệ thống",
    commit: bool = True,
) -> dict[str, int]:
    """Hủy/gỡ các DO nháp của đơn cũ và tự tạo DO nháp cho các đơn mới sau khi Tách, Gộp hoặc Hoàn tác."""
    cancelled_old = 0
    for old_num in old_order_numbers:
        cancelled_old += cancel_draft_dos_for_order(
            db, old_num, reason=reason, performed_by=performed_by, commit=False
        )
    created_dos = auto_create_dos_for_orders(
        db,
        new_order_numbers,
        only_recent_days=None,
        performed_by=performed_by,
        commit=False,
    )
    if commit:
        db.commit()
    return {"cancelled_old": cancelled_old, "created_new": len(created_dos)}


def merge_all_suggestions(
    db: Session,
    performed_by: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    date_field: str = "planned_date",
) -> list[DeliveryOrder]:
    """Gộp toàn bộ các nhóm gợi ý (trong khoảng ngày đang lọc, hoặc tách theo từng ngày nếu không lọc) thành các DO Tổng."""
    suggestions = list_merge_suggestions(
        db,
        date_from=date_from,
        date_to=date_to,
        date_field=date_field,
    )
    merged: list[DeliveryOrder] = []
    for sg in suggestions:
        try:
            master = merge_delivery_orders(
                db,
                delivery_order_ids=sg["delivery_order_ids"],
                performed_by=performed_by,
            )
            merged.append(master)
        except ValueError:
            continue
    return merged


# ==============================================================================
# QUẢN LÝ ÂM KHO / DƯƠNG KHO TRÊN LỆNH GIAO HÀNG (DO)
# ==============================================================================

def release_negative_hold_do(
    db: Session,
    do_id: int,
    store_id: int | None = None,
    customer_code: str | None = None,
    customer_name: str | None = None,
    customer_address: str | None = None,
    planned_date: date | None = None,
    note: str | None = None,
    performed_by: str | None = None,
) -> DeliveryOrder:
    """Mở giao một DO Âm kho (NEGATIVE_HOLD -> NORMAL) để đẩy xuống kho xuất hàng thực tế."""
    do_obj = db.scalar(_eager_do_query().where(DeliveryOrder.id == do_id).with_for_update())
    if not do_obj:
        raise ValueError("Không tìm thấy Lệnh Giao Hàng.")
    if (do_obj.variance_type or "NORMAL") != "NEGATIVE_HOLD":
        raise ValueError("Lệnh này không ở trạng thái Âm kho (Chờ giao).")
    if do_obj.status != "DRAFT":
        raise ValueError("Chỉ có thể mở giao Lệnh Âm kho đang ở trạng thái Mới tạo.")

    if store_id is not None:
        store = db.get(Store, store_id)
        if store:
            do_obj.store_id = store.id
            do_obj.customer_code = customer_code or store.code or do_obj.customer_code
            do_obj.customer_name = customer_name or store.name or do_obj.customer_name
            do_obj.customer_address = customer_address or store.address or do_obj.customer_address
    else:
        if customer_code is not None:
            do_obj.customer_code = customer_code
        if customer_name is not None:
            do_obj.customer_name = customer_name
        if customer_address is not None:
            do_obj.customer_address = customer_address

    if planned_date is not None:
        do_obj.planned_date = planned_date

    do_obj.variance_type = "NORMAL"
    do_obj.approval_status = "APPROVED"
    extra_note = note or f"Mở giao Âm kho bởi {performed_by or 'system'}"
    do_obj.note = f"{do_obj.note} | {extra_note}" if do_obj.note else extra_note
    do_obj.updated_at = datetime.utcnow()
    db.commit()
    return _get_do(db, do_obj.id)


def create_positive_advance_do(
    db: Session,
    employee_id: int,
    items: list[dict[str, Any]],
    store_id: int | None = None,
    customer_code: str | None = None,
    customer_name: str | None = None,
    customer_address: str | None = None,
    planned_date: date | None = None,
    note: str | None = None,
    auto_approve: bool = False,
    created_by: str | None = None,
    distributor_id: int | None = None,
) -> DeliveryOrder:
    """Tạo Lệnh Xuất Dương kho (POSITIVE_ADVANCE) khi NVBH bán vượt đơn hệ thống cần xuất hàng trước."""
    emp = db.get(Employee, employee_id)
    if not emp:
        raise ValueError("Không tìm thấy nhân viên bán hàng.")

    emp_name = getattr(emp, "full_name", None) or getattr(emp, "name", None) or emp.code
    store = db.get(Store, store_id) if store_id else None
    resolved_cust_code = customer_code or (store.code if store else None)
    resolved_cust_name = customer_name or (store.name if store else None) or f"Xuất Dương kho - {emp_name}"
    resolved_cust_addr = customer_address or (store.address if store else None)
    resolved_dist_id = (
        (store.distributor_id if store else None)
        or getattr(emp, "distributor_id", None)
        or distributor_id
    )

    now = datetime.utcnow()
    new_do = DeliveryOrder(
        code=_do_code("DO-DK"),
        distributor_id=resolved_dist_id,
        is_master=False,
        store_id=store.id if store else None,
        customer_code=resolved_cust_code,
        customer_name=resolved_cust_name,
        customer_address=resolved_cust_addr,
        employee_id=emp.id,
        employee_code=emp.code,
        employee_name=emp_name,
        sales_employee_id=emp.id,
        sales_employee_code=emp.code,
        sales_employee_name=emp_name,
        status="DRAFT",
        variance_type="POSITIVE_ADVANCE",
        approval_status="APPROVED" if auto_approve else "PENDING_APPROVAL",
        planned_date=planned_date or _vn_today(),
        note=note or f"Lệnh Xuất Dương kho ({emp_name})",
        created_by=created_by,
        created_at=now,
        updated_at=now,
    )
    db.add(new_do)
    db.flush()

    total_qty = 0
    total_amt = 0.0
    for req in items:
        pid = int(req["product_id"] if isinstance(req, dict) else req.product_id)
        qty = int(req["quantity"] if isinstance(req, dict) else req.quantity)
        req_price = req.get("unit_price") if isinstance(req, dict) else req.unit_price
        if qty <= 0:
            raise ValueError("Số lượng xuất Dương kho phải lớn hơn 0.")
        prod = db.get(DistributorProduct, pid)
        if not prod:
            raise ValueError(f"Không tìm thấy sản phẩm #{pid}.")
        unit_p = float(req_price) if req_price is not None else float(getattr(prod, "base_price", 0) or getattr(prod, "price", 0) or 0)
        amt = round(unit_p * qty, 2)
        db.add(
            DeliveryOrderItem(
                delivery_order_id=new_do.id,
                source_order_number=None,
                product_id=prod.id,
                sku=prod.sku,
                product_name=prod.name,
                boxes_per_carton=int(getattr(prod, "boxes_per_carton", 1) or 1),
                sale_qty=qty,
                promo_qty=0,
                quantity=qty,
                unit_price=round(unit_p, 2),
                amount=amt,
            )
        )
        total_qty += qty
        total_amt = round(total_amt + amt, 2)

    new_do.total_qty = total_qty
    new_do.total_amount = total_amt
    new_do.order_count = 0
    db.commit()
    return _get_do(db, new_do.id)


def approve_variance_do(
    db: Session,
    do_id: int,
    approve: bool = True,
    note: str | None = None,
    performed_by: str | None = None,
) -> DeliveryOrder:
    """Admin duyệt hoặc từ chối Lệnh Xuất Dương kho (hoặc DO biến động đang chờ duyệt)."""
    do_obj = db.scalar(_eager_do_query().where(DeliveryOrder.id == do_id).with_for_update())
    if not do_obj:
        raise ValueError("Không tìm thấy Lệnh Giao Hàng.")
    if (do_obj.approval_status or "APPROVED") != "PENDING_APPROVAL":
        raise ValueError("Lệnh này không ở trạng thái Chờ duyệt.")

    if approve:
        do_obj.approval_status = "APPROVED"
        action_note = note or f"Đã duyệt bởi {performed_by or 'admin'}"
    else:
        do_obj.approval_status = "REJECTED"
        do_obj.status = "CANCELLED"
        action_note = note or f"Từ chối bởi {performed_by or 'admin'}"

    do_obj.note = f"{do_obj.note} | {action_note}" if do_obj.note else action_note
    do_obj.updated_at = datetime.utcnow()
    db.commit()
    return _get_do(db, do_obj.id)


def offset_positive_advance_do(
    db: Session,
    do_id: int,
    advance_do_id: int,
    note: str | None = None,
    performed_by: str | None = None,
) -> DeliveryOrder:
    """Bù Dương kho: đánh dấu 1 DO đơn bù mới sync (DRAFT) là Đã bù Dương kho (không xuất kho nữa).
    Kiểm tra: DO đích đã được duyệt & chưa hủy, có khớp mã sản phẩm (SKU), và không bù vượt quá số lượng còn treo."""
    if do_id == advance_do_id:
        raise ValueError("Không thể tự cấn trừ chính Lệnh Giao Hàng đó.")

    comp_do = db.scalar(_eager_do_query().where(DeliveryOrder.id == do_id).with_for_update())
    if not comp_do:
        raise ValueError("Không tìm thấy Lệnh Giao Hàng cần cấn trừ.")
    if comp_do.status != "DRAFT" or comp_do.delivery_request_id is not None:
        raise ValueError("Chỉ có thể cấn trừ Lệnh Giao Hàng đang ở trạng thái Mới tạo (chưa xếp xe).")
    if (comp_do.variance_type or "NORMAL") != "NORMAL":
        raise ValueError("Chỉ có thể dùng Lệnh Giao Hàng thường (NORMAL) để Bù Dương kho.")

    adv_do = db.scalar(_eager_do_query().where(DeliveryOrder.id == advance_do_id).with_for_update())
    if not adv_do:
        raise ValueError("Không tìm thấy Lệnh Xuất Dương kho đích.")
    if (adv_do.variance_type or "NORMAL") != "POSITIVE_ADVANCE":
        raise ValueError("Lệnh đích không phải là Lệnh Xuất Dương kho.")
    if adv_do.status == "CANCELLED":
        raise ValueError("Lệnh Xuất Dương kho đích đã bị hủy, không thể cấn trừ.")
    if (adv_do.approval_status or "APPROVED") != "APPROVED":
        raise ValueError("Lệnh Xuất Dương kho đích chưa được duyệt, không thể cấn trừ.")

    # Kiểm tra khớp SKU và không bù vượt số lượng còn treo của DO Xuất Dương kho
    adv_sku_qty: dict[str, int] = defaultdict(int)
    for it in adv_do.items:
        sku = (it.sku or "").strip().upper()
        if sku:
            adv_sku_qty[sku] += int(it.quantity or 0)

    existing_offsets = db.scalars(
        _eager_do_query().where(
            DeliveryOrder.variance_type == "POSITIVE_OFFSET",
            DeliveryOrder.offset_target_do_id == adv_do.id,
            DeliveryOrder.status != "CANCELLED",
        )
    ).all()
    already_offset_total = sum(int(o.total_qty or 0) for o in existing_offsets)
    remaining_adv_total = int(adv_do.total_qty or 0) - already_offset_total
    if remaining_adv_total <= 0:
        raise ValueError(f"Lệnh Xuất Dương kho {adv_do.code} đã được bù đủ số lượng trước đó.")

    comp_sku_qty: dict[str, int] = defaultdict(int)
    for it in comp_do.items:
        sku = (it.sku or "").strip().upper()
        if sku:
            comp_sku_qty[sku] += int(it.quantity or 0)

    if adv_sku_qty and comp_sku_qty and not (set(adv_sku_qty.keys()) & set(comp_sku_qty.keys())):
        raise ValueError(
            f"Lệnh bù {comp_do.code} không có mã sản phẩm nào trùng với Lệnh Xuất Dương kho {adv_do.code}."
        )
    if int(comp_do.total_qty or 0) > remaining_adv_total:
        raise ValueError(
            f"Số lượng lệnh bù ({int(comp_do.total_qty or 0)}) vượt quá số lượng còn treo của {adv_do.code} "
            f"(còn {remaining_adv_total}). Vui lòng tách DO trước khi Bù Dương kho."
        )

    comp_do.variance_type = "POSITIVE_OFFSET"
    comp_do.status = "OFFSET"
    comp_do.offset_target_do_id = adv_do.id
    offset_note = note or f"Bù Dương kho cho {adv_do.code} bởi {performed_by or 'admin'}"
    comp_do.note = f"{comp_do.note} | {offset_note}" if comp_do.note else offset_note
    comp_do.updated_at = datetime.utcnow()

    db.commit()
    return _get_do(db, comp_do.id)


def revert_offset_positive_do(
    db: Session,
    do_id: int,
    performed_by: str | None = None,
) -> DeliveryOrder:
    """Hoàn tác Bù Dương kho: đưa DO từ trạng thái OFFSET (POSITIVE_OFFSET) về lại DRAFT (NORMAL)."""
    comp_do = db.scalar(_eager_do_query().where(DeliveryOrder.id == do_id).with_for_update())
    if not comp_do:
        raise ValueError("Không tìm thấy Lệnh Giao Hàng.")
    if comp_do.status != "OFFSET" or (comp_do.variance_type or "") != "POSITIVE_OFFSET":
        raise ValueError("Chỉ có thể hoàn tác đối với Lệnh Giao Hàng đang ở trạng thái Đã bù Dương kho (OFFSET).")

    comp_do.variance_type = "NORMAL"
    comp_do.status = "DRAFT"
    comp_do.offset_target_do_id = None
    revert_note = f"Hoàn tác Bù Dương kho bởi {performed_by or 'admin'}"
    comp_do.note = f"{comp_do.note} | {revert_note}" if comp_do.note else revert_note
    comp_do.updated_at = datetime.utcnow()

    db.commit()
    return _get_do(db, comp_do.id)


def get_stock_variance_summary(
    db: Session,
    employee_id: int | None = None,
    distributor_id: int | None = None,
) -> dict[str, Any]:
    """Tổng hợp Sổ Âm/Dương kho theo Nhân viên bán hàng & Sản phẩm (SKU)."""
    stmt = _eager_do_query().where(
        DeliveryOrder.variance_type.in_(("NEGATIVE_HOLD", "POSITIVE_ADVANCE", "POSITIVE_OFFSET")),
        DeliveryOrder.status != "CANCELLED",
    )
    if distributor_id is not None:
        stmt = stmt.where(DeliveryOrder.distributor_id == distributor_id)
    if employee_id is not None:
        from sqlalchemy import or_
        stmt = stmt.where(
            or_(
                DeliveryOrder.sales_employee_id == employee_id,
                DeliveryOrder.employee_id == employee_id,
            )
        )

    rows = db.scalars(stmt).all()

    # Tập các DO Xuất Dương kho đã có DO Bù Dương kho gắn vào
    offset_qty_by_adv: dict[int, int] = {}
    for d in rows:
        if d.variance_type == "POSITIVE_OFFSET" and d.offset_target_do_id:
            offset_qty_by_adv[d.offset_target_do_id] = offset_qty_by_adv.get(d.offset_target_do_id, 0) + int(d.total_qty or 0)

    emp_map: dict[tuple[int | None, str], dict[str, Any]] = {}
    total_neg_dos = 0
    total_pos_dos = 0
    total_pending = 0
    total_neg_qty = 0
    total_pos_qty = 0
    total_neg_amt = 0.0
    total_pos_amt = 0.0

    for d in rows:
        vtype = d.variance_type or "NORMAL"
        if vtype == "POSITIVE_OFFSET":
            continue

        # Bỏ qua NEGATIVE_HOLD đã giao/xuất xong (nếu có)
        if vtype == "NEGATIVE_HOLD" and d.status != "DRAFT":
            continue

        # Nếu POSITIVE_ADVANCE đã được bù hết số lượng thì không còn treo dương kho
        if vtype == "POSITIVE_ADVANCE":
            offset_done = offset_qty_by_adv.get(d.id, 0)
            if offset_done >= int(d.total_qty or 0):
                continue

        eff_emp_id = d.sales_employee_id if d.sales_employee_id is not None else d.employee_id
        eff_emp_code = d.sales_employee_code or d.employee_code
        eff_emp_name = d.sales_employee_name or d.employee_name or eff_emp_code or "Chưa gán NVBH"
        emp_key = (eff_emp_id, eff_emp_name)
        eb = emp_map.setdefault(
            emp_key,
            {
                "employee_id": eff_emp_id,
                "employee_code": eff_emp_code,
                "employee_name": emp_key[1],
                "negative_hold_do_count": 0,
                "positive_advance_do_count": 0,
                "pending_approval_count": 0,
                "negative_hold_qty": 0,
                "positive_advance_qty": 0,
                "net_variance_qty": 0,
                "negative_hold_amount": 0.0,
                "positive_advance_amount": 0.0,
                "_skus": {},
            },
        )

        if (d.approval_status or "APPROVED") == "PENDING_APPROVAL":
            eb["pending_approval_count"] += 1
            total_pending += 1

        if vtype == "NEGATIVE_HOLD":
            eb["negative_hold_do_count"] += 1
            total_neg_dos += 1
            for it in d.items or []:
                q = int(it.quantity or 0)
                a = float(it.amount or 0)
                eb["negative_hold_qty"] += q
                eb["negative_hold_amount"] = round(eb["negative_hold_amount"] + a, 2)
                total_neg_qty += q
                total_neg_amt = round(total_neg_amt + a, 2)
                sb = eb["_skus"].setdefault(
                    it.product_id,
                    {
                        "product_id": it.product_id,
                        "sku": it.sku,
                        "product_name": it.product_name,
                        "negative_hold_qty": 0,
                        "positive_advance_qty": 0,
                        "net_variance_qty": 0,
                        "negative_hold_amount": 0.0,
                        "positive_advance_amount": 0.0,
                    },
                )
                sb["negative_hold_qty"] += q
                sb["negative_hold_amount"] = round(sb["negative_hold_amount"] + a, 2)

        elif vtype == "POSITIVE_ADVANCE":
            eb["positive_advance_do_count"] += 1
            total_pos_dos += 1
            for it in d.items or []:
                q = int(it.quantity or 0)
                a = float(it.amount or 0)
                eb["positive_advance_qty"] += q
                eb["positive_advance_amount"] = round(eb["positive_advance_amount"] + a, 2)
                total_pos_qty += q
                total_pos_amt = round(total_pos_amt + a, 2)
                sb = eb["_skus"].setdefault(
                    it.product_id,
                    {
                        "product_id": it.product_id,
                        "sku": it.sku,
                        "product_name": it.product_name,
                        "negative_hold_qty": 0,
                        "positive_advance_qty": 0,
                        "net_variance_qty": 0,
                        "negative_hold_amount": 0.0,
                        "positive_advance_amount": 0.0,
                    },
                )
                sb["positive_advance_qty"] += q
                sb["positive_advance_amount"] = round(sb["positive_advance_amount"] + a, 2)

    employees_out: list[dict[str, Any]] = []
    for eb in emp_map.values():
        skus_list = []
        for sb in eb.pop("_skus").values():
            sb["net_variance_qty"] = sb["positive_advance_qty"] - sb["negative_hold_qty"]
            skus_list.append(sb)
        skus_list.sort(key=lambda x: abs(x["net_variance_qty"]), reverse=True)
        eb["net_variance_qty"] = eb["positive_advance_qty"] - eb["negative_hold_qty"]
        eb["skus"] = skus_list
        employees_out.append(eb)

    employees_out.sort(key=lambda x: abs(x["net_variance_qty"]), reverse=True)

    return {
        "total_negative_hold_dos": total_neg_dos,
        "total_positive_advance_dos": total_pos_dos,
        "total_pending_approval_dos": total_pending,
        "total_negative_hold_qty": total_neg_qty,
        "total_positive_advance_qty": total_pos_qty,
        "total_negative_hold_amount": total_neg_amt,
        "total_positive_advance_amount": total_pos_amt,
        "employees": employees_out,
    }


def list_do_items_by_order_number(
    db: Session,
    order_number: str,
    distributor_id: int | None = None,
) -> list[dict[str, Any]]:
    """Lấy danh sách các dòng hàng thuộc 1 đơn gốc (SO) đang nằm trong các DO (kể cả DO Tổng) để NVBH báo Âm kho."""
    ord_num = (order_number or "").strip()
    if not ord_num:
        return []

    stmt = (
        select(DeliveryOrderItem)
        .join(DeliveryOrder, DeliveryOrderItem.delivery_order_id == DeliveryOrder.id)
        .options(selectinload(DeliveryOrderItem.delivery_order))
        .where(
            DeliveryOrderItem.source_order_number == ord_num,
            DeliveryOrder.status != "CANCELLED",
            DeliveryOrder.variance_type == "NORMAL",
        )
    )
    if distributor_id is not None:
        stmt = stmt.where(DeliveryOrder.distributor_id == distributor_id)
    rows = db.scalars(stmt.order_by(DeliveryOrderItem.id.asc())).all()

    return [
        {
            "item_id": it.id,
            "delivery_order_id": it.delivery_order_id,
            "delivery_order_code": it.delivery_order.code if it.delivery_order else "",
            "delivery_order_status": it.delivery_order.status if it.delivery_order else "",
            "is_master": bool(it.delivery_order.is_master) if it.delivery_order else False,
            "product_id": it.product_id,
            "sku": it.sku,
            "product_name": it.product_name,
            "quantity": int(it.quantity or 0),
            "unit_price": float(it.unit_price or 0),
            "amount": float(it.amount or 0),
        }
        for it in rows
    ]


def report_negative_hold_by_order(
    db: Session,
    order_number: str,
    items: list[dict[str, Any]],
    sales_employee_id: int | None = None,
    note: str | None = None,
    performed_by: str | None = None,
) -> DeliveryOrder:
    """NVBH báo Âm kho trực tiếp từ Đơn hàng gốc (SO).
    Hệ thống tự tìm đúng các dòng thuộc SO đó (dù đang nằm trong DO lẻ hay DO Tổng) và tách ra DO Âm kho riêng,
    giữ nguyên toàn bộ hàng của các NVBH / hãng khác trên DO Tổng.
    """
    ord_num = (order_number or "").strip()
    if not ord_num:
        raise ValueError("Thiếu mã đơn hàng gốc.")

    req_map: dict[int, int] = {}
    for req in items:
        it_id = int(req["item_id"] if isinstance(req, dict) else req.item_id)
        nq = int(req["negative_qty"] if isinstance(req, dict) else req.negative_qty)
        if nq <= 0:
            raise ValueError("Số lượng báo Âm kho phải lớn hơn 0.")
        req_map[it_id] = req_map.get(it_id, 0) + nq

    do_items = db.scalars(
        select(DeliveryOrderItem)
        .where(
            DeliveryOrderItem.id.in_(list(req_map.keys())),
            DeliveryOrderItem.source_order_number == ord_num,
        )
        .with_for_update()
    ).all()

    if len(do_items) != len(req_map):
        raise ValueError(f"Một số dòng sản phẩm không thuộc đơn hàng {ord_num} hoặc đã bị thay đổi.")

    do_ids = {it.delivery_order_id for it in do_items}
    if len(do_ids) != 1:
        raise ValueError("Các dòng sản phẩm chọn tách phải nằm trên cùng 1 Lệnh Giao Hàng.")

    orig_do_id = next(iter(do_ids))
    orig = db.scalar(_eager_do_query().where(DeliveryOrder.id == orig_do_id).with_for_update())
    if not orig:
        raise ValueError("Không tìm thấy Lệnh Giao Hàng chứa đơn này.")
    if orig.status != "DRAFT":
        raise ValueError(
            f"Đơn {ord_num} (nằm trong {orig.code}) đã xếp xe hoặc xuất kho ({orig.status}). Vui lòng liên hệ Điều phối."
        )

    # Xác định NVBH chịu trách nhiệm Âm kho
    sales_emp_id = sales_employee_id or orig.sales_employee_id
    sales_emp_code = orig.sales_employee_code
    sales_emp_name = orig.sales_employee_name
    if sales_employee_id:
        emp = db.get(Employee, sales_employee_id)
        if emp:
            sales_emp_id = emp.id
            sales_emp_code = emp.code
            sales_emp_name = getattr(emp, "full_name", None) or getattr(emp, "name", None) or emp.code

    # Kiểm tra tổng SL tách: nếu tách 100% DO lẻ thì chuyển thẳng DO đó thành NEGATIVE_HOLD;
    # nếu tách 1 phần (hoặc tách từ DO Tổng) thì tách riêng thành DO con NEGATIVE_HOLD.
    total_move_qty = sum(req_map.values())
    for it in do_items:
        mq = req_map[it.id]
        if mq > int(it.quantity or 0):
            raise ValueError(f"SL Âm kho của {it.sku} ({mq}) vượt quá SL hiện có ({it.quantity}).")

    now = datetime.utcnow()
    if total_move_qty >= int(orig.total_qty or 0):
        # Toàn bộ DO chính là phần Âm kho -> đổi trực tiếp DO này sang NEGATIVE_HOLD
        orig.variance_type = "NEGATIVE_HOLD"
        orig.sales_employee_id = sales_emp_id
        orig.sales_employee_code = sales_emp_code
        orig.sales_employee_name = sales_emp_name
        extra = note or f"Báo Âm kho toàn bộ đơn {ord_num} bởi {performed_by or 'nvbh'}"
        orig.note = f"{orig.note} | {extra}" if orig.note else extra
        orig.updated_at = now
        db.commit()
        return _get_do(db, orig.id)

    # Tách riêng phần Âm kho của SO ra thành 1 DO con NEGATIVE_HOLD
    split_payload = [{"item_id": it_id, "move_qty": mq} for it_id, mq in req_map.items()]
    _, neg_do = split_delivery_order(
        db,
        do_id=orig.id,
        split_items=split_payload,
        variance_type="NEGATIVE_HOLD",
        note=note or f"Báo Âm kho từ đơn {ord_num} ({orig.code})",
        performed_by=performed_by,
    )
    if sales_emp_id is not None:
        neg_db = db.get(DeliveryOrder, neg_do.id)
        if neg_db:
            neg_db.sales_employee_id = sales_emp_id
            neg_db.sales_employee_code = sales_emp_code
            neg_db.sales_employee_name = sales_emp_name
            db.commit()
            return _get_do(db, neg_db.id)
    return neg_do


def bulk_cancel_draft_dos(
    db: Session,
    delivery_order_ids: list[int] | None = None,
    before_date: date | None = None,
    reason: str | None = None,
    performed_by: str | None = None,
) -> dict[str, Any]:
    """Hủy hàng loạt các DO đang ở trạng thái DRAFT (chưa xếp xe) theo danh sách ID hoặc trước ngày chỉ định."""
    stmt = select(DeliveryOrder).where(
        DeliveryOrder.status == "DRAFT",
        DeliveryOrder.delivery_request_id.is_(None),
    )
    if delivery_order_ids:
        stmt = stmt.where(DeliveryOrder.id.in_(delivery_order_ids))
    elif before_date is not None:
        from sqlalchemy import or_
        cutoff_dt = datetime.combine(before_date, datetime.min.time())
        stmt = stmt.where(
            or_(
                DeliveryOrder.planned_date < before_date,
                DeliveryOrder.created_at < cutoff_dt,
            )
        )
    else:
        raise ValueError("Vui lòng chọn danh sách DO hoặc ngày chốt để hủy hàng loạt.")

    rows = db.scalars(stmt.with_for_update()).all()
    now = datetime.utcnow()
    cancel_note = (reason or "").strip() or f"Dọn DO nháp trước Go-Live bởi {performed_by or 'admin'}"
    for d in rows:
        d.status = "CANCELLED"
        d.note = f"{d.note} | {cancel_note}" if d.note else cancel_note
        d.updated_at = now
    db.commit()
    return {"cancelled_count": len(rows)}


def bulk_assign_employee_to_dos(
    db: Session,
    delivery_order_ids: list[int],
    employee_id: int | None = None,
    performed_by: str | None = None,
) -> dict[str, Any]:
    """Gán (hoặc gỡ) Nhân viên giao hàng hàng loạt cho các DO đang ở trạng thái DRAFT (chưa xuất kho)."""
    unique_ids = list(dict.fromkeys(delivery_order_ids))
    if not unique_ids:
        raise ValueError("Vui lòng chọn ít nhất 1 Lệnh Giao Hàng.")

    emp = db.get(Employee, employee_id) if employee_id is not None else None
    if employee_id is not None and not emp:
        raise ValueError("Không tìm thấy nhân viên giao hàng.")

    rows = db.scalars(
        select(DeliveryOrder)
        .where(
            DeliveryOrder.id.in_(unique_ids),
            DeliveryOrder.status == "DRAFT",
            DeliveryOrder.delivery_request_id.is_(None),
        )
        .with_for_update()
    ).all()
    if not rows:
        raise ValueError("Không có Lệnh Giao Hàng nào ở trạng thái Mới tạo (DRAFT) để gán NVGH.")

    now = datetime.utcnow()
    emp_name = (getattr(emp, "full_name", None) or getattr(emp, "name", None) or emp.code) if emp else None
    for d in rows:
        d.employee_id = emp.id if emp else None
        d.employee_code = emp.code if emp else None
        d.employee_name = emp_name
        d.updated_at = now

    db.commit()
    return {
        "updated_count": len(rows),
        "employee_id": emp.id if emp else None,
        "employee_code": emp.code if emp else None,
        "employee_name": emp_name,
    }

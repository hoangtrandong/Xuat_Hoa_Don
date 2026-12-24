"""Unified Order Abstraction Service.

Cung cấp 1 lớp đọc chứng từ đơn hàng thống nhất (`UnifiedOrder`) gom cả:
- Đơn đồng bộ DMS đa nhà cung cấp (`VinamilkOrderSnapshot`: Vinamilk, KiotViet, Nazzy, AsiaFoods...)
- Đơn nội bộ / tạo thủ công (`SalesOrder`)
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models.multi_tenant_invoice import Distributor
from app.models.sales import SalesOrder, SalesOrderItem
from app.models.vinamilk import VinamilkOrderSnapshot


def _extract_raw_float(payload: dict[str, Any] | None, keys: tuple[str, ...]) -> float:
    if not isinstance(payload, dict):
        return 0.0
    lower_map = {str(k).strip().lower(): v for k, v in payload.items()}
    for k in keys:
        val = lower_map.get(k.lower())
        if val is not None and str(val).strip() != "":
            try:
                return float(str(val).replace(",", "").strip())
            except (ValueError, TypeError):
                continue
    return 0.0


def _resolve_dist_code(db: Session, distributor_id: int | None) -> str | None:
    if distributor_id is None:
        return None
    code = db.scalar(select(Distributor.code).where(Distributor.id == distributor_id))
    return (code or "").strip().upper() or None


def list_unified_orders(
    db: Session,
    *,
    distributor_id: int | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    source_type: str | None = None,
    search: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Trả danh sách đơn hàng hợp nhất từ DMS (`DMS_SYNC`) và đơn thủ công (`SALES_ORDER`) theo đúng phạm vi NPP."""
    clean_source = (source_type or "").strip().upper()
    clean_search = (search or "").strip()
    dist_code = _resolve_dist_code(db, distributor_id)
    results: list[dict[str, Any]] = []

    # 1. Đơn đồng bộ DMS (VinamilkOrderSnapshot)
    if clean_source in ("", "ALL", "DMS", "DMS_SYNC"):
        snap_stmt = select(VinamilkOrderSnapshot).where(
            VinamilkOrderSnapshot.order_number.is_not(None)
        )
        if dist_code:
            snap_stmt = snap_stmt.where(
                func.upper(func.trim(VinamilkOrderSnapshot.distributor_code)) == dist_code
            )
        if from_date is not None:
            snap_stmt = snap_stmt.where(VinamilkOrderSnapshot.order_created_date >= from_date)
        if to_date is not None:
            snap_stmt = snap_stmt.where(VinamilkOrderSnapshot.order_created_date <= to_date)
        if clean_search:
            q = f"%{clean_search}%"
            snap_stmt = snap_stmt.where(
                or_(
                    VinamilkOrderSnapshot.order_number.ilike(q),
                    VinamilkOrderSnapshot.customer_code.ilike(q),
                    VinamilkOrderSnapshot.customer_name.ilike(q),
                )
            )
        snaps = db.scalars(
            snap_stmt.order_by(
                VinamilkOrderSnapshot.order_created_date.desc(),
                VinamilkOrderSnapshot.id.desc(),
            ).limit(min(max(limit * 10, 500), 5000))
        ).all()

        grouped: dict[str, dict[str, Any]] = {}
        for snap in snaps:
            ord_num = (snap.order_number or "").strip()
            if not ord_num:
                continue
            key = ord_num.upper()
            qty = int(_extract_raw_float(snap.raw_payload, ("quantity", "qty", "sl")))
            amount = _extract_raw_float(
                snap.raw_payload, ("amount", "total_amount", "line_total", "thanh_tien")
            )
            unit_price = _extract_raw_float(snap.raw_payload, ("unit_price", "price", "don_gia"))
            bucket = grouped.get(key)
            if bucket is None:
                bucket = {
                    "source_type": "DMS_SYNC",
                    "sync_source": snap.sync_source or "VINAMILK",
                    "order_number": ord_num,
                    "order_date": snap.order_created_date.isoformat() if snap.order_created_date else None,
                    "distributor_code": snap.distributor_code,
                    "customer_code": snap.customer_code,
                    "customer_name": snap.customer_name,
                    "status": snap.processing_status or snap.status or "ACTIVE",
                    "total_qty": 0,
                    "total_amount": 0.0,
                    "line_count": 0,
                    "lines": [],
                }
                grouped[key] = bucket
            bucket["total_qty"] += qty
            bucket["total_amount"] = round(bucket["total_amount"] + amount, 2)
            bucket["line_count"] += 1
            bucket["lines"].append(
                {
                    "product_code": snap.product_code,
                    "product_name": snap.product_name,
                    "quantity": qty,
                    "unit_price": unit_price,
                    "amount": round(amount, 2),
                }
            )
        results.extend(grouped.values())

    # 2. Đơn hàng nội bộ / thủ công (SalesOrder)
    if clean_source in ("", "ALL", "MANUAL", "SALES_ORDER"):
        so_stmt = select(SalesOrder).options(
            selectinload(SalesOrder.customer),
            selectinload(SalesOrder.items).selectinload(SalesOrderItem.product),
        )
        if distributor_id is not None:
            so_stmt = so_stmt.where(SalesOrder.distributor_id == distributor_id)
        if from_date is not None:
            so_stmt = so_stmt.where(func.date(SalesOrder.created_at) >= from_date)
        if to_date is not None:
            so_stmt = so_stmt.where(func.date(SalesOrder.created_at) <= to_date)
        if clean_search:
            q = f"%{clean_search}%"
            so_stmt = so_stmt.where(SalesOrder.code.ilike(q))
        orders = db.scalars(
            so_stmt.order_by(SalesOrder.created_at.desc()).limit(min(max(limit, 1), 1000))
        ).all()
        for so in orders:
            lines = []
            tot_qty = 0
            for it in so.items or []:
                q_int = int(it.quantity or 0)
                tot_qty += q_int
                lines.append(
                    {
                        "product_code": it.product.distributor_sku if it.product else str(it.product_id),
                        "product_name": it.product.distributor_product_name if it.product else "",
                        "quantity": q_int,
                        "unit_price": float(it.price or 0),
                        "amount": float(it.line_total or 0),
                    }
                )
            results.append(
                {
                    "source_type": "SALES_ORDER",
                    "sync_source": "MANUAL",
                    "order_number": so.code,
                    "order_date": so.created_at.date().isoformat() if so.created_at else None,
                    "distributor_code": dist_code,
                    "customer_code": so.customer.code if so.customer else None,
                    "customer_name": so.customer.name if so.customer else None,
                    "status": so.status,
                    "total_qty": tot_qty,
                    "total_amount": round(float(so.total or 0), 2),
                    "line_count": len(lines),
                    "lines": lines,
                }
            )

    results.sort(key=lambda r: (r.get("order_date") or "", r.get("order_number") or ""), reverse=True)
    return results[: min(max(1, int(limit)), 1000)]


def get_unified_order_by_number(
    db: Session,
    order_number: str,
    *,
    distributor_id: int | None = None,
) -> dict[str, Any] | None:
    clean = (order_number or "").strip()
    if not clean:
        return None
    matches = list_unified_orders(db, distributor_id=distributor_id, search=clean, limit=50)
    for item in matches:
        if (item.get("order_number") or "").strip().upper() == clean.upper():
            return item
    return None

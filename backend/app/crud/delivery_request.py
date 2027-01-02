from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from decimal import Decimal
import re

from app.models.inventory import (
    DeliveryAllocation, DeliveryRequest, DeliveryRequestItem, InventoryLot,
    InventoryTransaction, Vehicle, Warehouse, WarehouseLocation, DeliveryRequestEmployeeSummary,
    DeliveryRequestOrder, DeliveryRequestOrderItem,
)
from app.models.finance import CashReceipt, DebtLedgerEntry, DeliveryReturn, DeliveryReturnItem, PaymentAllocation
from app.models.employee import Employee
from app.models.product import DistributorProduct
from app.crud.npp import NppDirectory, canonical_product_id, npp_eager_options
from app.crud.employee_borrow import (
    create_posted_batch,
    offset_completed_delivery,
    rollback_request_borrows,
)

from app.schemas.delivery_request import DeliveryRequestCreate, FefoPlanItem, FefoPlanPick

ACTIVE_STATUSES = ("DRAFT", "SUBMITTED", "RECEIVED")


def _code() -> str:
    return f"DR-{datetime.utcnow():%y%m%d%H%M%S}-{uuid4().hex[:6].upper()}"


def _validated_employee_summaries(db: Session, summaries) -> list[dict[str, object]]:
    validated = []
    employee_codes = set()
    for summary in summaries or []:
        code = summary.employee_code.strip().upper()
        if not code:
            raise ValueError("Mã nhân viên ghi công nợ không được để trống.")
        if code in employee_codes:
            raise ValueError(f"Nhân viên {code} xuất hiện nhiều lần trong phần tổng hợp công nợ.")
        employee_codes.add(code)

        matches = db.scalars(select(Employee).where(func.upper(Employee.code) == code)).all()
        if not matches:
            raise ValueError(f"Không tìm thấy nhân viên {code} trong hệ thống.")
        if len(matches) > 1:
            raise ValueError(f"Mã nhân viên {code} không duy nhất trong hệ thống.")
        employee = matches[0]
        if summary.employee_id is not None and summary.employee_id != employee.id:
            raise ValueError(f"Mã nhân viên {code} không khớp với nhân viên được chọn.")

        amount = float(summary.amount)
        if not isfinite(amount) or amount < 0 or amount > 999999999999.99:
            raise ValueError(f"Số tiền công nợ của nhân viên {code} không hợp lệ.")
        validated.append({
            "employee_id": employee.id,
            "employee_code": employee.code,
            "employee_name": employee.name,
            "column_key": summary.column_key,
            "weight_ton": summary.weight_ton,
            "order_count": summary.order_count,
            "amount": amount,
        })
    return validated


def _reserved_for_position(
    db: Session,
    warehouse_id: int,
    product_id: int,
    location_id: int | None,
    expiry_date,
    exclude_request_id=None,
) -> int:
    stmt = (select(func.coalesce(func.sum(DeliveryAllocation.allocated_quantity), 0))
            .join(DeliveryRequestItem, DeliveryRequestItem.id == DeliveryAllocation.item_id)
            .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestItem.request_id)
            .where(DeliveryRequest.warehouse_id == warehouse_id,
                   DeliveryRequestItem.product_id == product_id,
                   DeliveryAllocation.location_id == location_id,
                   DeliveryAllocation.expiry_date == expiry_date,
                   DeliveryRequest.status.in_(ACTIVE_STATUSES)))
    if exclude_request_id:
        stmt = stmt.where(DeliveryRequest.id != exclude_request_id)
    return int(db.scalar(stmt) or 0)


def _legacy_available(db, warehouse_id, product_id, exclude_request_id=None):
    on_hand = db.scalar(select(func.coalesce(func.sum(InventoryTransaction.quantity), 0)).where(
        InventoryTransaction.warehouse_id == warehouse_id, InventoryTransaction.product_id == product_id,
        InventoryTransaction.lot_id.is_(None))) or 0
    reserved = (select(func.coalesce(func.sum(DeliveryAllocation.allocated_quantity), 0))
        .join(DeliveryRequestItem, DeliveryRequestItem.id == DeliveryAllocation.item_id)
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestItem.request_id)
        .where(DeliveryRequest.warehouse_id == warehouse_id,
               DeliveryRequest.status.in_(ACTIVE_STATUSES),
               DeliveryRequestItem.product_id == product_id,
               DeliveryAllocation.lot_id.is_(None)))
    if exclude_request_id:
        reserved = reserved.where(DeliveryRequest.id != exclude_request_id)
    return int(on_hand) - int(db.scalar(reserved) or 0)


def _available_at_location(
    db: Session,
    warehouse_id: int,
    product_id: int,
    location_id: int,
    exclude_request_id: int | None = None,
) -> int:
    """Return available quantity for a product at one location.

    Inventory lots are used as the current position balance, but lot identity is
    intentionally ignored. Legacy transactions without a lot remain supported.
    """
    lot_stock = db.scalar(select(func.coalesce(func.sum(
        InventoryLot.quantity_on_hand - InventoryLot.locked_quantity
    ), 0)).where(
        InventoryLot.warehouse_id == warehouse_id,
        InventoryLot.product_id == product_id,
        InventoryLot.location_id == location_id,
    )) or 0
    legacy_stock = db.scalar(select(func.coalesce(func.sum(InventoryTransaction.quantity), 0)).where(
        InventoryTransaction.warehouse_id == warehouse_id,
        InventoryTransaction.product_id == product_id,
        InventoryTransaction.location_id == location_id,
        InventoryTransaction.lot_id.is_(None),
    )) or 0
    reserved = (select(func.coalesce(func.sum(DeliveryAllocation.allocated_quantity), 0))
        .join(DeliveryRequestItem, DeliveryRequestItem.id == DeliveryAllocation.item_id)
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestItem.request_id)
        .where(DeliveryRequest.warehouse_id == warehouse_id,
               DeliveryRequest.status.in_(ACTIVE_STATUSES),
               DeliveryRequestItem.product_id == product_id,
               DeliveryAllocation.location_id == location_id))
    if exclude_request_id:
        reserved = reserved.where(DeliveryRequest.id != exclude_request_id)
    return max(0, int(lot_stock) + int(legacy_stock) - int(db.scalar(reserved) or 0))


def _reserved_for_lot(db: Session, lot_id: int, exclude_request_id: int | None = None) -> int:
    stmt = (select(func.coalesce(func.sum(DeliveryAllocation.allocated_quantity), 0))
        .join(DeliveryRequestItem, DeliveryRequestItem.id == DeliveryAllocation.item_id)
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestItem.request_id)
        .where(DeliveryAllocation.lot_id == lot_id,
               DeliveryRequest.status.in_(ACTIVE_STATUSES)))
    if exclude_request_id:
        stmt = stmt.where(DeliveryRequest.id != exclude_request_id)
    return int(db.scalar(stmt) or 0)


def available_for_product(db: Session, warehouse_id: int, product_id: int) -> int:
    lot_stock = db.scalar(select(func.coalesce(func.sum(
        InventoryLot.quantity_on_hand - InventoryLot.locked_quantity
    ), 0)).join(
        WarehouseLocation, WarehouseLocation.id == InventoryLot.location_id
    ).where(
        InventoryLot.warehouse_id == warehouse_id,
        InventoryLot.product_id == product_id,
        WarehouseLocation.is_active.is_(True),
    )) or 0
    return int(lot_stock) + _legacy_available(db, warehouse_id, product_id)


def _fefo_picks(
    db: Session,
    warehouse_id: int,
    product_id: int,
    quantity: int,
    exclude_request_id: int | None = None,
    for_update: bool = False,
) -> tuple[list[tuple[int | None, int | None, datetime | None, int, str]], int]:
    """Return FEFO picks ``(location_id, lot_id, expiry_date, take, strategy)`` and the
    remaining quantity not covered by lot-based stock.

    Lot ordering and per-position reservation mirror the logic used at submit time so a
    preview (POST /delivery-requests/plan) matches what submit will actually consume.
    With ``for_update`` the lot rows are locked, preserving the original submit-time
    behaviour. Only active warehouse locations are considered.
    """
    remaining = int(quantity)
    picks: list[tuple[int | None, int | None, datetime | None, int, str]] = []
    today_start = datetime.combine(date.today(), time.min)
    stmt = (
        select(InventoryLot)
        .join(WarehouseLocation, WarehouseLocation.id == InventoryLot.location_id)
        .where(
            InventoryLot.warehouse_id == warehouse_id,
            InventoryLot.product_id == product_id,
            InventoryLot.quantity_on_hand > 0,
            InventoryLot.quantity_on_hand > InventoryLot.locked_quantity,
            WarehouseLocation.is_active.is_(True),
            or_(InventoryLot.expiry_date.is_(None), InventoryLot.expiry_date >= today_start),
        )
        .order_by(
            InventoryLot.expiry_date.is_(None),
            InventoryLot.expiry_date,
            InventoryLot.location_id,
            InventoryLot.id,
        )
    )
    if for_update:
        stmt = stmt.with_for_update()
    lots = db.scalars(stmt).all()
    positions: dict[tuple[int | None, datetime | None], list[InventoryLot]] = {}
    for lot in lots:
        positions.setdefault((lot.location_id, lot.expiry_date), []).append(lot)
    for (location_id, expiry_date), position_lots in positions.items():
        reserved = _reserved_for_position(
            db, warehouse_id, product_id, location_id, expiry_date, exclude_request_id
        )
        free = max(
            0,
            sum(lot.quantity_on_hand - lot.locked_quantity for lot in position_lots) - reserved,
        )
        for lot in position_lots:
            if free <= 0 or remaining <= 0:
                break
            take = min(remaining, lot.quantity_on_hand - lot.locked_quantity, free)
            if take <= 0:
                continue
            picks.append((location_id, lot.id, expiry_date, take, "FEFO"))
            remaining -= take
            free -= take
        if not remaining:
            break
    return picks, remaining


def _allocate(db: Session, request: DeliveryRequest, item: DeliveryRequestItem) -> None:
    planned = item.planned_allocations or []
    if not planned:
        raise ValueError(f"Sản phẩm {item.sku} chưa được chỉ định vị trí lấy hàng.")

    # Pre-lock all referenced lots in deterministic order to avoid deadlocks
    lot_ids_to_lock = sorted(
        {
            int(a["lot_id"])
            for a in planned
            if isinstance(a, dict) and a.get("lot_id") is not None
        }
    )
    locked_lots: dict[int, InventoryLot] = {}
    if lot_ids_to_lock:
        for locked_lot in db.scalars(
            select(InventoryLot)
            .where(InventoryLot.id.in_(lot_ids_to_lock))
            .order_by(InventoryLot.id.asc())
            .with_for_update()
        ).all():
            locked_lots[locked_lot.id] = locked_lot

    planned_by_location: dict[int, int] = {}
    for allocation in planned:
        location_id = allocation.get("location_id") if isinstance(allocation, dict) else None
        lot_id = allocation.get("lot_id") if isinstance(allocation, dict) else None
        quantity = allocation.get("quantity") if isinstance(allocation, dict) else None
        if not isinstance(location_id, int) or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError(f"Sản phẩm {item.sku} có phân bổ vị trí không hợp lệ.")
        location = db.get(WarehouseLocation, location_id)
        if not location or location.warehouse_id != request.warehouse_id or not location.is_active:
            raise ValueError(f"Vị trí lấy hàng của sản phẩm {item.sku} không hợp lệ.")
        if lot_id is not None:
            lot = locked_lots.get(int(lot_id))
            if not lot or lot.warehouse_id != request.warehouse_id or lot.product_id != item.product_id or lot.location_id != location_id:
                raise ValueError(f"Lô được chỉ định của sản phẩm {item.sku} không hợp lệ.")
            if (lot.quantity_on_hand - lot.locked_quantity
                    - _reserved_for_lot(db, lot.id, request.id) < quantity):
                raise ValueError(f"Lô của sản phẩm {item.sku} tại vị trí {location.code} không còn đủ tồn.")
        elif _available_at_location(db, request.warehouse_id, item.product_id, location_id, request.id) < quantity:
            raise ValueError(f"Sản phẩm {item.sku} tại vị trí {location.code} không còn đủ tồn.")
        planned_by_location[location_id] = planned_by_location.get(location_id, 0) + quantity

    planned_quantity = sum(planned_by_location.values())
    if planned_quantity != item.quantity:
        raise ValueError(
            f"Sản phẩm {item.sku} phải được chỉ định đủ {item.quantity} đơn vị, "
            f"hiện mới chỉ định {planned_quantity}."
        )

    item.allocations.clear()
    for allocation in planned:
        location_id = allocation["location_id"]
        lot_id = allocation.get("lot_id")
        quantity = allocation["quantity"]
        item.allocations.append(DeliveryAllocation(
            allocated_quantity=quantity,
            allocation_sequence=len(item.allocations) + 1,
            allocation_strategy="FEFO" if lot_id is not None else "LOCATION_STOCK",
            lot_id=lot_id,
            location_id=location_id,
            expiry_date=(db.get(InventoryLot, lot_id).expiry_date if lot_id is not None else None),
        ))


def create(
    db: Session,
    payload: DeliveryRequestCreate,
    created_by: str | None = None,
    distributor_id: int | None = None,
) -> DeliveryRequest:
    wh = db.get(Warehouse, payload.warehouse_id)
    if not wh:
        raise ValueError("Không tìm thấy kho.")
    if distributor_id is not None and wh.distributor_id is not None and wh.distributor_id != distributor_id:
        raise ValueError("Kho không thuộc Nhà phân phối hiện tại.")
    resolved_dist_id = distributor_id if distributor_id is not None else wh.distributor_id
    order_numbers = [order.order_number.strip() for order in payload.orders or []]
    normalized_order_numbers = [number.casefold() for number in order_numbers]
    if len(normalized_order_numbers) != len(set(normalized_order_numbers)):
        raise ValueError("Danh sách yêu cầu có số đơn hàng bị lặp.")
    existing_orders = db.scalars(
        select(DeliveryRequestOrder.order_number)
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
        .where(
            func.upper(DeliveryRequestOrder.order_number).in_([number.upper() for number in order_numbers]),
            DeliveryRequest.status != "CANCELLED",
        )
    ).all() if order_numbers else []
    if existing_orders:
        raise ValueError(
            "Các đơn đã được đưa vào yêu cầu xuất kho trước đó: "
            + ", ".join(sorted(set(existing_orders))[:20])
        )
    merged = {}
    employee_allocations = {}
    borrowed_employee_offsets = {}
    planned_allocations = {}
    for row in payload.items:
        row_product_id = canonical_product_id(db, row.product_id)
        if row.quantity <= 0 and not row.requested_quantity_raw:
            raise ValueError("Số lượng phải lớn hơn 0.")
        merged[row_product_id] = merged.get(row_product_id, 0) + row.quantity
        if row.employee_allocations:
            target = employee_allocations.setdefault(row_product_id, {})
            for employee, allocation in row.employee_allocations.items():
                emp_key = employee.strip().upper()
                if isinstance(allocation, dict):
                    existing = target.setdefault(emp_key, {})
                    existing["quantity"] = existing.get("quantity", 0) + int(allocation.get("quantity", 0))
                    for key in ("raw", "cartons", "boxes"):
                        if key in allocation:
                            existing[key] = allocation[key]
                else:
                    target[emp_key] = target.get(emp_key, 0) + int(allocation)
        if row.borrowed_employee_offsets:
            target = borrowed_employee_offsets.setdefault(row_product_id, {})
            for offset in row.borrowed_employee_offsets:
                offset_data = offset.model_dump()
                staff_code = offset_data["external_employee_code"].strip().upper()
                staff_key = staff_code.casefold()
                current = target.setdefault(staff_key, {
                    "external_employee_code": staff_code,
                    "external_employee_name": offset_data.get("external_employee_name"),
                    "employee_id": offset_data.get("employee_id"),
                    "quantity": 0,
                    "amount": 0.0,
                })
                current["quantity"] += int(offset_data["quantity"])
                current["amount"] += float(offset_data["amount"])
        if row.planned_allocations:
            planned_allocations.setdefault(row_product_id, []).extend(row.planned_allocations)
    employee_summaries = _validated_employee_summaries(db, payload.employee_summaries)
    resolved_vehicle_id = payload.vehicle_id
    resolved_driver_id = payload.driver_id
    if resolved_vehicle_id is not None:
        vehicle = db.get(Vehicle, resolved_vehicle_id)
        if not vehicle or not vehicle.is_active:
            raise ValueError("Xe giao hàng không tồn tại hoặc đang ngừng hoạt động.")
        if resolved_driver_id is None and vehicle.default_driver_id is not None:
            resolved_driver_id = vehicle.default_driver_id
    if resolved_driver_id is not None and not db.get(Employee, resolved_driver_id):
        raise ValueError("Không tìm thấy tài xế chính trong danh mục nhân viên.")

    request = DeliveryRequest(
        distributor_id=resolved_dist_id,
        code=_code(),
        warehouse_id=payload.warehouse_id,
        vehicle_id=resolved_vehicle_id,
        driver_id=resolved_driver_id,
        route_code=(payload.route_code or "").strip() or None,
        planned_weight_kg=payload.planned_weight_kg or 0,
        note=payload.note,
        created_by=created_by if created_by is not None else payload.created_by,
    )
    try:
        db.add(request)
        db.flush()
        raw_quantities = {
            canonical_product_id(db, row.product_id): row.requested_quantity_raw for row in payload.items
        }
        for product_id, quantity in merged.items():
            prod_obj = db.get(DistributorProduct, product_id)
            item = DeliveryRequestItem(request_id=request.id, product_id=product_id,
                                       invoice_product_id=prod_obj.invoice_product_id if prod_obj else None,
                                       quantity=quantity,
                                       requested_quantity_raw=raw_quantities.get(product_id),
                                       employee_allocations=employee_allocations.get(product_id),
                                       borrowed_employee_offsets=list(
                                           borrowed_employee_offsets.get(product_id, {}).values()
                                       ) or None,
                                       planned_allocations=planned_allocations.get(product_id))
            db.add(item)
            db.flush()
        for summary_data in employee_summaries:
            db.add(DeliveryRequestEmployeeSummary(
                delivery_request_id=request.id,
                **summary_data,
            ))
        if employee_summaries:
            db.flush()

        emp_lookup = {e.code.upper(): e for e in db.scalars(select(Employee)).all()}
        for order_data in payload.orders or []:
            emp_id = order_data.employee_id
            if emp_id is None and order_data.employee_code:
                emp_obj = emp_lookup.get(order_data.employee_code.strip().upper())
                emp_id = emp_obj.id if emp_obj else None
            dro = DeliveryRequestOrder(
                delivery_request_id=request.id,
                source_type=order_data.source_type,
                source_order_id=order_data.source_order_id,
                store_id=order_data.store_id,
                order_date=order_data.order_date,
                order_number=order_data.order_number,
                employee_id=emp_id,
                employee_code=order_data.employee_code.strip().upper(),
                employee_name=order_data.employee_name,
                customer_code=order_data.customer_code,
                customer_name=order_data.customer_name,
                amount=order_data.amount,
                returned_amount=order_data.returned_amount or 0,
                net_amount=order_data.net_amount if order_data.net_amount is not None else order_data.amount,
                delivery_status=order_data.delivery_status or "PENDING",
                payment_status=order_data.payment_status or "UNPAID",
                payment_method=order_data.payment_method,
                bank_ref=order_data.bank_ref,
                paid_at=order_data.paid_at,
                delivered_at=order_data.delivered_at,
                pod_image_url=order_data.pod_image_url,
                einvoice_status=order_data.einvoice_status or "NOT_ISSUED",
                note=order_data.note,
            )
            db.add(dro)
            if order_data.order_items:
                db.flush()
                for oi in order_data.order_items:
                    db.add(DeliveryRequestOrderItem(
                        delivery_request_order_id=dro.id,
                        product_id=canonical_product_id(db, oi.product_id),
                        ordered_qty=oi.ordered_qty,
                        delivered_qty=oi.ordered_qty,
                        returned_qty=0,
                        unit_price=oi.unit_price,
                        discount=oi.discount,
                        vat_rate=oi.vat_rate,
                        line_total=oi.line_total,
                    ))
        if payload.orders:
            db.flush()

        if payload.borrow_entries:
            if not payload.borrow_import_hash or not payload.borrow_filename:
                raise ValueError("Thiếu thông tin file nguồn cho phần hàng mượn.")
            create_posted_batch(
                db,
                import_hash=payload.borrow_import_hash,
                filename=payload.borrow_filename,
                entries=[entry.model_dump() for entry in payload.borrow_entries],
                created_by=created_by if created_by is not None else payload.created_by,
                source_request_id=request.id,
            )

        db.commit()
        return get(db, request.id)
    except Exception:
        db.rollback()
        raise


def plan(db: Session, payload: DeliveryRequestCreate) -> list[FefoPlanItem]:
    """Build a read-only FEFO plan grouped by location for admin confirmation."""
    if not db.get(Warehouse, payload.warehouse_id):
        raise ValueError("Không tìm thấy kho.")
    merged: dict[int, int] = {}
    for row in payload.items:
        row_product_id = canonical_product_id(db, row.product_id)
        if row.quantity <= 0 and not row.requested_quantity_raw:
            raise ValueError("Số lượng phải lớn hơn 0.")
        merged[row_product_id] = merged.get(row_product_id, 0) + row.quantity

    products = {
        product.id: product
        for product in db.scalars(select(DistributorProduct).where(DistributorProduct.id.in_(merged.keys()))).all()
    }
    directory = NppDirectory(db)
    result: list[FefoPlanItem] = []
    for product_id, quantity in merged.items():
        product = products.get(product_id)
        bpc = max(1, product.boxes_per_carton or 1) if product else 1
        npp_code, npp_name = (
            directory.label(product_id, product.sku, product.name) if product else (str(product_id), "Chưa đăng ký")
        )
        pick_rows: list[FefoPlanPick] = []
        picks, remaining = _fefo_picks(db, payload.warehouse_id, product_id, quantity)
        for location_id, lot_id, expiry_date, take, strategy in picks:
            location = db.get(WarehouseLocation, location_id) if location_id is not None else None
            lot = db.get(InventoryLot, lot_id) if lot_id is not None else None
            pick_rows.append(FefoPlanPick(
                lot_id=lot_id,
                location_code=location.code if location else None,
                location_id=location_id,
                lot_number=lot.lot_number if lot else None,
                expiry_date=expiry_date,
                quantity=take,
                cartons=take // bpc,
                loose_boxes=take % bpc,
                allocation_strategy=strategy,
            ))
        result.append(FefoPlanItem(
            product_id=product_id,
            sku=npp_code,
            product_name=npp_name,
            quantity=quantity,
            boxes_per_carton=bpc,
            cartons=quantity // bpc,
            loose_boxes=quantity % bpc,
            planned_quantity=quantity - remaining,
            shortage_quantity=remaining,
            picks=pick_rows,
        ))
    return result


def _enrich_requests_with_dms_spec(db: Session, requests: list[DeliveryRequest]) -> None:
    """Resolve boxes_per_carton and unit_name strictly from distributor_products (Sản phẩm DMS)
    and its linked invoice_product — never from the unused `products` master table."""
    items = [it for req in requests if req for it in (req.items or [])]
    if not items:
        return

    inv_ids: set[int] = set()
    skus: set[str] = set()
    for it in items:
        if it.invoice_product_id:
            inv_ids.add(it.invoice_product_id)
        prod = it.product
        if not prod:
            continue
        if prod.invoice_product_id:
            inv_ids.add(prod.invoice_product_id)
        for code in (prod.npp_code, prod.sku):
            c = (code or "").strip().upper()
            if c:
                skus.add(c)

    if not inv_ids and not skus:
        return

    filters = []
    if inv_ids:
        filters.append(DistributorProduct.invoice_product_id.in_(inv_ids))
    if skus:
        filters.append(func.upper(DistributorProduct.distributor_sku).in_(skus))
        filters.append(func.upper(DistributorProduct.invoice_product_code).in_(skus))

    dp_rows = db.scalars(
        select(DistributorProduct)
        .options(selectinload(DistributorProduct.invoice_product))
        .where(or_(*filters))
    ).all()

    by_inv_id: dict[int, DistributorProduct] = {}
    by_sku: dict[str, DistributorProduct] = {}
    by_inv_code: dict[str, DistributorProduct] = {}

    def _prefer(existing: DistributorProduct | None, cand: DistributorProduct) -> DistributorProduct:
        if existing is None:
            return cand
        if int(cand.boxes_per_carton or 1) > int(existing.boxes_per_carton or 1):
            return cand
        return existing

    for dp in dp_rows:
        if dp.invoice_product_id:
            by_inv_id[dp.invoice_product_id] = _prefer(by_inv_id.get(dp.invoice_product_id), dp)
        dsku = (dp.distributor_sku or "").strip().upper()
        if dsku:
            by_sku[dsku] = _prefer(by_sku.get(dsku), dp)
        icode = (dp.invoice_product_code or "").strip().upper()
        if icode:
            by_inv_code[icode] = _prefer(by_inv_code.get(icode), dp)

    for it in items:
        prod = it.product
        dp: DistributorProduct | None = None
        eff_inv_id = it.invoice_product_id or (prod.invoice_product_id if prod else None)
        if eff_inv_id and eff_inv_id in by_inv_id:
            dp = by_inv_id[eff_inv_id]
        if dp is None and prod:
            for code in (prod.npp_code, prod.sku):
                c = (code or "").strip().upper()
                if not c:
                    continue
                dp = by_sku.get(c) or by_inv_code.get(c)
                if dp is not None:
                    break
        if dp is not None:
            it._resolved_boxes_per_carton = max(1, int(dp.boxes_per_carton or 1))
            inv_u = (getattr(dp.invoice_product, "unit_name", None) or "").strip() if dp.invoice_product else ""
            dp_u = (dp.unit or "").strip()
            it._resolved_unit_name = inv_u or dp_u or None
        else:
            it._resolved_boxes_per_carton = 1
            it._resolved_unit_name = None


def get(db: Session, request_id: int):
    request = db.scalar(select(DeliveryRequest).options(
        selectinload(DeliveryRequest.items)
        .selectinload(DeliveryRequestItem.allocations)
        .options(
            selectinload(DeliveryAllocation.location),
            selectinload(DeliveryAllocation.lot),
        ),
        selectinload(DeliveryRequest.items)
        .selectinload(DeliveryRequestItem.product)
        .options(npp_eager_options()),
        selectinload(DeliveryRequest.employee_summaries),
        selectinload(DeliveryRequest.orders),
    ).where(DeliveryRequest.id == request_id))
    if request is not None:
        _enrich_requests_with_dms_spec(db, [request])
    return _with_stock(db, request)


def list_(db: Session, status: str | None = None, distributor_id: int | None = None):
    """Lightweight list query for the queue/admin UI.

    Loads requests + their items + the related Product in a single joined
    select (no allocations needed for list views). This keeps the response
    small and avoids N+1 lazy loads on the @property sku/product_name fields
    and on the allocations relationship (which is only loaded by the detail
    endpoint via get()).
    """
    stmt = select(DeliveryRequest).options(
        selectinload(DeliveryRequest.items)
        .selectinload(DeliveryRequestItem.product)
        .options(npp_eager_options()),
        selectinload(DeliveryRequest.employee_summaries),
    ).order_by(DeliveryRequest.created_at.desc())
    if distributor_id is not None:
        stmt = stmt.where(DeliveryRequest.distributor_id == distributor_id)
    if status:
        stmt = stmt.where(DeliveryRequest.status == status.upper())
    results = list(db.scalars(stmt).all())
    _enrich_requests_with_dms_spec(db, results)
    return results


def _with_stock(db: Session, request: DeliveryRequest | None):
    if request is None:
        return None
    for item in request.items:
        available = _legacy_available(db, request.warehouse_id, item.product_id, request.id)
        lot_stock = db.scalar(select(func.coalesce(func.sum(
            InventoryLot.quantity_on_hand - InventoryLot.locked_quantity
        ), 0)).join(
            WarehouseLocation, WarehouseLocation.id == InventoryLot.location_id
        ).where(
            InventoryLot.warehouse_id == request.warehouse_id,
            InventoryLot.product_id == item.product_id,
            WarehouseLocation.is_active.is_(True),
        )) or 0
        item.available_quantity = int(available + lot_stock)
        item.shortage_quantity = max(0, item.quantity - item.available_quantity)
    return request


def transition(
    db: Session,
    request_id: int,
    action: str,
    performed_by: str | None = None,
):
    request = db.scalar(select(DeliveryRequest).options(
        selectinload(DeliveryRequest.items).selectinload(DeliveryRequestItem.allocations)
    ).where(DeliveryRequest.id == request_id).with_for_update())
    if not request:
        raise ValueError("Không tìm thấy yêu cầu xuất kho.")
    expected = {
        "submit": {"DRAFT"},
        "receive": {"SUBMITTED"},
        "complete": {"SUBMITTED", "RECEIVED"},
        "cancel": {"DRAFT", "SUBMITTED", "RECEIVED"}
    }
    if action not in expected or request.status not in expected[action]:
        raise ValueError(f"Không thể {action} khi yêu cầu đang ở trạng thái {request.status}.")
    now = datetime.utcnow()
    from app.core.timezone import vn_today
    from app.services.accounting_period_service import ensure_period_not_locked
    ensure_period_not_locked(
        db,
        vn_today(),
        distributor_id=request.distributor_id,
        action_label=f"{action} phiếu xuất kho {request.code}",
    )
    try:
        if action == "submit":
            for item in request.items:
                _allocate(db, request, item)
            request.status, request.submitted_at = "SUBMITTED", now
            request.approved_at, request.approved_by = now, performed_by
        elif action == "receive":
            request.status, request.received_at = "RECEIVED", now
        elif action == "cancel":
            rollback_request_borrows(db, request.id)
            request.status, request.cancelled_at = "CANCELLED", now
            from app.models.inventory import DeliveryOrder, DeliveryOrderSource
            linked_dos = db.scalars(
                select(DeliveryOrder)
                .options(selectinload(DeliveryOrder.sources))
                .where(DeliveryOrder.delivery_request_id == request.id)
            ).all()
            for linked_do in linked_dos:
                if linked_do.status == "ASSIGNED":
                    linked_do.status = "DRAFT"
                    linked_do.delivery_request_id = None
                    linked_do.updated_at = now
                for src in linked_do.sources:
                    src.delivery_request_order_id = None
        else:
            summaries = db.scalars(
                select(DeliveryRequestEmployeeSummary).where(
                    DeliveryRequestEmployeeSummary.delivery_request_id == request.id
                )
            ).all()
            for summary in summaries:
                amount = float(summary.amount)
                if not isfinite(amount) or amount < 0 or amount > 999999999999.99:
                    raise ValueError(
                        f"Không thể hoàn tất: số tiền công nợ của nhân viên {summary.employee_code} không hợp lệ."
                    )
                if amount > 0 and summary.employee_id is None:
                    raise ValueError(
                        "Không thể hoàn tất: có nhân viên ghi công nợ chưa được liên kết với nhân viên trong hệ thống."
                    )
            for item in request.items:
                for allocation in item.allocations:
                    qty = allocation.allocated_quantity
                    if allocation.lot_id:
                        lot = db.scalar(select(InventoryLot).where(
                            InventoryLot.id == allocation.lot_id).with_for_update())
                        if not lot or lot.quantity_on_hand - lot.locked_quantity < qty:
                            raise ValueError("Tồn kho lô không đủ để hoàn tất yêu cầu.")
                        lot.quantity_on_hand -= qty
                    elif allocation.location_id is not None:
                        avail = _available_at_location(
                            db, request.warehouse_id, item.product_id, allocation.location_id, request.id
                        )
                        if avail < qty:
                            raise ValueError(f"Tồn kho sản phẩm {item.sku} tại vị trí không đủ để hoàn tất yêu cầu.")
                    db.add(InventoryTransaction(
                        code=f"ITT-{now:%y%m%d%H%M%S}-{uuid4().hex[:6].upper()}",
                        type="OUT", warehouse_id=request.warehouse_id, product_id=item.product_id,
                        invoice_product_id=item.invoice_product_id,
                        quantity=-qty, lot_id=allocation.lot_id, location_id=allocation.location_id,
                        expiry_date=allocation.expiry_date, ref_type="DR", ref_code=request.code,
                        note=request.note, created_by=request.created_by))

            offset_completed_delivery(db, request, now)

            # Record debt into ledger for each employee summary
            for summary in summaries:
                if summary.employee_id and summary.amount > 0:
                    existing_entry = db.scalar(
                        select(DebtLedgerEntry).where(
                            DebtLedgerEntry.source_type == "DELIVERY_REQUEST",
                            DebtLedgerEntry.source_id == request.id,
                            DebtLedgerEntry.party_type == "EMPLOYEE",
                            DebtLedgerEntry.party_id == summary.employee_id,
                            DebtLedgerEntry.entry_type == "DELIVERY_ISSUE",
                        )
                    )
                    if not existing_entry:
                        db.add(DebtLedgerEntry(
                            party_type="EMPLOYEE",
                            party_id=summary.employee_id,
                            entry_type="DELIVERY_ISSUE",
                            amount=summary.amount,
                            source_type="DELIVERY_REQUEST",
                            source_id=request.id,
                            source_code=request.code,
                            document_date=now,
                            note=f"Xuất hàng phiếu {request.code} ({summary.employee_code})",
                            created_by=request.created_by,
                        ))

            if request.received_at is None:
                request.received_at = now
            request.status, request.completed_at = "COMPLETED", now
            from app.models.inventory import DeliveryOrder
            for linked_do in db.scalars(
                select(DeliveryOrder).where(
                    DeliveryOrder.delivery_request_id == request.id,
                    DeliveryOrder.status == "ASSIGNED",
                )
            ).all():
                linked_do.status = "IN_TRANSIT"
                linked_do.updated_at = now
            for order in db.scalars(
                select(DeliveryRequestOrder).where(
                    DeliveryRequestOrder.delivery_request_id == request.id,
                    DeliveryRequestOrder.delivery_status == "PENDING",
                )
            ).all():
                order.delivery_status = "IN_TRANSIT"
        db.commit()
        return get(db, request_id)
    except Exception:
        db.rollback()
        raise


def update(db: Session, request_id: int, payload: DeliveryRequestCreate) -> DeliveryRequest:
    request = db.scalar(select(DeliveryRequest).options(
        selectinload(DeliveryRequest.items),
        selectinload(DeliveryRequest.employee_summaries),
        selectinload(DeliveryRequest.orders),
    ).where(DeliveryRequest.id == request_id).with_for_update())
    if not request:
        raise ValueError("Không tìm thấy yêu cầu xuất kho.")
    if request.status != "DRAFT":
        raise ValueError(f"Chỉ có thể cập nhật yêu cầu ở trạng thái DRAFT. Trạng thái hiện tại: {request.status}")
    if not db.get(Warehouse, payload.warehouse_id):
        raise ValueError("Không tìm thấy kho.")
    if request.employee_summaries and payload.employee_summaries is None:
        raise ValueError(
            "Phiếu có công nợ nhân viên; cần gửi lại bảng tổng hợp công nợ đã xác nhận khi cập nhật."
        )
    employee_summaries = _validated_employee_summaries(db, payload.employee_summaries)
    if request.employee_summaries and not employee_summaries:
        raise ValueError("Không thể xóa toàn bộ bảng tổng hợp công nợ khỏi phiếu đã có nhân viên.")

    merged = {}
    employee_allocations = {}
    borrowed_employee_offsets = {}
    planned_allocations = {}
    for row in payload.items:
        row_product_id = canonical_product_id(db, row.product_id)
        if row.quantity <= 0 and not row.requested_quantity_raw:
            raise ValueError("Số lượng phải lớn hơn 0.")
        merged[row_product_id] = merged.get(row_product_id, 0) + row.quantity
        if row.employee_allocations:
            target = employee_allocations.setdefault(row_product_id, {})
            for employee, allocation in row.employee_allocations.items():
                emp_key = employee.strip().upper()
                if isinstance(allocation, dict):
                    existing = target.setdefault(emp_key, {})
                    existing["quantity"] = existing.get("quantity", 0) + int(allocation.get("quantity", 0))
                    for key in ("raw", "cartons", "boxes"):
                        if key in allocation:
                            existing[key] = allocation[key]
                else:
                    target[emp_key] = target.get(emp_key, 0) + int(allocation)
        if row.borrowed_employee_offsets:
            target = borrowed_employee_offsets.setdefault(row_product_id, {})
            for offset in row.borrowed_employee_offsets:
                offset_data = offset.model_dump()
                staff_code = offset_data["external_employee_code"].strip().upper()
                staff_key = staff_code.casefold()
                current = target.setdefault(staff_key, {
                    "external_employee_code": staff_code,
                    "external_employee_name": offset_data.get("external_employee_name"),
                    "employee_id": offset_data.get("employee_id"),
                    "quantity": 0,
                    "amount": 0.0,
                })
                current["quantity"] += int(offset_data["quantity"])
                current["amount"] += float(offset_data["amount"])
        if row.planned_allocations:
            planned_allocations.setdefault(row_product_id, []).extend(row.planned_allocations)

    try:
        request.warehouse_id = payload.warehouse_id
        request.note = payload.note
        
        request.items.clear()
        db.flush()

        if payload.employee_summaries is not None:
            request.employee_summaries.clear()
        
        # Create new items
        raw_quantities = {
            canonical_product_id(db, row.product_id): row.requested_quantity_raw for row in payload.items
        }
        for product_id, quantity in merged.items():
            prod_obj = db.get(DistributorProduct, product_id)
            request.items.append(DeliveryRequestItem(
                product_id=product_id,
                invoice_product_id=prod_obj.invoice_product_id if prod_obj else None,
                quantity=quantity,
                requested_quantity_raw=raw_quantities.get(product_id),
                employee_allocations=employee_allocations.get(product_id),
                borrowed_employee_offsets=list(
                    borrowed_employee_offsets.get(product_id, {}).values()
                ) or None,
                planned_allocations=planned_allocations.get(product_id),
            ))
        if payload.employee_summaries is not None:
            request.employee_summaries.extend(
                DeliveryRequestEmployeeSummary(**summary_data)
                for summary_data in employee_summaries
            )

        if payload.orders is not None:
            request.orders.clear()
            emp_lookup = {e.code.upper(): e for e in db.scalars(select(Employee)).all()}
            for order_data in payload.orders:
                emp_id = order_data.employee_id
                if emp_id is None and order_data.employee_code:
                    emp_obj = emp_lookup.get(order_data.employee_code.strip().upper())
                    emp_id = emp_obj.id if emp_obj else None
                request.orders.append(DeliveryRequestOrder(
                    order_date=order_data.order_date,
                    order_number=order_data.order_number,
                    employee_id=emp_id,
                    employee_code=order_data.employee_code.strip().upper(),
                    employee_name=order_data.employee_name,
                    customer_code=order_data.customer_code,
                    customer_name=order_data.customer_name,
                    amount=order_data.amount,
                    payment_status=order_data.payment_status or "UNPAID",
                    payment_method=order_data.payment_method,
                    bank_ref=order_data.bank_ref,
                    paid_at=order_data.paid_at,
                    note=order_data.note,
                ))
        
        db.commit()
        return get(db, request.id)
    except Exception:
        db.rollback()
        raise


def delete(db: Session, request_id: int):
    request = db.scalar(select(DeliveryRequest).where(DeliveryRequest.id == request_id).with_for_update())
    if not request:
        raise ValueError("Không tìm thấy yêu cầu xuất kho.")
    if request.status != "DRAFT":
        raise ValueError(f"Chỉ có thể xóa yêu cầu ở trạng thái DRAFT. Trạng thái hiện tại: {request.status}")
    
    try:
        rollback_request_borrows(db, request.id)
        db.delete(request)
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise


def get_settlement(db: Session, request_id: int) -> dict:
    req = db.scalar(
        select(DeliveryRequest).options(
            selectinload(DeliveryRequest.employee_summaries),
            selectinload(DeliveryRequest.orders),
            selectinload(DeliveryRequest.items).selectinload(DeliveryRequestItem.product),
        ).where(DeliveryRequest.id == request_id)
    )
    if not req:
        raise ValueError("Không tìm thấy yêu cầu xuất kho.")
    
    returns = db.scalars(
        select(DeliveryReturn)
        .options(
            selectinload(DeliveryReturn.employee),
            selectinload(DeliveryReturn.order),
            selectinload(DeliveryReturn.items).selectinload(DeliveryReturnItem.product),
            selectinload(DeliveryReturn.items).selectinload(DeliveryReturnItem.location),
            selectinload(DeliveryReturn.items).selectinload(DeliveryReturnItem.lot),
        )
        .where(DeliveryReturn.delivery_request_id == request_id)
        .order_by(DeliveryReturn.created_at.desc())
    ).all()

    received_returns = [r for r in returns if r.status in ("WAREHOUSE_RECEIVED", "APPROVED")]
    returned_order_ids = {r.order_id for r in received_returns if r.order_id}

    def _order_net(o: DeliveryRequestOrder) -> float:
        if o.net_amount is not None:
            return float(o.net_amount)
        return max(0.0, float(o.amount or 0) - float(o.returned_amount or 0))

    total_orders_count = len(req.orders)
    orders_total_amount = sum(float(o.amount) for o in req.orders)
    summaries_total_amount = sum(float(s.amount) for s in req.employee_summaries)
    total_amount = orders_total_amount if orders_total_amount > 0 else summaries_total_amount

    total_paid_bank = sum(_order_net(o) for o in req.orders if o.payment_method == "BANK" and o.payment_status in ("PAID", "PAID_BANK"))
    total_paid_cash = sum(_order_net(o) for o in req.orders if o.payment_method == "CASH" and o.payment_status in ("PAID", "PAID_CASH"))
    total_transferred_debt = sum(_order_net(o) for o in req.orders if o.payment_method == "DEBT" or o.payment_status == "TRANSFERRED_DEBT")

    # total_returned counts only warehouse-confirmed returns + legacy orders marked RETURNED
    total_returned = sum(float(r.amount) for r in received_returns) + sum(
        float(o.amount) for o in req.orders
        if (o.payment_method == "RETURN" or o.payment_status == "RETURNED") and o.id not in returned_order_ids
    )

    order_ids = [o.id for o in req.orders]
    alloc_sums = {}
    if order_ids:
        alloc_rows = db.execute(
            select(PaymentAllocation.order_id, func.coalesce(func.sum(PaymentAllocation.amount), 0))
            .where(PaymentAllocation.order_id.in_(order_ids))
            .group_by(PaymentAllocation.order_id)
        ).all()
        alloc_sums = {row[0]: float(row[1]) for row in alloc_rows}

    total_unpaid = sum(
        (max(0.0, _order_net(o) - alloc_sums.get(o.id, 0.0))
         if o.payment_status not in ("PAID", "PAID_BANK", "PAID_CASH", "RETURNED", "TRANSFERRED_DEBT")
         else 0.0)
        for o in req.orders
    )

    emp_settlements = []
    for s in req.employee_summaries:
        emp_orders = [o for o in req.orders if o.employee_code == s.employee_code]
        emp_orders_amt = sum(float(o.amount) for o in emp_orders)
        emp_bank = sum(
            alloc_sums[o.id] if o.id in alloc_sums
            else (_order_net(o) if o.payment_method == "BANK" and o.payment_status in ("PAID", "PAID_BANK") else 0.0)
            for o in emp_orders
        )
        emp_cash = sum(_order_net(o) for o in emp_orders if o.payment_method == "CASH" and o.payment_status in ("PAID", "PAID_CASH"))
        emp_debt = sum(_order_net(o) for o in emp_orders if o.payment_method == "DEBT" or o.payment_status == "TRANSFERRED_DEBT")
        
        emp_ret = sum(float(r.amount) for r in received_returns if r.employee_id == s.employee_id) + sum(
            float(o.amount) for o in emp_orders
            if (o.payment_method == "RETURN" or o.payment_status == "RETURNED") and o.id not in returned_order_ids
        )
        emp_unpaid = sum(
            (max(0.0, _order_net(o) - alloc_sums.get(o.id, 0.0))
             if o.payment_status not in ("PAID", "PAID_BANK", "PAID_CASH", "RETURNED", "TRANSFERRED_DEBT")
             else 0.0)
            for o in emp_orders
        )

        allocated = float(s.amount)
        remaining_cash_to_turn_in = max(0.0, allocated - emp_bank - emp_debt - emp_ret)

        emp_settlements.append({
            "employee_id": s.employee_id,
            "employee_code": s.employee_code,
            "employee_name": s.employee_name,
            "allocated_amount": allocated,
            "orders_count": len(emp_orders),
            "orders_amount": emp_orders_amt,
            "paid_bank": emp_bank,
            "paid_cash": emp_cash,
            "transferred_debt": emp_debt,
            "returned": emp_ret,
            "unpaid": emp_unpaid,
            "remaining_cash_to_turn_in": remaining_cash_to_turn_in,
            "difference": emp_orders_amt - allocated,
        })

    items_list = [
        {
            "id": it.id,
            "product_id": it.product_id,
            "sku": it.sku,
            "product_name": it.product_name,
            "quantity": it.quantity,
            "cartons": it.cartons,
            "loose_boxes": it.loose_boxes,
            "boxes_per_carton": it.boxes_per_carton,
        }
        for it in req.items
    ]

    return {
        "request_id": req.id,
        "request_code": req.code,
        "request_status": req.status,
        "warehouse_id": req.warehouse_id,
        "total_orders_count": total_orders_count,
        "total_amount": total_amount,
        "total_paid_bank": total_paid_bank,
        "total_paid_cash": total_paid_cash,
        "total_transferred_debt": total_transferred_debt,
        "total_returned": total_returned,
        "total_unpaid": total_unpaid,
        "difference": orders_total_amount - summaries_total_amount,
        "employee_settlements": emp_settlements,
        "orders": req.orders,
        "returns": returns,
        "items": items_list,
    }


def list_daily_settlements(
    db: Session,
    from_date: date,
    to_date: date,
    warehouse_id: int | None = None,
    distributor_id: int | None = None,
) -> list[dict]:
    if to_date < from_date:
        raise ValueError("Ngày kết thúc phải bằng hoặc sau ngày bắt đầu.")
    if (to_date - from_date).days > 92:
        raise ValueError("Mỗi lần tra cứu tối đa 93 ngày.")

    # completed_at is stored as naive UTC; settlement dates follow Vietnam local time.
    utc_offset = timedelta(hours=7)
    start_utc = datetime.combine(from_date, time.min) - utc_offset
    end_utc = datetime.combine(to_date + timedelta(days=1), time.min) - utc_offset
    statement = (
        select(DeliveryRequest)
        .options(
            selectinload(DeliveryRequest.employee_summaries),
            selectinload(DeliveryRequest.orders),
            selectinload(DeliveryRequest.warehouse),
            selectinload(DeliveryRequest.items)
            .selectinload(DeliveryRequestItem.product)
            .options(npp_eager_options()),
        )
        .where(
            DeliveryRequest.status == "COMPLETED",
            DeliveryRequest.completed_at >= start_utc,
            DeliveryRequest.completed_at < end_utc,
        )
        .order_by(DeliveryRequest.completed_at, DeliveryRequest.id)
    )
    if distributor_id is not None:
        statement = statement.where(DeliveryRequest.distributor_id == distributor_id)
    if warehouse_id is not None:
        statement = statement.where(DeliveryRequest.warehouse_id == warehouse_id)
    requests = db.scalars(statement).all()
    if not requests:
        return []

    receipt_rows = db.execute(
        select(
            CashReceipt.settlement_date,
            CashReceipt.party_id,
            func.coalesce(func.sum(CashReceipt.amount), 0),
        )
        .where(
            CashReceipt.party_type == "EMPLOYEE",
            CashReceipt.settlement_date >= from_date,
            CashReceipt.settlement_date <= to_date,
        )
        .group_by(CashReceipt.settlement_date, CashReceipt.party_id)
    ).all()
    remitted_by_date_employee = {
        (row[0], row[1]): float(row[2]) for row in receipt_rows
    }

    returns = db.scalars(
        select(DeliveryReturn)
        .options(
            selectinload(DeliveryReturn.employee),
            selectinload(DeliveryReturn.items).selectinload(DeliveryReturnItem.product),
        )
        .where(
            DeliveryReturn.delivery_request_id.in_([request.id for request in requests]),
            DeliveryReturn.status.in_(("WAREHOUSE_RECEIVED", "APPROVED")),
        )
    ).all()
    returns_by_request: dict[int, list[DeliveryReturn]] = {}
    for return_record in returns:
        returns_by_request.setdefault(return_record.delivery_request_id, []).append(return_record)

    all_order_ids = [order.id for req in requests for order in req.orders if order.id]
    alloc_sums = {}
    if all_order_ids:
        alloc_rows = db.execute(
            select(PaymentAllocation.order_id, func.coalesce(func.sum(PaymentAllocation.amount), 0))
            .where(PaymentAllocation.order_id.in_(all_order_ids))
            .group_by(PaymentAllocation.order_id)
        ).all()
        alloc_sums = {row[0]: float(row[1]) for row in alloc_rows}

    employee_day_bank_rows = db.execute(
        select(
            PaymentAllocation.settlement_date,
            PaymentAllocation.employee_id,
            func.coalesce(func.sum(PaymentAllocation.amount), 0),
        )
        .where(
            PaymentAllocation.order_id.is_(None),
            PaymentAllocation.settlement_date >= from_date,
            PaymentAllocation.settlement_date <= to_date,
            PaymentAllocation.employee_id.is_not(None),
        )
        .group_by(PaymentAllocation.settlement_date, PaymentAllocation.employee_id)
    ).all()
    employee_day_bank = {
        (row[0], row[1]): float(row[2]) for row in employee_day_bank_rows
    }

    # Bút toán điều chỉnh chênh lệch giá khi khớp đơn DMS đánh lại (ORDER_RECONCILE)
    # document_date đã được gán theo ngày nhỏ nhất (ngày thực giao) -> tự động cộng/trừ vào đúng Quyết toán ngày đó
    reconcile_adj_by_date_emp: dict[tuple[date, int], float] = {}
    reconcile_entries = db.execute(
        select(
            DebtLedgerEntry.party_id,
            DebtLedgerEntry.amount,
            func.coalesce(DebtLedgerEntry.document_date, DebtLedgerEntry.created_at),
        ).where(
            DebtLedgerEntry.party_type == "EMPLOYEE",
            DebtLedgerEntry.source_type == "ORDER_RECONCILE",
            func.coalesce(DebtLedgerEntry.document_date, DebtLedgerEntry.created_at) >= start_utc,
            func.coalesce(DebtLedgerEntry.document_date, DebtLedgerEntry.created_at) < end_utc,
        )
    ).all()
    for emp_id_val, amt_val, doc_dt in reconcile_entries:
        if emp_id_val is None or doc_dt is None:
            continue
        b_date = (doc_dt.replace(tzinfo=timezone.utc) + utc_offset).date()
        reconcile_adj_by_date_emp[(b_date, int(emp_id_val))] = (
            reconcile_adj_by_date_emp.get((b_date, int(emp_id_val)), 0.0) + float(amt_val or 0.0)
        )

    totals: dict[tuple[date, int | None, str], dict] = {}
    for request in requests:
        completed_at = request.completed_at
        if completed_at is None:
            continue
        business_date = (completed_at.replace(tzinfo=timezone.utc) + utc_offset).date()
        request_returns = returns_by_request.get(request.id, [])
        returned_order_ids = {record.order_id for record in request_returns if record.order_id}
        orders_by_code: dict[str, list[DeliveryRequestOrder]] = {}
        for order in request.orders:
            orders_by_code.setdefault(order.employee_code.upper(), []).append(order)
        summaries_by_code = {
            summary.employee_code.upper(): summary
            for summary in request.employee_summaries
        }
        employee_codes = set(summaries_by_code) | set(orders_by_code)

        for employee_code in employee_codes:
            summary = summaries_by_code.get(employee_code)
            employee_orders = orders_by_code.get(employee_code, [])
            order_amount = sum(float(order.amount) for order in employee_orders)
            allocated_amount = (
                float(summary.amount)
                if summary is not None
                else order_amount
            )
            paid_bank = sum(
                alloc_sums[order.id] if order.id in alloc_sums
                else (float(order.amount) if order.payment_method == "BANK" and order.payment_status in ("PAID", "PAID_BANK") else 0.0)
                for order in employee_orders
            )
            paid_cash = sum(
                float(order.amount) for order in employee_orders
                if order.payment_method == "CASH" and order.payment_status in ("PAID", "PAID_CASH")
            )
            transferred_debt = sum(
                float(order.amount) for order in employee_orders
                if order.payment_method == "DEBT" or order.payment_status == "TRANSFERRED_DEBT"
            )
            employee_id = (
                summary.employee_id if summary is not None
                else next((order.employee_id for order in employee_orders if order.employee_id is not None), None)
            )
            employee_returns = [
                record for record in request_returns
                if record.employee_id == employee_id
                or (
                    employee_id is None
                    and record.employee
                    and record.employee.code.upper() == employee_code
                )
            ]
            returned_amount = sum(float(record.amount) for record in employee_returns)
            returned_amount += sum(
                float(order.amount) for order in employee_orders
                if (order.payment_method == "RETURN" or order.payment_status == "RETURNED")
                and order.id not in returned_order_ids
            )
            unpaid = sum(
                (max(0.0, float(order.amount) - alloc_sums.get(order.id, 0.0))
                 if order.payment_status not in ("PAID", "PAID_BANK", "PAID_CASH", "RETURNED", "TRANSFERRED_DEBT")
                 else 0.0)
                for order in employee_orders
            )
            remaining_cash = max(
                0.0,
                allocated_amount - paid_bank - transferred_debt - returned_amount,
            )
            difference = order_amount - allocated_amount
            employee_name = (
                summary.employee_name if summary is not None
                else next((order.employee_name for order in employee_orders if order.employee_name), None)
            )
            key = (business_date, employee_id, employee_code)
            row = totals.setdefault(key, {
                "settlement_date": business_date,
                "employee_id": employee_id,
                "employee_code": employee_code,
                "employee_name": employee_name,
                "delivery_requests_count": 0,
                "allocated_amount": 0.0,
                "orders_count": 0,
                "orders_amount": 0.0,
                "paid_bank": 0.0,
                "paid_cash": 0.0,
                "transferred_debt": 0.0,
                "returned": 0.0,
                "unpaid": 0.0,
                "remaining_employee_debt": 0.0,
                "cash_remitted": 0.0,
                "difference": 0.0,
                "products": [],
                "orders": [],
                "requests": [],
                "_request_ids": set(),
                "_order_ids": set(),
                "_products_by_id": {},
            })
            if not row["employee_name"] and employee_name:
                row["employee_name"] = employee_name
            row["allocated_amount"] += allocated_amount
            row["orders_count"] += len(employee_orders)
            row["orders_amount"] += order_amount
            row["paid_bank"] += paid_bank
            row["paid_cash"] += paid_cash
            row["transferred_debt"] += transferred_debt
            row["returned"] += returned_amount
            row["unpaid"] += unpaid
            row["remaining_employee_debt"] += remaining_cash
            row["difference"] += difference

            prod_map = row["_products_by_id"]
            for item in request.items:
                emp_qty = 0
                if item.employee_allocations and isinstance(item.employee_allocations, dict):
                    for k, v in item.employee_allocations.items():
                        if k.upper() == employee_code.upper():
                            if isinstance(v, dict):
                                emp_qty = int(v.get("quantity", 0))
                            else:
                                try:
                                    emp_qty = int(v)
                                except (ValueError, TypeError):
                                    emp_qty = 0
                            break
                elif len(employee_codes) == 1:
                    emp_qty = item.quantity

                if emp_qty > 0:
                    prod = item.product
                    bpc = max(1, item.boxes_per_carton)
                    if item.product_id not in prod_map:
                        unit_name = "Hộp"
                        if prod and getattr(prod, "unit", None):
                            unit_name = prod.unit if isinstance(prod.unit, str) else getattr(prod.unit, "name", "Hộp")
                        prod_map[item.product_id] = {
                            "product_id": item.product_id,
                            "sku": item.sku,
                            "product_name": item.product_name,
                            "unit_name": unit_name,
                            "boxes_per_carton": bpc,
                            "quantity": 0,
                            "cartons": 0,
                            "loose_boxes": 0,
                            "returned_quantity": 0,
                            "returned_cartons": 0,
                            "returned_loose_boxes": 0,
                            "net_quantity": 0,
                            "net_cartons": 0,
                            "net_loose_boxes": 0,
                            "unit_price": None,
                            "amount": None,
                            "returned_amount": 0.0,
                            "net_amount": None,
                        }
                    rec = prod_map[item.product_id]
                    rec["quantity"] += emp_qty
                    rec["cartons"] = rec["quantity"] // bpc
                    rec["loose_boxes"] = rec["quantity"] % bpc

            for ret_slip in employee_returns:
                for ret_item in (ret_slip.items or []):
                    r_prod = ret_item.product
                    r_bpc = max(1, r_prod.boxes_per_carton or 1) if r_prod else 1
                    if ret_item.product_id not in prod_map:
                        r_unit_name = "Hộp"
                        if r_prod and getattr(r_prod, "unit", None):
                            r_unit_name = r_prod.unit if isinstance(r_prod.unit, str) else getattr(r_prod.unit, "name", "Hộp")
                        prod_map[ret_item.product_id] = {
                            "product_id": ret_item.product_id,
                            "sku": ret_item.sku or "",
                            "product_name": ret_item.product_name or "",
                            "unit_name": r_unit_name,
                            "boxes_per_carton": r_bpc,
                            "quantity": 0,
                            "cartons": 0,
                            "loose_boxes": 0,
                            "returned_quantity": 0,
                            "returned_cartons": 0,
                            "returned_loose_boxes": 0,
                            "net_quantity": 0,
                            "net_cartons": 0,
                            "net_loose_boxes": 0,
                            "unit_price": None,
                            "amount": None,
                            "returned_amount": 0.0,
                            "net_amount": None,
                        }
                    rec = prod_map[ret_item.product_id]
                    rec["returned_quantity"] += ret_item.quantity
                    rec["returned_cartons"] = rec["returned_quantity"] // rec["boxes_per_carton"]
                    rec["returned_loose_boxes"] = rec["returned_quantity"] % rec["boxes_per_carton"]
                    rec["returned_amount"] += float(ret_item.amount or 0.0)

            for order in employee_orders:
                if order.id not in row["_order_ids"]:
                    row["_order_ids"].add(order.id)
                    o_paid_bank = (
                        alloc_sums[order.id] if order.id in alloc_sums
                        else (float(order.amount) if order.payment_method == "BANK" and order.payment_status in ("PAID", "PAID_BANK") else 0.0)
                    )
                    o_paid_cash = (
                        float(order.amount) if order.payment_method == "CASH" and order.payment_status in ("PAID", "PAID_CASH") else 0.0
                    )
                    o_transferred_debt = (
                        float(order.amount) if order.payment_method == "DEBT" or order.payment_status == "TRANSFERRED_DEBT" else 0.0
                    )
                    is_returned = (order.payment_method == "RETURN" or order.payment_status == "RETURNED" or order.id in returned_order_ids)
                    if is_returned:
                        o_remaining = 0.0
                    else:
                        o_remaining = max(0.0, float(order.amount) - (o_paid_bank + o_paid_cash + o_transferred_debt))

                    row["orders"].append({
                        "id": order.id,
                        "order_number": order.order_number,
                        "order_date": order.order_date,
                        "delivery_request_id": request.id,
                        "delivery_request_code": request.code,
                        "customer_code": order.customer_code,
                        "customer_name": order.customer_name,
                        "amount": float(order.amount),
                        "paid_bank": o_paid_bank,
                        "paid_cash": o_paid_cash,
                        "transferred_debt": o_transferred_debt,
                        "remaining_unpaid": o_remaining,
                        "payment_status": order.payment_status,
                        "payment_method": order.payment_method,
                        "bank_ref": order.bank_ref,
                        "note": order.note,
                    })

            if request.id not in row["_request_ids"]:
                row["_request_ids"].add(request.id)
                row["delivery_requests_count"] += 1
                row["requests"].append({
                    "request_id": request.id,
                    "request_code": request.code,
                    "warehouse_id": request.warehouse_id,
                    "warehouse_name": request.warehouse.name,
                    "completed_at": completed_at,
                    "orders_count": len(employee_orders),
                })

    results = []
    for row in totals.values():
        reconcile_adj = round(
            reconcile_adj_by_date_emp.get((row["settlement_date"], row["employee_id"]), 0.0)
            if row["employee_id"] is not None
            else 0.0,
            2,
        )
        row["reconcile_adjustment"] = reconcile_adj
        employee_day_paid_bank = employee_day_bank.get(
            (row["settlement_date"], row["employee_id"]), 0.0
        )
        row["paid_bank"] += employee_day_paid_bank
        row["unpaid"] = max(0.0, row["unpaid"] - employee_day_paid_bank)
        row["remaining_employee_debt"] = max(
            0.0, row["remaining_employee_debt"] + reconcile_adj - employee_day_paid_bank
        )
        row["cash_remitted"] = remitted_by_date_employee.get(
            (row["settlement_date"], row["employee_id"]), 0.0
        )
        row["remaining_employee_debt"] = max(
            0.0, row["remaining_employee_debt"] - row["cash_remitted"]
        )
        row["cash_pending_remittance"] = row["remaining_employee_debt"]
        row.pop("_request_ids", None)
        row.pop("_order_ids", None)
        products_dict = row.pop("_products_by_id", {})
        for rec in products_dict.values():
            bpc = rec["boxes_per_carton"]
            net_q = max(0, rec["quantity"] - rec["returned_quantity"])
            rec["net_quantity"] = net_q
            rec["net_cartons"] = net_q // bpc
            rec["net_loose_boxes"] = net_q % bpc
            rec["net_amount"] = None
        row["products"] = sorted(products_dict.values(), key=lambda p: p["sku"])
        row["requests"].sort(key=lambda item: item["completed_at"])
        row["orders"].sort(key=lambda item: item["order_number"])
        results.append(row)
    return sorted(
        results,
        key=lambda row: (row["settlement_date"], row["employee_code"]),
        reverse=True,
    )



def settle_order_pay(
    db: Session,
    request_id: int,
    order_id: int,
    payment_method: str,
    paid_amount: float | None = None,
    bank_ref: str | None = None,
    note: str | None = None,
    created_by: str | None = None,
) -> DeliveryRequestOrder:
    order = db.scalar(
        select(DeliveryRequestOrder).where(
            DeliveryRequestOrder.delivery_request_id == request_id,
            DeliveryRequestOrder.id == order_id,
        ).with_for_update()
    )
    if not order:
        raise ValueError("Không tìm thấy đơn hàng trong phiếu xuất.")

    req_for_lock = db.get(DeliveryRequest, request_id)
    if req_for_lock is not None:
        from app.services.accounting_period_service import ensure_period_not_locked

        ensure_period_not_locked(
            db,
            req_for_lock.completed_at or req_for_lock.created_at or datetime.utcnow(),
            distributor_id=req_for_lock.distributor_id,
            action_label="ghi nhận thanh toán/quyết toán đơn giao hàng",
        )

    method_upper = (payment_method or "BANK").upper()
    if method_upper in ("BANK", "DEBT"):
        raise ValueError(
            "Không thể quyết toán công nợ theo từng đơn/chuyến. Kế toán cần xác nhận chuyển khoản tại màn hình Thu & Phân bổ chuyển khoản hoặc ghi nhận tiền mặt tại Quyết toán ngày."
        )
    if method_upper not in ("CASH", "RETURN"):
        raise ValueError("Hình thức không hợp lệ. Chỉ hỗ trợ ghi nhận tiền khách trả mặt hoặc lập phiếu hàng trả.")
    order.payment_method = method_upper
    if method_upper in ("BANK", "CASH"):
        order.payment_status = f"PAID_{method_upper}"
    elif method_upper == "DEBT":
        order.payment_status = "TRANSFERRED_DEBT"
    elif method_upper == "RETURN":
        order.payment_status = "RETURNED"
    else:
        order.payment_status = "PAID"

    if bank_ref:
        order.bank_ref = bank_ref
    if note:
        order.note = note
    order.paid_at = datetime.utcnow()

    amt_deduct = paid_amount if (paid_amount is not None and paid_amount > 0) else float(order.amount)

    if order.employee_id and amt_deduct > 0:
        if method_upper == "RETURN":
            # Auto-create DeliveryReturn if one does not exist yet
            existing_ret = db.scalar(
                select(DeliveryReturn).where(
                    DeliveryReturn.delivery_request_id == request_id,
                    DeliveryReturn.order_id == order.id,
                )
            )
            if not existing_ret:
                from app.crud.debt_ledger import create_delivery_return
                create_delivery_return(
                    db,
                    delivery_request_id=request_id,
                    employee_id=order.employee_id,
                    order_id=order.id,
                    amount=amt_deduct,
                    note=note or f"Khách không nhận đơn {order.order_number}",
                    created_by=created_by,
                )
    db.commit()
    return order



def import_orders_for_request(
    db: Session,
    request_id: int,
    orders_data: list[dict],
    replace_existing: bool = True,
) -> dict:
    req = db.scalar(
        select(DeliveryRequest).options(
            selectinload(DeliveryRequest.employee_summaries),
            selectinload(DeliveryRequest.orders),
        ).where(DeliveryRequest.id == request_id)
    )
    if not req:
        raise ValueError(f"Không tìm thấy yêu cầu xuất kho ID {request_id}.")

    from app.services.accounting_period_service import ensure_period_not_locked

    ensure_period_not_locked(
        db,
        req.completed_at or req.created_at or datetime.utcnow(),
        distributor_id=req.distributor_id,
        action_label="import đơn hàng vào chuyến giao",
    )

    if replace_existing:
        db.query(DeliveryRequestOrder).filter(
            DeliveryRequestOrder.delivery_request_id == request_id
        ).delete(synchronize_session=False)
        db.flush()

    employees = db.scalars(select(Employee)).all()
    emp_by_code = {e.code.upper(): e for e in employees}
    emp_by_name = {e.name.strip().lower(): e for e in employees if e.name}

    summary_by_code = {s.employee_code.upper(): s for s in (req.employee_summaries or [])}
    summary_by_name = {s.employee_name.strip().lower(): s for s in (req.employee_summaries or []) if s.employee_name}

    aliases = {
        "MG2003": "NV001",
        "MAI GOLD": "NV001",
        "MG200312": "NV009",
        "DUY PHƯỚC": "NV009",
    }
    col_to_nv_map = {
        "MG07730": "NV001",
        "MG09637": "NV002",
        "MG12028": "NV003",
        "MG120281": "NV004",
        "MG12885": "NV005",
        "MG2003": "NV006",
        "MG200312": "NV007",
    }
    summaries_are_nv_sequential = any(
        s.employee_code in ("NV001", "NV002", "NV003", "NV004", "NV005", "NV006", "NV007")
        for s in (req.employee_summaries or [])
    )

    for od in orders_data:
        emp_code = (od.get("employee_code") or "").strip().upper()
        emp_name = (od.get("employee_name") or "").strip()

        target_emp_id = None
        target_emp_code = emp_code
        target_emp_name = emp_name

        if summaries_are_nv_sequential and emp_code in col_to_nv_map:
            mapped_code = col_to_nv_map[emp_code]
            sum_obj = summary_by_code.get(mapped_code)
            if sum_obj:
                target_emp_id = sum_obj.employee_id
                target_emp_code = sum_obj.employee_code
                target_emp_name = sum_obj.employee_name or emp_name

        if target_emp_id is None:
            emp_obj = emp_by_code.get(emp_code)
            if not emp_obj and emp_name:
                emp_obj = emp_by_name.get(emp_name.lower())
            if not emp_obj and emp_code in summary_by_code:
                sum_obj = summary_by_code[emp_code]
                target_emp_id = sum_obj.employee_id
                target_emp_code = sum_obj.employee_code
                target_emp_name = sum_obj.employee_name or emp_name
            if not emp_obj and emp_name and emp_name.lower() in summary_by_name:
                sum_obj = summary_by_name[emp_name.lower()]
                target_emp_id = sum_obj.employee_id
                target_emp_code = sum_obj.employee_code
                target_emp_name = sum_obj.employee_name or emp_name
            if not emp_obj:
                alias = aliases.get(emp_code) or (aliases.get(emp_name.upper()) if emp_name else None)
                if alias:
                    emp_obj = emp_by_code.get(alias)
            if not emp_obj and emp_name:
                emp_name_lower = emp_name.lower()
                for e in employees:
                    el = e.name.strip().lower()
                    if emp_name_lower in el or el in emp_name_lower:
                        emp_obj = e
                        break

            if emp_obj:
                target_emp_id = emp_obj.id
                target_emp_code = emp_obj.code
                target_emp_name = emp_obj.name

        amt = float(od.get("amount") or 0.0)
        new_order = DeliveryRequestOrder(
            delivery_request_id=request_id,
            order_date=od.get("order_date"),
            order_number=od["order_number"],
            employee_id=target_emp_id,
            employee_code=target_emp_code,
            employee_name=target_emp_name,
            customer_code=od.get("customer_code"),
            customer_name=od.get("customer_name"),
            amount=amt,
            payment_status=od.get("payment_status") or "UNPAID",
            payment_method=od.get("payment_method"),
            bank_ref=od.get("bank_ref"),
            paid_at=od.get("paid_at"),
            note=od.get("note"),
        )
        db.add(new_order)

    db.commit()
    db.expire_all()
    return get_settlement(db, request_id)



def _clean_str(s: str | None) -> str:
    if not s:
        return ""
    return re.sub(r"[^A-Za-z0-9]", "", str(s)).upper()


def match_statements(
    db: Session,
    request_id: int,
    statements: list,
    auto_confirm: bool = False,
    created_by: str | None = None,
) -> dict:
    req = db.scalar(
        select(DeliveryRequest).options(
            selectinload(DeliveryRequest.orders)
        ).where(DeliveryRequest.id == request_id)
    )
    if not req:
        raise ValueError("Không tìm thấy yêu cầu xuất kho.")

    orders = req.orders
    order_by_clean_num = {_clean_str(o.order_number): o for o in orders if o.order_number}

    results = []
    matched_count = 0
    auto_confirmed_count = 0

    for stmt in statements:
        ref_no = getattr(stmt, "ref_number", None) or (stmt.get("ref_number") if isinstance(stmt, dict) else None)
        desc = getattr(stmt, "description", "") or (stmt.get("description", "") if isinstance(stmt, dict) else "")
        amount = float(getattr(stmt, "amount", 0.0) if hasattr(stmt, "amount") else (stmt.get("amount", 0.0) if isinstance(stmt, dict) else 0.0))

        clean_desc = _clean_str(desc)
        matched_order = None
        confidence = 0.0
        msg = ""

        # 1. Match by order number in description
        for clean_num, o in order_by_clean_num.items():
            if len(clean_num) >= 4 and clean_num in clean_desc:
                matched_order = o
                confidence = 1.0
                msg = f"Khớp chính xác số đơn hàng {o.order_number}"
                break

        # 2. Match by customer code and exact amount
        if not matched_order:
            for o in orders:
                if o.customer_code:
                    clean_cust = _clean_str(o.customer_code)
                    if len(clean_cust) >= 2 and clean_cust in clean_desc and abs(float(o.amount) - amount) < 1.0:
                        matched_order = o
                        confidence = 0.85
                        msg = f"Khớp mã khách hàng {o.customer_code} và số tiền {amount:,.0f}đ"
                        break

        # 3. Match by customer name and exact amount
        if not matched_order:
            for o in orders:
                if o.customer_name and len(o.customer_name) >= 3:
                    clean_name = _clean_str(o.customer_name)
                    if clean_name and clean_name in clean_desc and abs(float(o.amount) - amount) < 1.0:
                        matched_order = o
                        confidence = 0.75
                        msg = f"Khớp tên khách hàng '{o.customer_name}' và số tiền {amount:,.0f}đ"
                        break

        if matched_order:
            matched_count += 1
            already_paid = matched_order.payment_status in ("PAID", "PAID_BANK", "PAID_CASH")
            if auto_confirm and not already_paid and confidence >= 0.8:
                from app.crud import bank_receipt as bank_receipt_crud
                from app.schemas.bank_receipt import BankReceiptCreate, PaymentAllocationItem
                receipt = bank_receipt_crud.create_bank_receipt(
                    db,
                    BankReceiptCreate(
                        bank_name="AUTO_STATEMENT",
                        account_number="STATEMENT_MATCH",
                        ref_number=ref_no or f"STMT-{matched_order.id}-{uuid4().hex[:6].upper()}",
                        transaction_date=datetime.utcnow().date(),
                        amount=amount,
                        description=desc or f"Khớp tự động đơn {matched_order.order_number}",
                        store_id=matched_order.store_id,
                        customer_code=matched_order.customer_code,
                        customer_name=matched_order.customer_name,
                        allocations=[
                            PaymentAllocationItem(
                                order_id=matched_order.id,
                                amount=amount,
                                note=f"Khớp tự động từ sao kê: {desc}",
                            )
                        ],
                    ),
                    created_by=created_by,
                )
                if receipt:
                    auto_confirmed_count += 1
                    already_paid = True
                    msg += " (Đã tự động tạo phiếu thu CK & phân bổ)"

            results.append({
                "statement_ref": ref_no,
                "statement_amount": amount,
                "statement_description": desc,
                "order_id": matched_order.id,
                "order_number": matched_order.order_number,
                "customer_code": matched_order.customer_code,
                "customer_name": matched_order.customer_name,
                "employee_code": matched_order.employee_code,
                "order_amount": float(matched_order.amount),
                "matched": True,
                "confidence": confidence,
                "message": msg,
                "already_paid": already_paid,
            })
        else:
            results.append({
                "statement_ref": ref_no,
                "statement_amount": amount,
                "statement_description": desc,
                "order_id": None,
                "order_number": None,
                "customer_code": None,
                "customer_name": None,
                "employee_code": None,
                "order_amount": None,
                "matched": False,
                "confidence": 0.0,
                "message": "Không tìm thấy đơn hàng khớp với giao dịch",
                "already_paid": False,
            })

    return {
        "total_statements": len(statements),
        "matched_count": matched_count,
        "unmatched_count": len(statements) - matched_count,
        "auto_confirmed_count": auto_confirmed_count,
        "matches": results,
    }


def override_item_allocations(
    db: Session,
    request_id: int,
    item_id: int,
    planned_allocations: list[dict],
    reason: str | None = None,
    performed_by: str | None = None,
) -> DeliveryRequest:
    """Allow warehouse staff in RECEIVED status to swap FEFO lots/locations with row locks."""
    request = db.scalar(
        select(DeliveryRequest)
        .options(
            selectinload(DeliveryRequest.items).selectinload(DeliveryRequestItem.allocations),
            selectinload(DeliveryRequest.items).selectinload(DeliveryRequestItem.product),
        )
        .where(DeliveryRequest.id == request_id)
        .with_for_update()
    )
    if not request:
        raise ValueError("Không tìm thấy yêu cầu xuất kho.")
    if request.status not in ("SUBMITTED", "RECEIVED"):
        raise ValueError("Chỉ được điều chỉnh lô/vị trí khi phiếu đang ở trạng thái SUBMITTED hoặc RECEIVED.")
    target_item = next((it for it in request.items if it.id == item_id), None)
    if not target_item:
        raise ValueError("Không tìm thấy dòng sản phẩm trong phiếu xuất kho.")

    from app.core.timezone import vn_today
    from app.services.accounting_period_service import ensure_period_not_locked
    ensure_period_not_locked(
        db,
        vn_today(),
        distributor_id=request.distributor_id,
        action_label=f"điều chỉnh lô FEFO phiếu {request.code}",
    )

    target_item.planned_allocations = planned_allocations
    _allocate(db, request, target_item)
    if reason and reason.strip():
        note_entry = f"[Override FEFO {target_item.sku} by {performed_by or 'warehouse'}: {reason.strip()}]"
        request.note = f"{request.note} | {note_entry}" if request.note else note_entry
    db.commit()
    return get(db, request_id)


def close_trip_settlement(
    db: Session,
    request_id: int,
    note: str | None = None,
    performed_by: str | None = None,
    force_with_variance_reason: str | None = None,
) -> dict:
    """Verify 4-way balance and lock `DeliveryRequest.settled_at` so trip cannot be altered."""
    request = db.scalar(
        select(DeliveryRequest).where(DeliveryRequest.id == request_id).with_for_update()
    )
    if not request:
        raise ValueError("Không tìm thấy chuyến giao hàng / phiếu xuất.")
    if request.status != "COMPLETED":
        raise ValueError("Chỉ có thể chốt quyết toán cho chuyến đã hoàn tất xuất kho (COMPLETED).")
    if request.settled_at is not None:
        raise ValueError("Chuyến giao hàng này đã được chốt quyết toán trước đó.")

    now = datetime.utcnow()
    from app.services.accounting_period_service import ensure_period_not_locked
    ensure_period_not_locked(
        db,
        request.completed_at or now,
        distributor_id=request.distributor_id,
        action_label=f"chốt quyết toán chuyến {request.code}",
    )

    settlement = get_settlement(db, request_id)
    total_issued = float(settlement.get("total_amount", 0.0) or 0.0)
    paid_cash = float(settlement.get("total_paid_cash", 0.0) or 0.0)
    paid_bank = float(settlement.get("total_paid_bank", 0.0) or 0.0)
    transferred_debt = float(settlement.get("total_transferred_debt", 0.0) or 0.0)
    returned_amount = float(settlement.get("total_returned", 0.0) or 0.0)
    accounted_total = round(paid_cash + paid_bank + transferred_debt + returned_amount, 2)
    variance = round(total_issued - accounted_total, 2)

    if abs(variance) > 1.0 and not (force_with_variance_reason and force_with_variance_reason.strip()):
        raise ValueError(
            f"Chuyến {request.code} còn chênh lệch {variance:,.0f}đ chưa đối soát "
            f"(Tổng xuất: {total_issued:,.0f}đ, Đã hạch toán: {accounted_total:,.0f}đ). "
            "Vui lòng thu đủ/hoàn hàng hoặc nhập lý do xác nhận chênh lệch."
        )

    request.settled_at = now
    request.settled_by = performed_by or "system"
    final_note_parts = []
    if note and note.strip():
        final_note_parts.append(note.strip())
    if force_with_variance_reason and force_with_variance_reason.strip():
        final_note_parts.append(f"Chốt có chênh lệch ({variance:,.0f}đ): {force_with_variance_reason.strip()}")
    request.settlement_note = " | ".join(final_note_parts) or None
    db.commit()
    return {
        "request_id": request.id,
        "code": request.code,
        "settled_at": request.settled_at.isoformat(),
        "settled_by": request.settled_by,
        "settlement_note": request.settlement_note,
        "total_issued": total_issued,
        "accounted_total": accounted_total,
        "variance": variance,
    }


class DeliveryRequestCRUD:
    create = staticmethod(create)
    update = staticmethod(update)
    delete = staticmethod(delete)
    get = staticmethod(get)
    list_ = staticmethod(list_)
    plan = staticmethod(plan)
    transition = staticmethod(transition)
    available_for_product = staticmethod(available_for_product)
    get_settlement = staticmethod(get_settlement)
    list_daily_settlements = staticmethod(list_daily_settlements)
    settle_order_pay = staticmethod(settle_order_pay)
    match_statements = staticmethod(match_statements)
    import_orders_for_request = staticmethod(import_orders_for_request)
    override_item_allocations = staticmethod(override_item_allocations)
    close_trip_settlement = staticmethod(close_trip_settlement)


delivery_request = DeliveryRequestCRUD()

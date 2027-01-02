from sqlalchemy import select, func, literal as sa_literal
from sqlalchemy.orm import Session
from typing import List, Optional
from datetime import datetime
from uuid import uuid4

from app.models.inventory import (
    InventoryTransaction, Warehouse, InventoryLot, WarehouseLocation,
    DeliveryAllocation, DeliveryRequest, DeliveryRequestItem,
    InventoryTransfer, InventoryTransferItem,
)
from app.models.product import DistributorProduct, InvoiceProduct
from app.schemas.inventory import StockAdjust, StockLevel
from app.crud.finance import record_debt_on_sales_export
from app.crud.npp import NppDirectory, canonical_product_id


def _generate_code() -> str:
    ts = datetime.utcnow()
    return f"ITT-{ts:%y%m%d}-{ts:%H%M%S}-{uuid4().hex[:6].upper()}"


def list_transactions(
    db: Session,
    skip: int = 0,
    limit: int = 100,
    product_id: Optional[int] = None,
    txn_type: Optional[str] = None,
    distributor_id: Optional[int] = None,
) -> List[InventoryTransaction]:
    stmt = select(InventoryTransaction).order_by(InventoryTransaction.created_at.desc()).offset(skip).limit(limit)
    if distributor_id is not None:
        stmt = stmt.join(Warehouse, Warehouse.id == InventoryTransaction.warehouse_id).where(
            Warehouse.distributor_id == distributor_id
        )
    if product_id:
        stmt = stmt.where(InventoryTransaction.product_id == product_id)
    if txn_type:
        stmt = stmt.where(InventoryTransaction.type == txn_type)
    return list(db.execute(stmt).scalars().all())


def create_location_transfer(db: Session, payload, created_by: str = "system") -> InventoryTransfer:
    if not db.get(Warehouse, payload.warehouse_id):
        raise ValueError("Không tìm thấy kho.")
    if not payload.items:
        raise ValueError("Phiếu điều chuyển phải có ít nhất một dòng.")
    transfer = InventoryTransfer(
        code=f"LTR-{datetime.utcnow():%y%m%d%H%M%S}-{uuid4().hex[:6].upper()}",
        warehouse_id=payload.warehouse_id, note=payload.note, created_by=created_by,
    )
    for item in payload.items:
        source = db.get(WarehouseLocation, item.source_location_id)
        destination = db.get(WarehouseLocation, item.destination_location_id)
        if not source or source.warehouse_id != payload.warehouse_id or not source.is_active:
            raise ValueError("Vị trí nguồn không thuộc kho hoặc không hoạt động.")
        if not destination or destination.warehouse_id != payload.warehouse_id or not destination.is_active:
            raise ValueError("Vị trí đích không thuộc kho hoặc không hoạt động.")
        if item.source_location_id == item.destination_location_id:
            raise ValueError("Vị trí nguồn và đích phải khác nhau.")
        if item.lot_id:
            lots = [db.get(InventoryLot, item.lot_id)]
        else:
            lots = list(db.scalars(select(InventoryLot).where(
                InventoryLot.warehouse_id == payload.warehouse_id,
                InventoryLot.product_id == item.product_id,
                InventoryLot.location_id == item.source_location_id,
                InventoryLot.quantity_on_hand > 0,
            ).order_by(InventoryLot.expiry_date.asc().nulls_last(), InventoryLot.id)).all())
        lots = [lot for lot in lots if lot and lot.warehouse_id == payload.warehouse_id
                and lot.product_id == item.product_id and lot.location_id == item.source_location_id]
        remaining = item.quantity
        for lot in lots:
            if remaining <= 0:
                break
            allocated = min(remaining, lot.quantity_on_hand - lot.locked_quantity)
            transfer.items.append(InventoryTransferItem(
                product_id=item.product_id, lot_id=lot.id,
                source_location_id=item.source_location_id,
                destination_location_id=item.destination_location_id, quantity=allocated,
            ))
            remaining -= allocated
        if remaining:
            raise ValueError("Tồn theo mã hàng tại vị trí nguồn không đủ số lượng điều chuyển.")
    db.add(transfer)
    db.commit()
    db.refresh(transfer)
    return transfer


def _active_reserved_for_lot(db: Session, lot_id: int) -> int:
    from app.models.inventory import DeliveryAllocation, DeliveryRequest, DeliveryRequestItem

    return int(
        db.scalar(
            select(func.coalesce(func.sum(DeliveryAllocation.allocated_quantity), 0))
            .join(DeliveryRequestItem, DeliveryRequestItem.id == DeliveryAllocation.item_id)
            .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestItem.request_id)
            .where(
                DeliveryAllocation.lot_id == lot_id,
                DeliveryRequest.status.in_(("DRAFT", "SUBMITTED", "RECEIVED")),
            )
        )
        or 0
    )


def _active_reserved_for_product_warehouse(db: Session, warehouse_id: int, product_id: int) -> int:
    from app.models.inventory import DeliveryAllocation, DeliveryRequest, DeliveryRequestItem

    return int(
        db.scalar(
            select(func.coalesce(func.sum(DeliveryAllocation.allocated_quantity), 0))
            .join(DeliveryRequestItem, DeliveryRequestItem.id == DeliveryAllocation.item_id)
            .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestItem.request_id)
            .where(
                DeliveryRequest.warehouse_id == warehouse_id,
                DeliveryRequestItem.product_id == product_id,
                DeliveryRequest.status.in_(("DRAFT", "SUBMITTED", "RECEIVED")),
            )
        )
        or 0
    )


def confirm_location_transfer(db: Session, transfer_id: int) -> InventoryTransfer:
    from app.services.accounting_period_service import ensure_period_not_locked

    transfer = db.scalar(
        select(InventoryTransfer).where(InventoryTransfer.id == transfer_id).with_for_update()
    )
    if not transfer:
        raise ValueError("Không tìm thấy phiếu điều chuyển.")
    if transfer.status != "DRAFT":
        raise ValueError("Chỉ phiếu nháp mới được xác nhận.")
    from app.core.timezone import utc_now_naive, vn_today
    now = utc_now_naive()
    wh = db.get(Warehouse, transfer.warehouse_id)
    ensure_period_not_locked(
        db,
        vn_today(),
        distributor_id=wh.distributor_id if wh else None,
        action_label="xác nhận điều chuyển vị trí kho",
    )
    transfer_code = transfer.code
    for item in transfer.items:
        source_lot = db.scalar(select(InventoryLot).where(
            InventoryLot.id == item.lot_id,
            InventoryLot.location_id == item.source_location_id,
        ).with_for_update())
        reserved_qty = _active_reserved_for_lot(db, source_lot.id) if source_lot else 0
        if not source_lot or source_lot.quantity_on_hand - source_lot.locked_quantity - reserved_qty < item.quantity:
            raise ValueError("Tồn khả dụng (sau trừ hàng đã giữ chỗ cho phiếu xuất) tại vị trí nguồn không đủ để điều chuyển.")
        destination_lot = db.scalar(select(InventoryLot).where(
            InventoryLot.warehouse_id == transfer.warehouse_id,
            InventoryLot.product_id == item.product_id,
            InventoryLot.location_id == item.destination_location_id,
            InventoryLot.lot_number == source_lot.lot_number,
            InventoryLot.expiry_date == source_lot.expiry_date,
        ).with_for_update())
        if not destination_lot:
            destination_lot = InventoryLot(
                warehouse_id=transfer.warehouse_id, product_id=item.product_id,
                invoice_product_id=source_lot.invoice_product_id,
                location_id=item.destination_location_id, lot_number=source_lot.lot_number,
                expiry_date=source_lot.expiry_date, quantity_on_hand=0,
                unit_cost=source_lot.unit_cost,
            )
            db.add(destination_lot)
            db.flush()
        source_lot.quantity_on_hand -= item.quantity
        destination_lot.quantity_on_hand += item.quantity
        db.add_all([
            InventoryTransaction(
                code=f"{transfer_code}-OUT-{item.id}", type="LOCATION_TRANSFER_OUT",
                warehouse_id=transfer.warehouse_id, product_id=item.product_id,
                invoice_product_id=source_lot.invoice_product_id,
                quantity=-item.quantity, ref_type="LOCATION_TRANSFER", ref_code=transfer_code,
                note=transfer.note, created_by=transfer.created_by, created_at=now,
                lot_id=source_lot.id, location_id=item.source_location_id,
                expiry_date=source_lot.expiry_date,
            ),
            InventoryTransaction(
                code=f"{transfer_code}-IN-{item.id}", type="LOCATION_TRANSFER_IN",
                warehouse_id=transfer.warehouse_id, product_id=item.product_id,
                invoice_product_id=source_lot.invoice_product_id,
                quantity=item.quantity, ref_type="LOCATION_TRANSFER", ref_code=transfer_code,
                note=transfer.note, created_by=transfer.created_by, created_at=now,
                lot_id=destination_lot.id, location_id=item.destination_location_id,
                expiry_date=source_lot.expiry_date,
            ),
        ])
    transfer.status = "CONFIRMED"
    transfer.confirmed_at = now
    db.commit()
    db.refresh(transfer)
    return transfer


def adjust_stock(db: Session, obj_in: StockAdjust, created_by: str = "system") -> InventoryTransaction:
    from app.services.accounting_period_service import ensure_period_not_locked

    obj_in = obj_in.model_copy(update={"product_id": canonical_product_id(db, obj_in.product_id)})
    wh = db.get(Warehouse, obj_in.warehouse_id)
    if not wh:
        raise ValueError("Không tìm thấy kho.")
    from app.core.timezone import vn_today
    doc_dt = getattr(obj_in, "document_date", None) or vn_today()
    ensure_period_not_locked(
        db,
        doc_dt,
        distributor_id=wh.distributor_id,
        action_label="điều chỉnh/nhập xuất kho",
    )
    if obj_in.type == "ADJUST":
        if obj_in.quantity == 0:
            raise ValueError("Số lượng điều chỉnh phải khác 0.")
        qty = obj_in.quantity
    else:
        if obj_in.quantity < 1:
            raise ValueError("Số lượng phải lớn hơn 0.")
        qty = obj_in.quantity if obj_in.type in ("IN", "OPENING") else -obj_in.quantity
    prod_row = db.get(DistributorProduct, obj_in.product_id)
    resolved_inv_prod_id = prod_row.invoice_product_id if prod_row else None
    lot = None
    if obj_in.lot_number is not None or obj_in.location_id is not None or obj_in.expiry_date is not None:
        lot = db.scalar(select(InventoryLot).where(
            InventoryLot.warehouse_id == obj_in.warehouse_id,
            InventoryLot.product_id == obj_in.product_id,
            InventoryLot.lot_number == obj_in.lot_number if obj_in.lot_number else InventoryLot.lot_number.is_(None),
            InventoryLot.location_id == obj_in.location_id,
            InventoryLot.expiry_date == obj_in.expiry_date,
        ).with_for_update())
        if not lot:
            lot = InventoryLot(
                warehouse_id=obj_in.warehouse_id, product_id=obj_in.product_id,
                invoice_product_id=resolved_inv_prod_id,
                lot_number=obj_in.lot_number, location_id=obj_in.location_id,
                expiry_date=obj_in.expiry_date, quantity_on_hand=0,
                unit_cost=obj_in.unit_cost)
            db.add(lot)
            db.flush()
        elif lot.invoice_product_id is None and resolved_inv_prod_id is not None:
            lot.invoice_product_id = resolved_inv_prod_id
        if obj_in.expiry_date is not None:
            lot.expiry_date = obj_in.expiry_date
        if qty < 0:
            reserved_lot = _active_reserved_for_lot(db, lot.id)
            if lot.quantity_on_hand - lot.locked_quantity - reserved_lot < abs(qty):
                raise ValueError("Số lượng xuất vượt quá tồn khả dụng của lô (đã trừ hàng giữ chỗ).")
        lot.quantity_on_hand += qty
    if qty < 0:
        current_stock = db.scalar(
            select(func.coalesce(func.sum(InventoryTransaction.quantity), 0))
            .where(
                InventoryTransaction.product_id == obj_in.product_id,
                InventoryTransaction.warehouse_id == obj_in.warehouse_id,
            )
        )
        locked_stock = db.scalar(
            select(func.coalesce(func.sum(InventoryLot.locked_quantity), 0)).where(
                InventoryLot.product_id == obj_in.product_id,
                InventoryLot.warehouse_id == obj_in.warehouse_id,
            )
        )
        reserved_stock = _active_reserved_for_product_warehouse(db, obj_in.warehouse_id, obj_in.product_id)
        if abs(qty) > int(current_stock or 0) - int(locked_stock or 0) - reserved_stock:
            raise ValueError("Số lượng xuất vượt quá tồn kho khả dụng (đã trừ hàng giữ chỗ).")
    ref_type = obj_in.ref_type or ("SO" if obj_in.type == "OUT" else "ADJ")
    txn = InventoryTransaction(
        code=_generate_code(),
        type=obj_in.type,
        warehouse_id=obj_in.warehouse_id,
        product_id=obj_in.product_id,
        invoice_product_id=resolved_inv_prod_id,
        quantity=qty,
        ref_type=ref_type,
        ref_code=obj_in.ref_code,
        note=obj_in.note,
        created_by=created_by,
        lot_id=lot.id if lot else None, location_id=obj_in.location_id,
        expiry_date=obj_in.expiry_date,
    )
    db.add(txn)
    db.flush()
    # Công nợ khách hàng: ghi khi thủ kho xuất kho thành công gắn đơn bán.
    if obj_in.type == "OUT" and (ref_type or "").upper() == "SO":
        record_debt_on_sales_export(db, obj_in.ref_code)
    db.commit()
    db.refresh(txn)
    return txn


def resolve_invoice_products_map(db: Session, product_ids: set[int]) -> dict[int, InvoiceProduct]:
    """Ánh xạ mỗi distributor_product_id sang InvoiceProduct (Mã SP XHĐ) tương ứng."""
    if not product_ids:
        return {}
    prod_ip_ids: dict[int, int] = {}
    for pid, ip_id in db.execute(
        select(DistributorProduct.id, DistributorProduct.invoice_product_id).where(
            DistributorProduct.id.in_(product_ids),
            DistributorProduct.invoice_product_id.is_not(None),
        )
    ).all():
        if ip_id is not None:
            prod_ip_ids[pid] = int(ip_id)

    if not prod_ip_ids:
        return {}
    ip_objs = {
        ip.id: ip
        for ip in db.scalars(
            select(InvoiceProduct).where(InvoiceProduct.id.in_(set(prod_ip_ids.values())))
        ).all()
    }
    return {pid: ip_objs[ip_id] for pid, ip_id in prod_ip_ids.items() if ip_id in ip_objs}


def get_stock_levels(
    db: Session,
    warehouse_id: Optional[int] = None,
    category_id: Optional[int] = None,
    distributor_id: Optional[int] = None,
) -> List[StockLevel]:
    """Tính tồn kho từ inventory_lots và gom/hiển thị theo Mã sản phẩm XHĐ (InvoiceProduct)."""
    # Subquery: tổng tồn theo lô từ inventory_lots (chỉ tính các vị trí đang hoạt động)
    lot_subquery = (
        select(
            InventoryLot.product_id,
            func.coalesce(func.sum(InventoryLot.quantity_on_hand), 0).label("lot_qty"),
            func.coalesce(func.sum(InventoryLot.locked_quantity), 0).label("locked_qty"),
            func.count(InventoryLot.id).label("lot_count"),
            func.min(InventoryLot.expiry_date).label("earliest_expiry"),
        )
        .join(WarehouseLocation, WarehouseLocation.id == InventoryLot.location_id)
        .where(
            InventoryLot.quantity_on_hand > 0,
            WarehouseLocation.is_active.is_(True),
        )
        .group_by(InventoryLot.product_id)
    )
    if distributor_id is not None:
        lot_subquery = lot_subquery.join(Warehouse, Warehouse.id == InventoryLot.warehouse_id).where(
            Warehouse.distributor_id == distributor_id
        )
    if warehouse_id is not None:
        lot_subquery = lot_subquery.where(InventoryLot.warehouse_id == warehouse_id)
    lot_subquery = lot_subquery.subquery()

    # Subquery: danh sách vị trí duy nhất (chỉ tính các vị trí đang hoạt động)
    location_subquery = (
        select(
            InventoryLot.product_id,
            func.string_agg(
                func.distinct(WarehouseLocation.code), ", "
            ).label("locations"),
        )
        .join(WarehouseLocation, WarehouseLocation.id == InventoryLot.location_id)
        .where(
            InventoryLot.quantity_on_hand > 0,
            WarehouseLocation.is_active.is_(True),
        )
        .group_by(InventoryLot.product_id)
    )
    if distributor_id is not None:
        location_subquery = location_subquery.join(Warehouse, Warehouse.id == InventoryLot.warehouse_id).where(
            Warehouse.distributor_id == distributor_id
        )
    if warehouse_id is not None:
        location_subquery = location_subquery.where(InventoryLot.warehouse_id == warehouse_id)
    location_subquery = location_subquery.subquery()

    # Các yêu cầu xuất hàng đang hoạt động giữ chỗ hàng hóa (cùng trạng thái với delivery_request.py)
    active_statuses = ("DRAFT", "SUBMITTED", "RECEIVED")
    reserved_subquery = (
        select(
            DeliveryRequestItem.product_id,
            func.coalesce(func.sum(DeliveryAllocation.allocated_quantity), 0).label("reserved_qty"),
        )
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestItem.request_id)
        .join(DeliveryAllocation, DeliveryAllocation.item_id == DeliveryRequestItem.id)
        .where(DeliveryRequest.status.in_(active_statuses))
    )
    if distributor_id is not None:
        reserved_subquery = reserved_subquery.join(
            Warehouse, Warehouse.id == DeliveryRequest.warehouse_id
        ).where(Warehouse.distributor_id == distributor_id)
    if warehouse_id is not None:
        reserved_subquery = reserved_subquery.where(DeliveryRequest.warehouse_id == warehouse_id)
    reserved_subquery = reserved_subquery.group_by(DeliveryRequestItem.product_id).subquery()

    stmt = (
        select(
            DistributorProduct.id.label("product_id"),
            DistributorProduct.distributor_sku.label("product_code"),
            DistributorProduct.distributor_product_name.label("product_name"),
            sa_literal(None).label("category_id"),
            sa_literal(None).label("category_name"),
            func.coalesce(DistributorProduct.unit, "HOP").label("unit"),
            sa_literal(20).label("reorder_level"),
            func.coalesce(lot_subquery.c.lot_qty, 0).label("on_hand"),
            func.coalesce(lot_subquery.c.locked_qty, 0).label("locked_qty"),
            func.coalesce(reserved_subquery.c.reserved_qty, 0).label("reserved_qty"),
            func.coalesce(lot_subquery.c.lot_count, 0).label("lot_count"),
            lot_subquery.c.earliest_expiry,
            location_subquery.c.locations,
        )
        .outerjoin(lot_subquery, lot_subquery.c.product_id == DistributorProduct.id)
        .outerjoin(location_subquery, location_subquery.c.product_id == DistributorProduct.id)
        .outerjoin(reserved_subquery, reserved_subquery.c.product_id == DistributorProduct.id)
    )
    if distributor_id is not None:
        stmt = stmt.where(DistributorProduct.distributor_id == distributor_id)
    stmt = stmt.order_by(DistributorProduct.distributor_sku)
    rows = db.execute(stmt).all()

    directory = NppDirectory(db)
    visible_rows = [row for row in rows if not directory.is_secondary(row.product_id)]
    ip_by_product = resolve_invoice_products_map(db, {row.product_id for row in visible_rows})
    expiry_stmt = (
        select(
            InventoryLot.product_id,
            InventoryLot.expiry_date,
            func.sum(InventoryLot.quantity_on_hand).label("quantity"),
        )
        .join(WarehouseLocation, WarehouseLocation.id == InventoryLot.location_id)
        .where(
            InventoryLot.product_id.in_({row.product_id for row in visible_rows}),
            InventoryLot.quantity_on_hand > 0,
            WarehouseLocation.is_active.is_(True),
        )
        .group_by(InventoryLot.product_id, InventoryLot.expiry_date)
        .order_by(InventoryLot.expiry_date.asc().nulls_last())
    )
    if distributor_id is not None:
        expiry_stmt = expiry_stmt.join(Warehouse, Warehouse.id == InventoryLot.warehouse_id).where(
            Warehouse.distributor_id == distributor_id
        )
    if warehouse_id is not None:
        expiry_stmt = expiry_stmt.where(InventoryLot.warehouse_id == warehouse_id)
    expiry_by_product: dict[int, list[dict]] = {}
    for expiry_row in db.execute(expiry_stmt).all():
        expiry_by_product.setdefault(expiry_row.product_id, []).append({
            "expiry_date": expiry_row.expiry_date,
            "quantity": int(expiry_row.quantity or 0),
        })

    grouped_by_ip: dict[int, dict] = {}
    unmapped_levels: list[StockLevel] = []

    for row in visible_rows:
        on_hand = int(row.on_hand or 0)
        locked = int(row.locked_qty or 0)
        reserved = int(row.reserved_qty or 0)
        lot_count = int(row.lot_count or 0)
        loc_tokens = [tok.strip() for tok in (row.locations or "").split(",") if tok.strip()]

        ip = ip_by_product.get(row.product_id)
        if ip is not None:
            bucket = grouped_by_ip.get(ip.id)
            if bucket is None:
                grouped_by_ip[ip.id] = {
                    "product_id": row.product_id,
                    "invoice_product_id": ip.id,
                    "product_code": ip.code,
                    "product_name": ip.name,
                    "category_id": row.category_id,
                    "category_name": row.category_name,
                    "unit": ip.unit_name or row.unit,
                    "on_hand": on_hand,
                    "reserved": reserved,
                    "locked_quantity": locked,
                    "reorder_level": row.reorder_level or 20,
                    "lot_count": lot_count,
                    "earliest_expiry": row.earliest_expiry,
                    "expiry_breakdown": list(expiry_by_product.get(row.product_id, [])),
                    "locations": set(loc_tokens),
                }
            else:
                bucket["on_hand"] += on_hand
                bucket["reserved"] += reserved
                bucket["locked_quantity"] += locked
                bucket["lot_count"] += lot_count
                bucket["locations"].update(loc_tokens)
                for expiry_item in expiry_by_product.get(row.product_id, []):
                    existing_expiry = next(
                        (
                            item for item in bucket["expiry_breakdown"]
                            if item["expiry_date"] == expiry_item["expiry_date"]
                        ),
                        None,
                    )
                    if existing_expiry:
                        existing_expiry["quantity"] += expiry_item["quantity"]
                    else:
                        bucket["expiry_breakdown"].append(expiry_item.copy())
                if row.earliest_expiry is not None:
                    if bucket["earliest_expiry"] is None or row.earliest_expiry < bucket["earliest_expiry"]:
                        bucket["earliest_expiry"] = row.earliest_expiry
                if not bucket["category_name"] and row.category_name:
                    bucket["category_id"] = row.category_id
                    bucket["category_name"] = row.category_name
        else:
            npp_code, npp_name = directory.label(row.product_id, row.product_code, row.product_name)
            available = max(0, on_hand - locked - reserved)
            unmapped_levels.append(StockLevel(
                product_id=row.product_id,
                product_code=npp_code,
                product_name=npp_name,
                invoice_product_id=None,
                invoice_product_code=None,
                invoice_product_name=None,
                category_id=row.category_id,
                category_name=row.category_name,
                category=row.category_name,
                unit=row.unit,
                on_hand=on_hand,
                reserved=reserved,
                available=available,
                locked_quantity=locked,
                reorder_level=row.reorder_level or 20,
                lot_count=lot_count,
                earliest_expiry=row.earliest_expiry,
                expiry_breakdown=expiry_by_product.get(row.product_id, []),
                locations=row.locations,
            ))

    # Bổ sung các Mã SP XHĐ đang active chưa gắn Product nào (tồn = 0) khi không lọc category
    if category_id is None:
        ip_active_stmt = select(InvoiceProduct).where(InvoiceProduct.status == "active")
        if distributor_id is not None:
            ip_active_stmt = ip_active_stmt.where(InvoiceProduct.distributor_id == distributor_id)
        all_active_ips = db.scalars(ip_active_stmt.order_by(InvoiceProduct.code)).all()
        for ip in all_active_ips:
            if ip.id not in grouped_by_ip:
                grouped_by_ip[ip.id] = {
                    "product_id": -ip.id,
                    "invoice_product_id": ip.id,
                    "product_code": ip.code,
                    "product_name": ip.name,
                    "category_id": None,
                    "category_name": ip.supplier or "SP Xuất HĐ",
                    "unit": ip.unit_name or "Hộp",
                    "on_hand": 0,
                    "reserved": 0,
                    "locked_quantity": 0,
                    "reorder_level": 20,
                    "lot_count": 0,
                    "earliest_expiry": None,
                    "expiry_breakdown": [],
                    "locations": set(),
                }

    levels: list[StockLevel] = []
    for b in grouped_by_ip.values():
        available = max(0, b["on_hand"] - b["locked_quantity"] - b["reserved"])
        locs = ", ".join(sorted(b["locations"])) if b["locations"] else None
        b["expiry_breakdown"].sort(
            key=lambda item: (
                item["expiry_date"] is None,
                item["expiry_date"].isoformat() if item["expiry_date"] is not None else "",
            )
        )
        levels.append(StockLevel(
            product_id=b["product_id"],
            product_code=b["product_code"],
            product_name=b["product_name"],
            invoice_product_id=b["invoice_product_id"],
            invoice_product_code=b["product_code"],
            invoice_product_name=b["product_name"],
            category_id=b["category_id"],
            category_name=b["category_name"],
            category=b["category_name"],
            unit=b["unit"],
            on_hand=b["on_hand"],
            reserved=b["reserved"],
            available=available,
            locked_quantity=b["locked_quantity"],
            reorder_level=b["reorder_level"],
            lot_count=b["lot_count"],
            earliest_expiry=b["earliest_expiry"],
            expiry_breakdown=b["expiry_breakdown"],
            locations=locs,
        ))

    # Chỉ giữ các sản phẩm chưa gán SP XHĐ nếu thực sự có tồn kho hoặc chưa có SP XHĐ nào trong hệ thống
    if levels:
        levels.extend(lv for lv in unmapped_levels if lv.on_hand > 0 or lv.reserved > 0 or lv.locked_quantity > 0)
    else:
        levels.extend(unmapped_levels)

    levels.sort(key=lambda item: (item.product_code or "").upper())
    return levels


class InventoryCRUD:
    list_ = staticmethod(list_transactions)
    adjust = staticmethod(adjust_stock)
    stock_levels = staticmethod(get_stock_levels)


inventory_transaction = InventoryCRUD()
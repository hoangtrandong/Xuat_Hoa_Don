from datetime import datetime, date, time, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
import re
from fastapi import APIRouter, Depends, File, Header, HTTPException, Response, UploadFile, status
from app.core.idempotency import check_idempotency, store_idempotency
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from typing import Any, List
from zipfile import BadZipFile
from app.core.database import get_db
from app.core.auth import (
    ensure_entity_in_distributor_scope,
    get_current_user,
    is_super_admin_user,
    require_sod_permission,
    resolve_distributor_scope,
)
from app.services.accounting_period_service import ensure_period_not_locked
from app.models.user import User
from app.schemas.inventory import (
    InventoryImportConfirm, InventoryImportItem, InventoryTransaction, StockLevel,
    StockAdjust, BulkDeleteStockRequest, Warehouse, WarehouseLocation, InventoryLot, InventoryLotDetail,
    InventoryTransferCreate, InventoryTransferResponse,
    SupplierGoodsDiscrepancyResponse, SupplierGoodsDiscrepancyHistory,
    SupplierGoodsDiscrepancySuggestion, SupplierGoodsDiscrepancyOffsetConfirm,
    SupplierGoodsDiscrepancyOffsetResponse, WarehouseCreate, WarehouseLocationCreate,
    WarehouseLocationStatusUpdate, BulkDeleteLocationsRequest,
)
from app.models.inventory import (
    InventoryLot as LotModel, InventoryTransaction as TransactionModel,
    Warehouse as WarehouseModel, WarehouseLocation as LocationModel,
    InventoryTransfer as TransferModel, DeliveryAllocation, DeliveryRequest,
    DeliveryRequestItem,
)
from app.models.product import DistributorProduct, InvoiceProduct
from app.crud import inventory as crud
from app.crud.npp import NppDirectory, canonical_product_id
from app.crud import supplier_discrepancy as discrepancy_crud
from uuid import uuid4

router = APIRouter(prefix="/inventory", tags=["inventory"])


def _effective_dist_id(
    current_user: Any,
    requested_distributor_id: int | None = None,
    *,
    require_for_write: bool = False,
) -> int | None:
    if current_user is not None and hasattr(current_user, "distributor_id"):
        return resolve_distributor_scope(
            current_user,
            requested_distributor_id,
            require_for_write=require_for_write,
        )
    return requested_distributor_id


def _get_scoped_warehouse(
    db: Session,
    warehouse_id: int,
    current_user: Any,
    requested_distributor_id: int | None = None,
    *,
    not_found_status: int = 400,
) -> WarehouseModel:
    wh = db.get(WarehouseModel, warehouse_id)
    if wh is None:
        raise HTTPException(status_code=not_found_status, detail="Không tìm thấy kho.")
    if current_user is not None and hasattr(current_user, "distributor_id"):
        ensure_entity_in_distributor_scope(current_user, wh.distributor_id)
    if (
        requested_distributor_id is not None
        and wh.distributor_id is not None
        and wh.distributor_id != requested_distributor_id
    ):
        raise HTTPException(
            status_code=403,
            detail="Kho đã chọn không thuộc Nhà phân phối đang thao tác.",
        )
    return wh


def _scoped_warehouse_ids(db: Session, effective_dist_id: int | None) -> list[int] | None:
    if effective_dist_id is None:
        return None
    return list(
        db.scalars(
            select(WarehouseModel.id).where(WarehouseModel.distributor_id == effective_dist_id)
        ).all()
    )


def _header(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _parse_expiry(value: Any, lot_number: str) -> datetime:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError(f"Lot '{lot_number}' không có HSD.")
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    text = str(value).strip()
    for format_string in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d.%m.%Y", "%y%m%d"):
        try:
            return datetime.strptime(text, format_string)
        except ValueError:
            continue
    match = re.match(r"^(\d{6})(?:-|$)", lot_number.strip())
    if match:
        try:
            return datetime.strptime(match.group(1), "%y%m%d")
        except ValueError:
            pass
    raise ValueError(f"HSD '{text}' của lot '{lot_number}' không hợp lệ.")


def _parse_sku(item: Any) -> str:
    text = str(item or "").strip()
    if " - " in text:
        return text.split(" - ", 1)[0].strip().upper()
    if "-" in text:
        return text.split("-", 1)[0].strip().upper()
    return text.upper()


def _parse_import_datetime(value: Any) -> datetime | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time.min)
    if isinstance(value, (int, float)):
        # Excel stores dates as days from 1899-12-30.
        return datetime(1899, 12, 30) + timedelta(days=float(value))
    text = str(value).strip()
    for format_string in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M",
                          "%d/%m/%Y", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M",
                          "%d-%m-%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                          "%Y-%m-%d"):
        try:
            return datetime.strptime(text, format_string)
        except ValueError:
            continue
    raise ValueError(f"Ô H6 có thời gian không hợp lệ: '{text}'.")


def _parse_actual_quantity(value: Any, document_quantity: int, row_number: int) -> int:
    if value is None or (isinstance(value, str) and not value.strip()):
        return document_quantity
    if isinstance(value, bool):
        raise ValueError(f"Dòng {row_number}: S.Lượng thực nhận phải là số hộp.")
    try:
        decimal_quantity = Decimal(str(value))
        if not decimal_quantity.is_finite() or decimal_quantity != decimal_quantity.to_integral_value():
            raise ValueError
        quantity = int(decimal_quantity)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"Dòng {row_number}: S.Lượng thực nhận phải là số hộp.") from exc
    if quantity < 0:
        raise ValueError(f"Dòng {row_number}: S.Lượng thực nhận không được âm.")
    return quantity


@router.post("/import/upload", response_model=List[InventoryImportItem])
def upload_inventory_import(
    warehouse_id: int,
    distributor_id: int | None = None,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = _effective_dist_id(current_user, distributor_id)
    wh = _get_scoped_warehouse(db, warehouse_id, current_user, effective_dist_id)
    scope_dist_id = effective_dist_id or wh.distributor_id
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="Vui lòng tải lên file Excel .xlsx hoặc .xlsm.")
    try:
        workbook = load_workbook(BytesIO(file.file.read()), read_only=True, data_only=True)
        sheet = workbook.worksheets[0]
        rows = list(sheet.iter_rows(values_only=True))
        if len(rows) < 16:
            raise ValueError("File Excel không có dữ liệu từ dòng 16.")
        headers = [_header(value) for value in rows[14]]
        required = {"tên sản phẩm", "lot", "hạn sử dụng", "số lượng"}
        if not required.issubset(headers):
            raise ValueError("File phải có các cột Tên Sản Phẩm, Lot, Hạn sử dụng và Số Lượng ở dòng 15.")
        indexes = {name: headers.index(name) for name in required}
        actual_quantity_headers = (
            "actual_qty", "số lượng thực nhận", "sl thực nhận",
            "s.lượng thực nhận", "thực nhận", "số lượng thực tế",
        )
        actual_quantity_index = next(
            (headers.index(name) for name in actual_quantity_headers if name in headers),
            None,
        )
        unit_index = headers.index("đvt") if "đvt" in headers else None
        price_index = headers.index("đơn giá") if "đơn giá" in headers else None
        amount_index = headers.index("thành tiền") if "thành tiền" in headers else None
        note_index = headers.index("ghi chú") if "ghi chú" in headers else None
        invoice_number = str(rows[7][1] or "").strip() if len(rows) > 7 and len(rows[7]) > 1 else None
        invoice_number = invoice_number or None
        document_date = _parse_import_datetime(rows[7][7] if len(rows) > 7 and len(rows[7]) > 7 else None)
        dp_import_stmt = select(DistributorProduct).order_by(DistributorProduct.id.asc())
        if scope_dist_id is not None:
            dp_import_stmt = dp_import_stmt.where(DistributorProduct.distributor_id == scope_dist_id)
        all_dp_rows = db.scalars(dp_import_stmt).all()
        products: dict[str, DistributorProduct] = {}
        products_by_id: dict[int, DistributorProduct] = {}
        for product in all_dp_rows:
            products_by_id[product.id] = product
            if product.distributor_sku:
                products.setdefault(product.distributor_sku.strip().upper(), product)
        directory = NppDirectory(db)
        grouped: dict[tuple[int, str, datetime], dict[str, Any]] = {}
        for row_number, values in enumerate(rows[15:], 16):
            if not any(value is not None and str(value).strip() for value in values):
                continue
            sku = _parse_sku(values[indexes["tên sản phẩm"]] if indexes["tên sản phẩm"] < len(values) else None)
            lot_number = str(values[indexes["lot"]] if indexes["lot"] < len(values) else "").strip()
            if not sku or not lot_number:
                continue
            product = products.get(sku)
            if not product:
                raise ValueError(f"Dòng {row_number}: không tìm thấy mã sản phẩm {sku}.")
            canonical_id = directory.canonical(product.id)
            if canonical_id is None:
                raise ValueError(f"Dòng {row_number}: SKU {sku} chưa thuộc nhóm mã NPP. Hãy gán mã NPP trước.")
            npp_product = products_by_id[canonical_id]
            npp_code, npp_name = directory.label(canonical_id, npp_product.sku, npp_product.name)
            try:
                quantity = int(values[indexes["số lượng"]])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Dòng {row_number}: S.Lượng phải là số hộp.") from exc
            if quantity <= 0:
                raise ValueError(f"Dòng {row_number}: S.Lượng phải lớn hơn 0.")
            actual_quantity = _parse_actual_quantity(
                values[actual_quantity_index]
                if actual_quantity_index is not None and actual_quantity_index < len(values)
                else None,
                quantity,
                row_number,
            )
            expiry_date = _parse_expiry(values[indexes["hạn sử dụng"]], lot_number)
            key = (canonical_id, lot_number, expiry_date)
            item = grouped.setdefault(key, {
                "product_id": canonical_id, "sku": npp_code, "product_name": npp_name,
                "unit": values[unit_index] if unit_index is not None and unit_index < len(values) else None,
                "lot_number": lot_number, "expiry_date": expiry_date,
                "boxes_per_carton": max(1, int(product.boxes_per_carton or 1)),
                "cartons": 0, "loose_boxes": 0, "quantity": 0, "actual_qty": 0,
                "allocations": [],
                "delivery_references": None, "po_references": None,
                "document_date": document_date,
                "invoice_number": invoice_number,
                "unit_price": float(values[price_index] or 0) if price_index is not None and price_index < len(values) else None,
                "amount": float(values[amount_index] or 0) if amount_index is not None and amount_index < len(values) else None,
                "note": str(values[note_index]).strip() if note_index is not None and note_index < len(values) and values[note_index] is not None else None,
            })
            item["quantity"] += quantity
            item["actual_qty"] += actual_quantity
            item["cartons"], item["loose_boxes"] = divmod(
                item["quantity"], item["boxes_per_carton"],
            )
        return [InventoryImportItem(**item) for item in grouped.values()]
    except HTTPException:
        raise
    except (ValueError, TypeError, InvalidFileException, BadZipFile, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/import/confirm", response_model=List[InventoryTransaction], status_code=201)
def confirm_inventory_import(
    payload: InventoryImportConfirm,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    idem_key = idempotency_key if isinstance(idempotency_key, str) else None
    is_replay, cached_resp, idem_hash = check_idempotency(
        db,
        idem_key,
        "POST:/inventory/import/confirm",
        payload.model_dump(mode="json"),
        user_id=getattr(current_user, "id", None),
    )
    if is_replay and cached_resp is not None:
        return cached_resp
    actor = getattr(current_user, "username", None) or payload.created_by
    effective_dist_id = _effective_dist_id(current_user)
    wh = _get_scoped_warehouse(db, payload.warehouse_id, current_user, effective_dist_id)
    transaction_time = datetime.utcnow()
    ensure_period_not_locked(
        db,
        payload.document_date or transaction_time,
        distributor_id=wh.distributor_id or effective_dist_id,
        action_label="xác nhận nhập kho",
    )
    created: list[TransactionModel] = []
    try:
        for item in payload.items:
            item = item.model_copy(update={"product_id": canonical_product_id(db, item.product_id)})
            actual_quantity = item.actual_qty if item.actual_qty is not None else item.quantity
            total_allocated = sum(allocation.quantity for allocation in item.allocations)
            if total_allocated != actual_quantity:
                raise ValueError(
                    f"{item.sku} / {item.lot_number}: phân bổ {total_allocated}/{actual_quantity} hộp thực nhận."
                )
            allocated_lots = []
            for allocation in item.allocations:
                location = db.get(LocationModel, allocation.location_id)
                if not location or location.warehouse_id != payload.warehouse_id or not location.is_active:
                    raise ValueError(f"Vị trí {allocation.location_id} không thuộc kho hoặc không hoạt động.")
                lot = db.scalar(select(LotModel).where(
                    LotModel.warehouse_id == payload.warehouse_id,
                    LotModel.product_id == item.product_id,
                    LotModel.location_id == allocation.location_id,
                    LotModel.lot_number == item.lot_number,
                    LotModel.expiry_date == item.expiry_date,
                ).with_for_update())
                if not lot:
                    lot = LotModel(
                        warehouse_id=payload.warehouse_id, product_id=item.product_id,
                        location_id=allocation.location_id, lot_number=item.lot_number,
                        expiry_date=item.expiry_date, quantity_on_hand=0,
                    )
                    db.add(lot)
                    db.flush()
                lot.quantity_on_hand += allocation.quantity
                allocated_lots.append((lot, allocation.quantity))
                transaction = TransactionModel(
                    code=f"ITT-{transaction_time:%y%m%d%H%M%S}-{uuid4().hex[:6].upper()}",
                    type="IN", warehouse_id=payload.warehouse_id, product_id=item.product_id,
                    quantity=allocation.quantity, lot_id=lot.id, location_id=allocation.location_id,
                    expiry_date=item.expiry_date, unit_cost=item.unit_price,
                    ref_type="INVOICE", ref_code=payload.invoice_number or payload.ref_code,
                    note=payload.note or (
                        f"Hóa đơn {payload.invoice_number or payload.ref_code or '-'} - "
                        f"{item.sku} - {item.lot_number}" +
                        (f" - {item.note}" if item.note else "")
                    ),
                    created_by=actor,
                    created_at=transaction_time,
                    document_date=payload.document_date,
                )
                db.add(transaction)
                created.append(transaction)
            discrepancy_crud.create_import_discrepancy(
                db,
                warehouse_id=payload.warehouse_id,
                product_id=item.product_id,
                document_quantity=item.quantity,
                actual_quantity=actual_quantity,
                lot_number=item.lot_number,
                expiry_date=item.expiry_date,
                invoice_number=payload.invoice_number or item.invoice_number,
                ref_code=payload.ref_code,
                document_date=payload.document_date or item.document_date,
                note=item.note or payload.note,
                created_by=actor,
                allocated_lots=allocated_lots,
            )
        db.commit()
        for transaction in created:
            db.refresh(transaction)
        if idem_key:
            store_idempotency(
                db,
                idem_key,
                "POST:/inventory/import/confirm",
                idem_hash,
                [InventoryTransaction.model_validate(t).model_dump(mode="json") for t in created],
                status_code=201,
                user_id=getattr(current_user, "id", None),
            )
        return created
    except (ValueError, TypeError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get(
    "/supplier-discrepancies/",
    response_model=List[SupplierGoodsDiscrepancyResponse],
)
def list_supplier_discrepancies(
    warehouse_id: int | None = None,
    product_id: int | None = None,
    discrepancy_type: str | None = None,
    status: str | None = None,
    db: Session = Depends(get_db),
):
    if discrepancy_type and discrepancy_type.upper() not in {"SHORTAGE", "EXCESS"}:
        raise HTTPException(status_code=400, detail="Loại chênh lệch phải là SHORTAGE hoặc EXCESS.")
    if status and status.upper() not in {"OPEN", "PARTIAL", "RESOLVED"}:
        raise HTTPException(status_code=400, detail="Trạng thái phải là OPEN, PARTIAL hoặc RESOLVED.")
    return discrepancy_crud.list_discrepancies(
        db, warehouse_id, product_id, discrepancy_type, status
    )


@router.get(
    "/supplier-discrepancies/{discrepancy_id}/history",
    response_model=SupplierGoodsDiscrepancyHistory,
)
def supplier_discrepancy_history(discrepancy_id: int, db: Session = Depends(get_db)):
    history = discrepancy_crud.discrepancy_history(db, discrepancy_id)
    if history is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy chênh lệch hàng nhà cung cấp.")
    return history


@router.get(
    "/supplier-discrepancies/{discrepancy_id}/offset-suggestions",
    response_model=List[SupplierGoodsDiscrepancySuggestion],
)
def supplier_discrepancy_offset_suggestions(
    discrepancy_id: int, db: Session = Depends(get_db)
):
    try:
        return discrepancy_crud.suggest_offsets(db, discrepancy_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/supplier-discrepancies/offsets/confirm",
    response_model=SupplierGoodsDiscrepancyOffsetResponse,
    status_code=201,
)
def confirm_supplier_discrepancy_offset(
    payload: SupplierGoodsDiscrepancyOffsetConfirm,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        actor = getattr(current_user, "username", None) or payload.created_by
        return discrepancy_crud.confirm_offset(
            db, payload.model_copy(update={"created_by": actor})
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/opening-stock/template")
def download_opening_stock_template():
    """Tải mẫu upload tồn đầu; SKU cần có Product active được liên kết trong danh mục trước."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Ton_Dau_Ky"

    headers = [
        "STT",
        "Mã SP XHĐ",
        "Tên sản phẩm",
        "Vị trí kho",
        "Số lô",
        "Hạn sử dụng",
        "Số lượng tồn đầu",
        "Ghi chú",
    ]
    ws.append(headers)
    ws.append([1, "01TD03", "Sữa tươi tiệt trùng có đường 180ml", "A1-01", "LOT-202611", "31/12/2026", 480, "Tồn đầu kỳ"])
    ws.append([2, "07KD12", "Sữa chua ăn 100g", "A1-02", "LOT-202611B", "15/01/2027", 240, "Tồn đầu kỳ"])

    widths = {"A": 8, "B": 18, "C": 38, "D": 16, "E": 18, "F": 16, "G": 18, "H": 24}
    for col, width in widths.items():
        ws.column_dimensions[col].width = width

    out = BytesIO()
    wb.save(out)
    return Response(
        content=out.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="mau-ton-kho-dau-ky.xlsx"'},
    )


def _ensure_canonical_product_for_invoice_product(
    db: Session,
    ip: InvoiceProduct,
) -> DistributorProduct:
    """Tìm sản phẩm DMS đang hoạt động được liên kết rõ với mã sản phẩm hóa đơn."""
    linked_product_ids = list(db.scalars(
        select(DistributorProduct.id)
        .where(DistributorProduct.invoice_product_id == ip.id)
        .order_by(DistributorProduct.id.asc())
        .distinct()
    ).all())
    if not linked_product_ids:
        raise ValueError(
            f"Mã SP XHĐ '{ip.code}' chưa được liên kết với sản phẩm trong danh mục DMS."
        )
    prod = db.get(DistributorProduct, linked_product_ids[0])
    if prod is None:
        raise ValueError(
            f"Sản phẩm liên kết với mã SP XHĐ '{ip.code}' không còn tồn tại."
        )
    if prod.status != "active":
        raise ValueError(
            f"Sản phẩm liên kết với mã SP XHĐ '{ip.code}' đã ngừng hoạt động."
        )
    return prod


@router.post("/opening-stock/upload")
def upload_opening_stock(
    warehouse_id: int,
    mode: str = "ADD",
    distributor_id: int | None = None,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Upload tồn đầu cho InvoiceProduct đã liên kết với Product active; không tự tạo Product master."""
    effective_dist_id = _effective_dist_id(current_user, distributor_id, require_for_write=False)
    wh = _get_scoped_warehouse(db, warehouse_id, current_user, effective_dist_id)
    if effective_dist_id is None and wh.distributor_id is not None:
        effective_dist_id = wh.distributor_id
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm", ".xls")):
        raise HTTPException(status_code=400, detail="Vui lòng tải lên file Excel định dạng .xlsx hoặc .xls.")
    ensure_period_not_locked(
        db,
        datetime.utcnow(),
        distributor_id=effective_dist_id,
        action_label="khởi tạo tồn đầu kỳ",
    )

    actor = getattr(current_user, "username", None) or "system"
    clean_mode = (mode or "ADD").strip().upper()
    if clean_mode not in ("ADD", "REPLACE"):
        raise HTTPException(status_code=400, detail="Chế độ nhập phải là ADD hoặc REPLACE.")

    try:
        wb = load_workbook(BytesIO(file.file.read()), read_only=True, data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        if not rows or len(rows) < 2:
            raise HTTPException(status_code=400, detail="File Excel không có dữ liệu.")

        raw_headers = [_header(c) for c in rows[0]]
        code_idx = -1
        loc_idx = -1
        lot_idx = -1
        expiry_idx = -1
        qty_idx = -1
        note_idx = -1

        for idx, h in enumerate(raw_headers):
            if any(k in h for k in ["mã sp xhđ", "mã sp xuất", "mã xuất hóa đơn", "mã sp", "mã hàng", "sku", "invoice_product_code", "code"]):
                if code_idx == -1:
                    code_idx = idx
            elif any(k in h for k in ["vị trí", "location", "kệ", "bin"]):
                loc_idx = idx
            elif any(k in h for k in ["số lô", "lô", "lot"]):
                lot_idx = idx
            elif any(k in h for k in ["hạn sử dụng", "hsd", "expiry", "exp"]):
                expiry_idx = idx
            elif any(k in h for k in ["số lượng", "tồn đầu", "sl", "quantity", "qty"]):
                qty_idx = idx
            elif any(k in h for k in ["ghi chú", "note"]):
                note_idx = idx

        if code_idx == -1:
            raise HTTPException(status_code=400, detail="File Excel thiếu cột mã sản phẩm.")
        if qty_idx == -1:
            raise HTTPException(status_code=400, detail="File Excel thiếu cột 'Số lượng tồn đầu' (hoặc 'Số lượng').")

        ip_stmt = select(InvoiceProduct)
        if effective_dist_id is not None:
            ip_stmt = ip_stmt.where(InvoiceProduct.distributor_id == effective_dist_id)

        all_ips: dict[str, InvoiceProduct] = {}
        active_ips: dict[str, InvoiceProduct] = {}
        ambiguous_invoice_codes: set[str] = set()
        for invoice_product in db.scalars(ip_stmt).all():
            invoice_code = (invoice_product.code or "").strip().upper()
            if not invoice_code:
                continue
            if invoice_product.status == "active":
                if invoice_code in active_ips:
                    ambiguous_invoice_codes.add(invoice_code)
                else:
                    active_ips[invoice_code] = invoice_product
                all_ips[invoice_code] = invoice_product
            elif invoice_code not in all_ips:
                all_ips[invoice_code] = invoice_product

        dp_stmt = select(DistributorProduct).where(DistributorProduct.status == "active")
        if effective_dist_id is not None:
            dp_stmt = dp_stmt.where(DistributorProduct.distributor_id == effective_dist_id)
        all_products = db.scalars(dp_stmt.order_by(DistributorProduct.id.asc())).all()
        products_by_sku: dict[str, DistributorProduct] = {}
        products_by_inv_code: dict[str, DistributorProduct] = {}
        for p in all_products:
            if p.distributor_sku:
                products_by_sku.setdefault(p.distributor_sku.strip().upper(), p)
            if p.invoice_product_code:
                products_by_inv_code.setdefault(p.invoice_product_code.strip().upper(), p)

        existing_locations = {
            loc.code.strip().upper(): loc
            for loc in db.scalars(
                select(LocationModel).where(LocationModel.warehouse_id == warehouse_id)
            ).all()
            if loc.code
        }
        default_location = next((loc for loc in existing_locations.values() if loc.is_active), None)
        created_locations: list[str] = []

        def get_or_create_location(loc_code_raw: str) -> LocationModel:
            nonlocal default_location
            clean_loc = loc_code_raw.strip().upper()
            if clean_loc:
                loc = existing_locations.get(clean_loc)
                if loc is None:
                    loc = LocationModel(
                        warehouse_id=warehouse_id,
                        code=clean_loc,
                        name=f"Vị trí {clean_loc}",
                        is_active=True,
                    )
                    db.add(loc)
                    db.flush()
                    existing_locations[clean_loc] = loc
                    created_locations.append(clean_loc)
                elif not loc.is_active:
                    loc.is_active = True
                return loc
            if default_location is None:
                default_location = LocationModel(
                    warehouse_id=warehouse_id,
                    code="KHO-CHINH",
                    name="Vị trí mặc định",
                    is_active=True,
                )
                db.add(default_location)
                db.flush()
                existing_locations["KHO-CHINH"] = default_location
                created_locations.append("KHO-CHINH")
            return default_location

        now = datetime.utcnow()
        batch_ref = f"OPEN-{now:%y%m%d%H%M%S}"
        imported_rows = 0
        total_quantity = 0
        errors: list[str] = []
        cleared_products: set[int] = set()

        for row_num, row in enumerate(rows[1:], start=2):
            if not row or all(v is None or str(v).strip() == "" for v in row):
                continue
            code_val = str(row[code_idx] or "").strip().upper() if code_idx < len(row) and row[code_idx] is not None else ""
            if not code_val or "MÃ SP" in code_val:
                continue

            raw_qty = row[qty_idx] if qty_idx < len(row) else None
            try:
                qty_decimal = Decimal(str(raw_qty).replace(",", "").strip()) if raw_qty not in (None, "") else Decimal("0")
                if not qty_decimal.is_finite() or qty_decimal != qty_decimal.to_integral_value():
                    raise ValueError
                qty = int(qty_decimal)
            except (InvalidOperation, TypeError, ValueError):
                errors.append(f"Dòng {row_num} ({code_val}): Số lượng không hợp lệ ({raw_qty}).")
                continue
            if qty < 0:
                errors.append(f"Dòng {row_num} ({code_val}): Số lượng không được âm.")
                continue
            if qty == 0:
                continue

            if code_val in ambiguous_invoice_codes:
                errors.append(
                    f"Dòng {row_num}: Mã SP XHĐ '{code_val}' bị trùng giữa nhiều nhà phân phối. "
                    "Vui lòng chọn phạm vi Nhà phân phối cụ thể trước khi upload."
                )
                continue
            ip_obj = all_ips.get(code_val)
            prod: DistributorProduct | None = None
            if ip_obj is not None:
                if ip_obj.status != "active":
                    errors.append(f"Dòng {row_num}: Mã SP XHĐ '{code_val}' đã ngừng hoạt động.")
                    continue
                try:
                    prod = _ensure_canonical_product_for_invoice_product(db, ip_obj)
                except ValueError as exc:
                    errors.append(f"Dòng {row_num}: {exc}")
                    continue
            else:
                prod = products_by_sku.get(code_val) or products_by_inv_code.get(code_val)

            if prod is None:
                errors.append(f"Dòng {row_num}: Không tìm thấy Mã SP XHĐ '{code_val}' trong danh mục.")
                continue

            target_pid = canonical_product_id(db, prod.id)

            loc_raw = str(row[loc_idx] or "").strip() if loc_idx != -1 and loc_idx < len(row) and row[loc_idx] is not None else ""
            location = get_or_create_location(loc_raw)

            lot_number = (
                str(row[lot_idx] or "").strip()
                if lot_idx != -1 and lot_idx < len(row) and row[lot_idx] is not None
                else ""
            ) or "OPENING"

            expiry_dt: datetime | None = None
            if expiry_idx != -1 and expiry_idx < len(row) and row[expiry_idx] not in (None, ""):
                try:
                    expiry_dt = _parse_expiry(row[expiry_idx], lot_number)
                except ValueError as exc:
                    errors.append(f"Dòng {row_num} ({code_val}): {exc}")
                    continue

            note_val = (
                str(row[note_idx] or "").strip()
                if note_idx != -1 and note_idx < len(row) and row[note_idx] is not None
                else ""
            ) or "Khởi tạo tồn kho đầu kỳ từ Excel"

            if clean_mode == "REPLACE" and target_pid not in cleared_products:
                old_lots = db.scalars(
                    select(LotModel).where(
                        LotModel.warehouse_id == warehouse_id,
                        LotModel.product_id == target_pid,
                        LotModel.quantity_on_hand > 0,
                    )
                ).all()
                for old_lot in old_lots:
                    if old_lot.quantity_on_hand > 0:
                        db.add(TransactionModel(
                            code=f"RST-{now:%y%m%d%H%M%S}-{uuid4().hex[:6].upper()}",
                            type="ADJUST",
                            warehouse_id=warehouse_id,
                            product_id=target_pid,
                            quantity=-old_lot.quantity_on_hand,
                            ref_type="OPENING_REPLACE",
                            ref_code=batch_ref,
                            note="Xóa tồn cũ để nạp lại tồn đầu kỳ",
                            created_by=actor,
                            created_at=now,
                            lot_id=old_lot.id,
                            location_id=old_lot.location_id,
                            expiry_date=old_lot.expiry_date,
                        ))
                        old_lot.quantity_on_hand = 0
                        old_lot.locked_quantity = 0
                cleared_products.add(target_pid)

            lot = db.scalar(
                select(LotModel).where(
                    LotModel.warehouse_id == warehouse_id,
                    LotModel.product_id == target_pid,
                    LotModel.location_id == location.id,
                    LotModel.lot_number == lot_number,
                    LotModel.expiry_date == expiry_dt if expiry_dt is not None else LotModel.expiry_date.is_(None),
                )
            )
            if lot is None:
                lot = LotModel(
                    warehouse_id=warehouse_id,
                    product_id=target_pid,
                    location_id=location.id,
                    lot_number=lot_number,
                    expiry_date=expiry_dt,
                    quantity_on_hand=0,
                )
                db.add(lot)
                db.flush()

            lot.quantity_on_hand += qty
            db.add(TransactionModel(
                code=f"OPN-{now:%y%m%d%H%M%S}-{uuid4().hex[:6].upper()}",
                type="OPENING",
                warehouse_id=warehouse_id,
                product_id=target_pid,
                quantity=qty,
                ref_type="OPENING",
                ref_code=batch_ref,
                note=note_val,
                created_by=actor,
                created_at=now,
                lot_id=lot.id,
                location_id=location.id,
                expiry_date=expiry_dt,
            ))
            imported_rows += 1
            total_quantity += qty

        if errors:
            db.rollback()
            raise HTTPException(status_code=400, detail="; ".join(errors[:5]))

        db.commit()
        return {
            "success": True,
            "batch_code": batch_ref,
            "imported_rows": imported_rows,
            "total_quantity": total_quantity,
            "created_locations": created_locations,
            "errors": errors[:20],
            "message": f"Đã khởi tạo tồn đầu kỳ thành công: {imported_rows} dòng (tổng {total_quantity:,} đvt).",
        }
    except HTTPException:
        db.rollback()
        raise
    except (ValueError, TypeError, InvalidFileException, BadZipFile, OSError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Không thể đọc file Excel: {exc}") from exc


@router.post("/stock/bulk-delete")
def bulk_delete_stock(
    payload: BulkDeleteStockRequest,
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Xóa tồn kho hàng loạt cho các sản phẩm (hoặc Mã SP XHĐ) được chọn."""
    require_sod_permission(
        current_user,
        "inventory:bulk_delete",
        fallback_resource_write="inventory:write",
        action_label="xóa tồn kho hàng loạt",
    )
    effective_dist_id = _effective_dist_id(current_user, distributor_id)
    if payload.warehouse_id is not None:
        wh = _get_scoped_warehouse(db, payload.warehouse_id, current_user, effective_dist_id)
        if effective_dist_id is None and wh.distributor_id is not None:
            effective_dist_id = wh.distributor_id

    ensure_period_not_locked(
        db,
        datetime.utcnow(),
        distributor_id=effective_dist_id,
        action_label="xóa tồn kho hàng loạt",
    )

    target_product_ids: set[int] = {pid for pid in payload.product_ids if pid and pid > 0}

    if payload.invoice_product_ids:
        ip_ids = [ip_id for ip_id in payload.invoice_product_ids if ip_id and ip_id > 0]
        if ip_ids:
            dp_del_stmt = select(DistributorProduct.id).where(DistributorProduct.invoice_product_id.in_(ip_ids))
            if effective_dist_id is not None:
                dp_del_stmt = dp_del_stmt.where(DistributorProduct.distributor_id == effective_dist_id)
            for pid in db.scalars(dp_del_stmt).all():
                target_product_ids.add(pid)

    if not target_product_ids:
        return {
            "success": True,
            "cleared_products": 0,
            "cleared_lots": 0,
            "cleared_quantity": 0,
            "skipped": [],
            "message": "Không có tồn kho nào cần xóa cho các sản phẩm đã chọn.",
        }

    lot_stmt = select(LotModel).where(
        LotModel.product_id.in_(target_product_ids),
        LotModel.quantity_on_hand > 0,
    )
    if payload.warehouse_id is not None:
        lot_stmt = lot_stmt.where(LotModel.warehouse_id == payload.warehouse_id)
    else:
        allowed_wh_ids = _scoped_warehouse_ids(db, effective_dist_id)
        if allowed_wh_ids is not None:
            if not allowed_wh_ids:
                return {
                    "success": True,
                    "cleared_products": 0,
                    "cleared_lots": 0,
                    "cleared_quantity": 0,
                    "skipped": [],
                    "message": "Không có kho thuộc phạm vi Nhà phân phối hiện tại.",
                }
            lot_stmt = lot_stmt.where(LotModel.warehouse_id.in_(allowed_wh_ids))
    lots = db.scalars(lot_stmt).all()

    if not lots:
        return {
            "success": True,
            "cleared_products": 0,
            "cleared_lots": 0,
            "cleared_quantity": 0,
            "skipped": [],
            "message": "Các sản phẩm đã chọn hiện có tồn kho bằng 0.",
        }

    lot_ids = [lot.id for lot in lots]
    reserved_lot_ids = set(
        db.scalars(
            select(DeliveryAllocation.lot_id)
            .join(DeliveryRequestItem, DeliveryRequestItem.id == DeliveryAllocation.item_id)
            .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestItem.request_id)
            .where(
                DeliveryAllocation.lot_id.in_(lot_ids),
                DeliveryRequest.status.in_(("DRAFT", "SUBMITTED", "RECEIVED")),
            )
        ).all()
    )

    actor = getattr(current_user, "username", None) or "system"
    now = datetime.utcnow()
    ref_code = f"DEL-{now:%y%m%d%H%M%S}"
    note_text = (payload.note or "").strip() or "Xóa tồn kho hàng loạt"

    cleared_products: set[int] = set()
    cleared_lots = 0
    cleared_quantity = 0
    skipped: list[str] = []

    for lot in lots:
        if lot.id in reserved_lot_ids:
            skipped.append(f"Lô #{lot.id} ({lot.lot_number or 'N/A'}) đang được giữ chỗ bởi phiếu xuất chưa hoàn tất.")
            continue
        qty = int(lot.quantity_on_hand or 0)
        if qty <= 0:
            continue
        db.add(TransactionModel(
            code=f"CLR-{now:%y%m%d%H%M%S}-{uuid4().hex[:6].upper()}",
            type="ADJUST",
            warehouse_id=lot.warehouse_id,
            product_id=lot.product_id,
            quantity=-qty,
            ref_type="BULK_DELETE",
            ref_code=ref_code,
            note=note_text,
            created_by=actor,
            created_at=now,
            lot_id=lot.id,
            location_id=lot.location_id,
            expiry_date=lot.expiry_date,
        ))
        lot.quantity_on_hand = 0
        lot.locked_quantity = 0
        cleared_products.add(lot.product_id)
        cleared_lots += 1
        cleared_quantity += qty

    db.commit()
    return {
        "success": True,
        "cleared_products": len(cleared_products),
        "cleared_lots": cleared_lots,
        "cleared_quantity": cleared_quantity,
        "skipped": skipped,
        "message": f"Đã xóa tồn kho của {len(cleared_products)} sản phẩm ({cleared_lots} lô, tổng {cleared_quantity:,} đvt)."
        + (f" Bỏ qua {len(skipped)} lô đang giữ chỗ." if skipped else ""),
    }


@router.get("/warehouses", response_model=List[Warehouse], include_in_schema=False)
@router.get("/warehouses/", response_model=List[Warehouse])
def list_warehouses(
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = _effective_dist_id(current_user, distributor_id)
    query = db.query(WarehouseModel)
    if effective_dist_id is not None:
        query = query.filter(WarehouseModel.distributor_id == effective_dist_id)
    return query.order_by(WarehouseModel.id).all()


def _require_warehouse_admin(user: User) -> None:
    if not is_super_admin_user(user):
        raise HTTPException(status_code=403, detail="Chỉ Quản trị hệ thống mới được quản lý kho.")


@router.post("/warehouses/", response_model=Warehouse, status_code=status.HTTP_201_CREATED)
def create_warehouse(
    payload: WarehouseCreate,
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_warehouse_admin(current_user)
    effective_dist_id = _effective_dist_id(
        current_user,
        payload.distributor_id if payload.distributor_id is not None else distributor_id,
        require_for_write=False,
    )
    code = payload.code.strip().upper()
    name = payload.name.strip()
    if not code or not name:
        raise HTTPException(status_code=422, detail="Mã kho và tên kho không được để trống.")
    dup_stmt = select(WarehouseModel.id).where(func.lower(WarehouseModel.code) == code.lower())
    if effective_dist_id is not None:
        dup_stmt = dup_stmt.where(WarehouseModel.distributor_id == effective_dist_id)
    else:
        dup_stmt = dup_stmt.where(WarehouseModel.distributor_id.is_(None))
    if db.scalar(dup_stmt):
        raise HTTPException(status_code=409, detail="Mã kho đã tồn tại.")

    warehouse = WarehouseModel(
        distributor_id=effective_dist_id,
        code=code,
        name=name,
        location=(payload.location or "").strip(),
        manager=(payload.manager or "").strip() or None,
    )
    db.add(warehouse)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Mã kho đã tồn tại.")
    db.refresh(warehouse)
    return warehouse


@router.get("/transactions/", response_model=List[InventoryTransaction])
def list_transactions(
    skip: int = 0,
    limit: int = 100,
    product_id: int | None = None,
    txn_type: str | None = None,
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = _effective_dist_id(current_user, distributor_id)
    return crud.list_transactions(
        db,
        skip=skip,
        limit=limit,
        product_id=product_id,
        txn_type=txn_type,
        distributor_id=effective_dist_id,
    )


@router.get("/locations/", response_model=List[WarehouseLocation])
def list_locations(
    warehouse_id: int | None = None,
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = _effective_dist_id(current_user, distributor_id)
    query = db.query(LocationModel).order_by(LocationModel.code)
    if warehouse_id is not None:
        _get_scoped_warehouse(db, warehouse_id, current_user, effective_dist_id, not_found_status=404)
        query = query.filter(LocationModel.warehouse_id == warehouse_id)
    else:
        allowed_wh_ids = _scoped_warehouse_ids(db, effective_dist_id)
        if allowed_wh_ids is not None:
            if not allowed_wh_ids:
                return []
            query = query.filter(LocationModel.warehouse_id.in_(allowed_wh_ids))
    return query.all()


@router.post("/locations/", response_model=WarehouseLocation, status_code=status.HTTP_201_CREATED)
def create_warehouse_location(
    payload: WarehouseLocationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_warehouse_admin(current_user)
    warehouse = db.get(WarehouseModel, payload.warehouse_id)
    if warehouse is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy kho.")
    code = payload.code.strip().upper()
    if not code:
        raise HTTPException(status_code=422, detail="Mã vị trí không được để trống.")
    existing = db.scalar(
        select(LocationModel.id).where(
            LocationModel.warehouse_id == payload.warehouse_id,
            func.lower(LocationModel.code) == code.lower(),
        )
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="Mã vị trí đã tồn tại trong kho này.")

    location = LocationModel(
        warehouse_id=payload.warehouse_id,
        code=code,
        name=(payload.name or "").strip() or None,
        is_active=True,
    )
    db.add(location)
    db.commit()
    db.refresh(location)
    return location


LOCATION_HEADER_ALIASES = {
    "mã vị trí": "code",
    "ma vi tri": "code",
    "mã": "code",
    "code": "code",
    "location_code": "code",
    "vị trí": "code",
    "tên / mô tả": "name",
    "tên / mo ta": "name",
    "tên vị trí": "name",
    "ten vi tri": "name",
    "mô tả": "name",
    "mo ta": "name",
    "name": "name",
    "trạng thái": "status",
    "trang thai": "status",
    "status": "status",
    "is_active": "status",
}


@router.get("/locations/template")
def download_warehouse_locations_template():
    from app.core.excel_templates import create_smart_template

    output = create_smart_template(
        sheet_title="Vị trí kho",
        headers=["Mã vị trí", "Tên / Mô tả", "Trạng thái"],
        sub_guides=[
            "Bắt buộc. VD: A-01-01 (Không trùng trong cùng 1 kho)",
            "Tùy chọn. VD: Khu A - Kệ 01 - Tầng 01",
            "Tùy chọn. Chọn: active / inactive (mặc định active)",
        ],
        sample_rows=[
            ["A-01-01", "Khu A · Kệ 01 · Tầng 01", "active"],
            ["A-01-02", "Khu A · Kệ 01 · Tầng 02", "active"],
            ["B-01-01", "Khu B · Kệ 01 · Tầng 01", "active"],
        ],
        col_widths=[22, 38, 18],
        guide_title="HƯỚNG DẪN UPLOAD DANH SÁCH VỊ TRÍ KHO",
        guide_sections=[
            ("1. Quy tắc nhập liệu:", [
                "• Dòng 1: Tiêu đề cột. Dòng 2: Hướng dẫn mờ. Dữ liệu bắt đầu từ dòng 3.",
                "• Nếu Mã vị trí đã tồn tại trong kho đang chọn, hệ thống sẽ tự động cập nhật Tên / Mô tả và Trạng thái.",
                "• Nếu Mã vị trí chưa có, hệ thống sẽ tạo mới vị trí kho.",
            ]),
        ],
        validations=[("C3:C500", '"active,inactive"', "Chọn trạng thái", "Chỉ chọn active hoặc inactive")],
    )
    return Response(
        content=output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="mau-vi-tri-kho.xlsx"'},
    )


@router.post("/locations/upload")
def upload_warehouse_locations(
    warehouse_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_warehouse_admin(current_user)
    warehouse = db.get(WarehouseModel, warehouse_id)
    if warehouse is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy kho.")
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="Vui lòng tải lên file Excel .xlsx hoặc .xlsm.")

    try:
        workbook = load_workbook(BytesIO(file.file.read()), read_only=True, data_only=True)
        rows = list(workbook.active.iter_rows(values_only=True))
        if not rows:
            raise HTTPException(status_code=400, detail="File Excel không có dữ liệu.")
        headers = [LOCATION_HEADER_ALIASES.get(_header(val), _header(val)) for val in rows[0]]
        if "code" not in headers:
            raise HTTPException(status_code=400, detail="Thiếu cột bắt buộc: Mã vị trí.")

        existing_locations = db.scalars(
            select(LocationModel).where(LocationModel.warehouse_id == warehouse_id)
        ).all()
        existing_by_code = {loc.code.strip().upper(): loc for loc in existing_locations if loc.code}

        seen_in_file: set[str] = set()
        created = 0
        updated = 0
        skipped: list[str] = []

        for row_number, values in enumerate(rows[1:], start=2):
            if not any(v is not None and str(v).strip() for v in values):
                continue
            data = dict(zip(headers, values))
            raw_code = str(data.get("code") or "").strip()
            if not raw_code:
                continue
            if "bắt buộc" in raw_code.lower() or "vd:" in raw_code.lower():
                continue

            code = raw_code.upper()
            if len(code) > 40:
                raise HTTPException(status_code=400, detail=f"Dòng {row_number}: Mã vị trí '{code}' vượt quá 40 ký tự.")
            if code in seen_in_file:
                raise HTTPException(status_code=409, detail=f"Dòng {row_number}: Mã vị trí '{code}' bị lặp trong file.")
            seen_in_file.add(code)

            raw_name = str(data.get("name") or "").strip()
            name = raw_name[:120] if raw_name else None

            raw_status = str(data.get("status") or "").strip().lower()
            is_active: bool | None = None
            if raw_status:
                if raw_status in ("inactive", "ngưng", "ngung", "ngưng dùng", "ngưng sử dụng", "0", "false", "no"):
                    is_active = False
                elif raw_status in ("active", "đang dùng", "dang dung", "hoạt động", "1", "true", "yes"):
                    is_active = True

            existing = existing_by_code.get(code)
            if existing is not None:
                if name is not None:
                    existing.name = name
                if is_active is not None:
                    if not is_active and existing.is_active:
                        has_stock = db.scalar(
                            select(LotModel.id)
                            .where(LotModel.location_id == existing.id, LotModel.quantity_on_hand > 0)
                            .limit(1)
                        )
                        if has_stock is not None:
                            skipped.append(f"{code} (đang còn tồn kho, không thể ngưng)")
                            continue
                    existing.is_active = is_active
                updated += 1
            else:
                loc = LocationModel(
                    warehouse_id=warehouse_id,
                    code=code,
                    name=name,
                    is_active=True if is_active is None else is_active,
                )
                db.add(loc)
                existing_by_code[code] = loc
                created += 1

        db.commit()
        return {
            "ok": True,
            "imported": created + updated,
            "created": created,
            "updated": updated,
            "skipped": skipped,
        }
    except HTTPException:
        db.rollback()
        raise
    except (InvalidFileException, BadZipFile, OSError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Không thể đọc file Excel: {exc}") from exc


@router.post("/locations/bulk-delete")
def bulk_delete_warehouse_locations(
    payload: BulkDeleteLocationsRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_warehouse_admin(current_user)
    unique_ids = list(dict.fromkeys(payload.location_ids))
    locations = db.scalars(select(LocationModel).where(LocationModel.id.in_(unique_ids))).all()
    deleted_ids: list[int] = []
    skipped: list[dict[str, object]] = []
    for loc in locations:
        has_stock = db.scalar(
            select(LotModel.id)
            .where(LotModel.location_id == loc.id, LotModel.quantity_on_hand > 0)
            .limit(1)
        )
        if has_stock is not None:
            skipped.append({"id": loc.id, "code": loc.code, "reason": "Đang còn tồn kho"})
            continue
        has_lot = db.scalar(select(LotModel.id).where(LotModel.location_id == loc.id).limit(1))
        has_tx = db.scalar(select(TransactionModel.id).where(TransactionModel.location_id == loc.id).limit(1))
        has_alloc = db.scalar(select(DeliveryAllocation.id).where(DeliveryAllocation.location_id == loc.id).limit(1))
        if has_lot is not None or has_tx is not None or has_alloc is not None:
            skipped.append({"id": loc.id, "code": loc.code, "reason": "Đã phát sinh lịch sử kho (hãy chọn Ngưng sử dụng)"})
            continue
        try:
            with db.begin_nested():
                db.delete(loc)
                db.flush()
            deleted_ids.append(loc.id)
        except IntegrityError:
            skipped.append({"id": loc.id, "code": loc.code, "reason": "Đang được liên kết trong dữ liệu kho"})
    db.commit()
    return {
        "ok": True,
        "deleted": len(deleted_ids),
        "deleted_ids": deleted_ids,
        "skipped": skipped,
    }


@router.patch("/locations/{location_id}", response_model=WarehouseLocation)
def update_warehouse_location_status(
    location_id: int,
    payload: WarehouseLocationStatusUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_warehouse_admin(current_user)
    location = db.get(LocationModel, location_id)
    if location is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy vị trí kho.")

    if payload.code is not None:
        new_code = payload.code.strip().upper()
        if not new_code:
            raise HTTPException(status_code=422, detail="Mã vị trí không được để trống.")
        if new_code.lower() != (location.code or "").lower():
            dup = db.scalar(
                select(LocationModel.id).where(
                    LocationModel.warehouse_id == location.warehouse_id,
                    func.lower(LocationModel.code) == new_code.lower(),
                    LocationModel.id != location.id,
                )
            )
            if dup is not None:
                raise HTTPException(status_code=409, detail="Mã vị trí đã tồn tại trong kho này.")
            location.code = new_code

    if payload.name is not None:
        location.name = payload.name.strip() or None

    if payload.is_active is not None:
        if not payload.is_active and location.is_active:
            has_stock = db.scalar(
                select(LotModel.id)
                .where(LotModel.location_id == location_id, LotModel.quantity_on_hand > 0)
                .limit(1)
            )
            if has_stock is not None:
                raise HTTPException(
                    status_code=409,
                    detail="Không thể ngưng vị trí còn tồn kho. Hãy chuyển hết tồn trước.",
                )
        location.is_active = payload.is_active

    db.commit()
    db.refresh(location)
    return location


@router.delete("/locations/{location_id}")
def delete_warehouse_location(
    location_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_warehouse_admin(current_user)
    location = db.get(LocationModel, location_id)
    if location is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy vị trí kho.")
    has_stock = db.scalar(
        select(LotModel.id)
        .where(LotModel.location_id == location_id, LotModel.quantity_on_hand > 0)
        .limit(1)
    )
    if has_stock is not None:
        raise HTTPException(
            status_code=409,
            detail="Không thể xóa vị trí còn tồn kho. Hãy chuyển hết tồn trước.",
        )
    has_lot = db.scalar(select(LotModel.id).where(LotModel.location_id == location_id).limit(1))
    has_tx = db.scalar(select(TransactionModel.id).where(TransactionModel.location_id == location_id).limit(1))
    has_alloc = db.scalar(select(DeliveryAllocation.id).where(DeliveryAllocation.location_id == location_id).limit(1))
    if has_lot is not None or has_tx is not None or has_alloc is not None:
        raise HTTPException(
            status_code=409,
            detail="Vị trí này đã phát sinh lịch sử nhập/xuất kho, không thể xóa vĩnh viễn. Hãy bấm 'Ngưng sử dụng'.",
        )
    try:
        db.delete(location)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Vị trí đang được liên kết dữ liệu kho, không thể xóa. Hãy bấm 'Ngưng sử dụng'.",
        )
    return {"ok": True, "deleted_id": location_id}


@router.get("/lots/", response_model=List[InventoryLot])
def list_lots(
    warehouse_id: int | None = None,
    product_id: int | None = None,
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = _effective_dist_id(current_user, distributor_id)
    query = db.query(LotModel).filter(LotModel.quantity_on_hand > 0).order_by(LotModel.expiry_date, LotModel.id)
    if warehouse_id is not None:
        _get_scoped_warehouse(db, warehouse_id, current_user, effective_dist_id, not_found_status=404)
        query = query.filter(LotModel.warehouse_id == warehouse_id)
    else:
        allowed_wh_ids = _scoped_warehouse_ids(db, effective_dist_id)
        if allowed_wh_ids is not None:
            if not allowed_wh_ids:
                return []
            query = query.filter(LotModel.warehouse_id.in_(allowed_wh_ids))
    if product_id is not None:
        query = query.filter(LotModel.product_id == product_id)
    return query.all()


@router.get("/lot-details/", response_model=List[InventoryLotDetail])
def list_lot_details(
    warehouse_id: int | None = None,
    product_id: int | None = None,
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return stock by lot/location with active delivery reservations."""
    effective_dist_id = _effective_dist_id(current_user, distributor_id)
    query = db.query(LotModel).filter(LotModel.quantity_on_hand > 0)
    if warehouse_id is not None:
        _get_scoped_warehouse(db, warehouse_id, current_user, effective_dist_id, not_found_status=404)
        query = query.filter(LotModel.warehouse_id == warehouse_id)
    else:
        allowed_wh_ids = _scoped_warehouse_ids(db, effective_dist_id)
        if allowed_wh_ids is not None:
            if not allowed_wh_ids:
                return []
            query = query.filter(LotModel.warehouse_id.in_(allowed_wh_ids))
    if product_id is not None:
        query = query.filter(LotModel.product_id == product_id)
    lots = query.order_by(LotModel.expiry_date, LotModel.id).all()
    if not lots:
        return []

    lot_ids = [lot.id for lot in lots]
    reservation_rows = db.query(
        DeliveryAllocation.lot_id,
        func.coalesce(func.sum(DeliveryAllocation.allocated_quantity), 0),
    ).join(
        DeliveryRequestItem, DeliveryRequestItem.id == DeliveryAllocation.item_id,
    ).join(
        DeliveryRequest, DeliveryRequest.id == DeliveryRequestItem.request_id,
    ).filter(
        DeliveryAllocation.lot_id.in_(lot_ids),
        DeliveryRequest.status.in_(("DRAFT", "SUBMITTED", "RECEIVED")),
    ).group_by(DeliveryAllocation.lot_id).all()
    reserved_by_lot = {lot_id: int(quantity) for lot_id, quantity in reservation_rows}
    products = {
        product.id: product
        for product in db.query(DistributorProduct).filter(DistributorProduct.id.in_({lot.product_id for lot in lots})).all()
    }
    location_ids = {lot.location_id for lot in lots if lot.location_id is not None}
    locations = {
        location.id: location
        for location in db.query(LocationModel).filter(LocationModel.id.in_(location_ids)).all()
    } if location_ids else {}

    directory = NppDirectory(db)
    ip_by_product = crud.resolve_invoice_products_map(db, set(products.keys()))
    result_lots: list[InventoryLotDetail] = []
    for lot in lots:
        ip = ip_by_product.get(lot.product_id)
        if ip is not None:
            p_code = ip.code
            p_name = ip.name
            p_unit = ip.unit_name or (
                (products[lot.product_id].unit or "")
                if lot.product_id in products
                else ""
            )
        else:
            p_code = (
                directory.label(lot.product_id, products[lot.product_id].sku, products[lot.product_id].name)[0]
                if lot.product_id in products else str(lot.product_id)
            )
            p_name = (
                directory.label(lot.product_id, products[lot.product_id].sku, products[lot.product_id].name)[1]
                if lot.product_id in products else "Sản phẩm"
            )
            p_unit = (
                (products[lot.product_id].unit or "")
                if lot.product_id in products
                else ""
            )
        result_lots.append(
            InventoryLotDetail(
                id=lot.id,
                warehouse_id=lot.warehouse_id,
                location_id=lot.location_id,
                location_code=locations[lot.location_id].code if lot.location_id in locations else None,
                location_name=locations[lot.location_id].name if lot.location_id in locations else None,
                product_id=lot.product_id,
                product_code=p_code,
                product_name=p_name,
                invoice_product_id=ip.id if ip else None,
                invoice_product_code=ip.code if ip else None,
                invoice_product_name=ip.name if ip else None,
                unit=p_unit,
                lot_number=lot.lot_number,
                expiry_date=lot.expiry_date,
                quantity_on_hand=lot.quantity_on_hand,
                locked_quantity=lot.locked_quantity,
                reserved_quantity=reserved_by_lot.get(lot.id, 0),
                available_quantity=max(
                    0, lot.quantity_on_hand - lot.locked_quantity - reserved_by_lot.get(lot.id, 0)
                ),
                unit_cost=lot.unit_cost,
            )
        )
    return result_lots


@router.get("/stock-levels/", response_model=List[StockLevel])
def stock_levels(
    warehouse_id: int | None = None,
    category_id: int | None = None,
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = _effective_dist_id(current_user, distributor_id)
    if warehouse_id is not None:
        _get_scoped_warehouse(db, warehouse_id, current_user, effective_dist_id, not_found_status=404)
    return crud.get_stock_levels(
        db,
        warehouse_id=warehouse_id,
        category_id=category_id,
        distributor_id=effective_dist_id,
    )


@router.post("/adjust/", response_model=InventoryTransaction, status_code=201)
def adjust_stock(
    payload: StockAdjust,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _get_scoped_warehouse(db, payload.warehouse_id, current_user)
    try:
        return crud.adjust_stock(
            db, payload, created_by=getattr(current_user, "username", None) or "system"
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/transfers/", response_model=InventoryTransferResponse, status_code=201)
def create_location_transfer(
    payload: InventoryTransferCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _get_scoped_warehouse(db, payload.warehouse_id, current_user)
    try:
        return crud.create_location_transfer(
            db, payload,
            created_by=getattr(current_user, "username", None) or payload.created_by or "system",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/transfers/{transfer_id}/confirm", response_model=InventoryTransferResponse)
def confirm_location_transfer(
    transfer_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    transfer = db.get(TransferModel, transfer_id)
    if transfer is not None:
        _get_scoped_warehouse(db, transfer.warehouse_id, current_user, not_found_status=404)
    try:
        return crud.confirm_location_transfer(db, transfer_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/transfers/", response_model=List[InventoryTransferResponse])
def list_location_transfers(
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = _effective_dist_id(current_user, distributor_id)
    query = db.query(TransferModel)
    allowed_wh_ids = _scoped_warehouse_ids(db, effective_dist_id)
    if allowed_wh_ids is not None:
        if not allowed_wh_ids:
            return []
        query = query.filter(TransferModel.warehouse_id.in_(allowed_wh_ids))
    return query.order_by(TransferModel.created_at.desc()).all()
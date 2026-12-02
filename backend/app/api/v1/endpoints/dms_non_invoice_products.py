from datetime import datetime
from io import BytesIO
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.auth import (
    ensure_entity_in_distributor_scope,
    get_current_user,
    resolve_distributor_scope,
)
from app.core.database import get_db
from app.models.product import DmsNonInvoiceProduct
from app.models.user import User
from app.models.vinamilk import VinamilkOrderSnapshot
from app.schemas.dms_non_invoice_product import (
    DmsNonInvoiceProductBulkAdd,
    DmsNonInvoiceProductBulkDelete,
    DmsNonInvoiceProductCreate,
    DmsNonInvoiceProductItem,
    DmsNonInvoiceProductUpdate,
    DmsOrderProductCandidate,
)

router = APIRouter(prefix="/dms-non-invoice-products", tags=["dms-non-invoice-products"])


def _normalize_code(raw: str) -> str:
    return (raw or "").strip().upper()


@router.get("", response_model=List[DmsNonInvoiceProductItem])
@router.get("/", response_model=List[DmsNonInvoiceProductItem])
def list_dms_non_invoice_products(
    distributor_id: Optional[int] = None,
    search: Optional[str] = None,
    supplier: Optional[str] = None,
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Danh sách Sản phẩm DMS không xuất hóa đơn."""
    scoped_dist_id = resolve_distributor_scope(current_user, distributor_id)
    stmt = select(DmsNonInvoiceProduct).order_by(
        DmsNonInvoiceProduct.product_code.asc(), DmsNonInvoiceProduct.id.desc()
    )
    if scoped_dist_id is not None:
        stmt = stmt.where(
            (DmsNonInvoiceProduct.distributor_id == scoped_dist_id)
            | (DmsNonInvoiceProduct.distributor_id.is_(None))
        )
    if supplier and supplier.strip() and supplier.strip().upper() != "ALL":
        stmt = stmt.where(func.upper(DmsNonInvoiceProduct.supplier) == supplier.strip().upper())
    if status and status.strip() and status.strip().upper() != "ALL":
        stmt = stmt.where(DmsNonInvoiceProduct.status == status.strip().lower())
    if search and search.strip():
        q = f"%{search.strip()}%"
        stmt = stmt.where(
            DmsNonInvoiceProduct.product_code.ilike(q)
            | DmsNonInvoiceProduct.product_name.ilike(q)
            | DmsNonInvoiceProduct.reason.ilike(q)
            | DmsNonInvoiceProduct.supplier.ilike(q)
        )
    return list(db.scalars(stmt).all())


@router.get("/dms-candidates", response_model=List[DmsOrderProductCandidate])
def list_dms_order_product_candidates(
    distributor_id: Optional[int] = None,
    search: Optional[str] = None,
    limit: int = 200,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Liệt kê các mã sản phẩm xuất hiện trong đơn hàng DMS đã đồng bộ để chọn nhanh vào danh sách không XHĐ."""
    scoped_dist_id = resolve_distributor_scope(current_user, distributor_id)

    excluded_stmt = select(DmsNonInvoiceProduct.product_code)
    if scoped_dist_id is not None:
        excluded_stmt = excluded_stmt.where(
            (DmsNonInvoiceProduct.distributor_id == scoped_dist_id)
            | (DmsNonInvoiceProduct.distributor_id.is_(None))
        )
    excluded_codes = {
        _normalize_code(c) for c in db.scalars(excluded_stmt).all() if _normalize_code(c)
    }

    stmt = (
        select(
            VinamilkOrderSnapshot.product_code,
            func.max(VinamilkOrderSnapshot.product_name).label("product_name"),
            func.count(func.distinct(VinamilkOrderSnapshot.order_number)).label("order_count"),
        )
        .where(
            VinamilkOrderSnapshot.product_code.is_not(None),
            VinamilkOrderSnapshot.product_code != "",
        )
        .group_by(VinamilkOrderSnapshot.product_code)
        .order_by(func.count(func.distinct(VinamilkOrderSnapshot.order_number)).desc())
    )
    if search and search.strip():
        q = f"%{search.strip()}%"
        stmt = stmt.where(
            VinamilkOrderSnapshot.product_code.ilike(q)
            | VinamilkOrderSnapshot.product_name.ilike(q)
        )
    stmt = stmt.limit(max(1, min(limit, 500)))

    rows = db.execute(stmt).all()
    results: list[DmsOrderProductCandidate] = []
    seen: set[str] = set()
    for code, name, order_cnt in rows:
        norm = _normalize_code(code)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        results.append(
            DmsOrderProductCandidate(
                product_code=norm,
                product_name=(name or "").strip(),
                supplier="",
                order_count=int(order_cnt or 0),
                already_excluded=norm in excluded_codes,
            )
        )
    return results


@router.post("", response_model=DmsNonInvoiceProductItem)
@router.post("/", response_model=DmsNonInvoiceProductItem)
def create_dms_non_invoice_product(
    payload: DmsNonInvoiceProductCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    scoped_dist_id = resolve_distributor_scope(current_user, payload.distributor_id)
    code = _normalize_code(payload.product_code)
    if not code:
        raise HTTPException(status_code=400, detail="Mã sản phẩm DMS không được để trống")

    dup_stmt = select(DmsNonInvoiceProduct).where(
        DmsNonInvoiceProduct.product_code == code,
        DmsNonInvoiceProduct.distributor_id == scoped_dist_id,
    )
    if db.scalar(dup_stmt):
        raise HTTPException(
            status_code=400,
            detail=f"Mã sản phẩm DMS '{code}' đã có trong danh sách không XHĐ",
        )

    item = DmsNonInvoiceProduct(
        distributor_id=scoped_dist_id,
        product_code=code,
        product_name=(payload.product_name or "").strip(),
        supplier=(payload.supplier or "").strip().upper(),
        reason=(payload.reason or "").strip() or None,
        status=(payload.status or "active").strip().lower(),
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.post("/bulk-add")
def bulk_add_dms_non_invoice_products(
    payload: DmsNonInvoiceProductBulkAdd,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    scoped_dist_id = resolve_distributor_scope(current_user, payload.distributor_id)
    existing_codes = {
        _normalize_code(c)
        for c in db.scalars(
            select(DmsNonInvoiceProduct.product_code).where(
                DmsNonInvoiceProduct.distributor_id == scoped_dist_id
            )
        ).all()
    }
    created = 0
    skipped = 0
    for it in payload.items:
        code = _normalize_code(it.product_code)
        if not code or code in existing_codes:
            skipped += 1
            continue
        existing_codes.add(code)
        db.add(
            DmsNonInvoiceProduct(
                distributor_id=scoped_dist_id,
                product_code=code,
                product_name=(it.product_name or "").strip(),
                supplier=(it.supplier or "").strip().upper(),
                reason=(it.reason or "").strip() or None,
                status="active",
            )
        )
        created += 1
    db.commit()
    return {"created": created, "skipped": skipped}


@router.put("/{item_id}", response_model=DmsNonInvoiceProductItem)
def update_dms_non_invoice_product(
    item_id: int,
    payload: DmsNonInvoiceProductUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    item = db.get(DmsNonInvoiceProduct, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Không tìm thấy sản phẩm DMS không XHĐ")
    ensure_entity_in_distributor_scope(current_user, item.distributor_id)

    if payload.product_code is not None:
        new_code = _normalize_code(payload.product_code)
        if not new_code:
            raise HTTPException(status_code=400, detail="Mã sản phẩm DMS không được để trống")
        if new_code != item.product_code:
            dup = db.scalar(
                select(DmsNonInvoiceProduct).where(
                    DmsNonInvoiceProduct.product_code == new_code,
                    DmsNonInvoiceProduct.distributor_id == item.distributor_id,
                    DmsNonInvoiceProduct.id != item.id,
                )
            )
            if dup:
                raise HTTPException(
                    status_code=400,
                    detail=f"Mã sản phẩm DMS '{new_code}' đã tồn tại trong danh sách không XHĐ",
                )
            item.product_code = new_code

    if payload.product_name is not None:
        item.product_name = payload.product_name.strip()
    if payload.supplier is not None:
        item.supplier = payload.supplier.strip().upper()
    if payload.reason is not None:
        item.reason = payload.reason.strip() or None
    if payload.status is not None:
        item.status = payload.status.strip().lower()
    item.updated_at = datetime.utcnow()

    db.commit()
    db.refresh(item)
    return item


@router.delete("/{item_id}")
def delete_dms_non_invoice_product(
    item_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    item = db.get(DmsNonInvoiceProduct, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Không tìm thấy sản phẩm DMS không XHĐ")
    ensure_entity_in_distributor_scope(current_user, item.distributor_id)
    db.delete(item)
    db.commit()
    return {"deleted": True, "id": item_id}


@router.post("/bulk-delete")
def bulk_delete_dms_non_invoice_products(
    payload: DmsNonInvoiceProductBulkDelete,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    items = list(
        db.scalars(
            select(DmsNonInvoiceProduct).where(DmsNonInvoiceProduct.id.in_(payload.ids))
        ).all()
    )
    deleted_count = 0
    for item in items:
        ensure_entity_in_distributor_scope(current_user, item.distributor_id)
        db.delete(item)
        deleted_count += 1
    db.commit()
    return {"deleted": deleted_count}


@router.get("/template")
def download_dms_non_invoice_template(
    current_user: User = Depends(get_current_user),
):
    wb = Workbook()
    ws = wb.active
    ws.title = "SP_DMS_Khong_XHD"
    ws.append(["Mã SP DMS", "Tên sản phẩm DMS", "Nhà cung cấp", "Lý do không XHĐ"])
    ws.append(["KM001", "Ly thủy tinh khuyến mãi", "VINAMILK", "Hàng tặng khuyến mãi không xuất HĐ"])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="mau_san_pham_dms_khong_xhd.xlsx"'
        },
    )


@router.post("/import-excel")
async def import_dms_non_invoice_excel(
    file: UploadFile = File(...),
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    scoped_dist_id = resolve_distributor_scope(current_user, distributor_id)
    content = await file.read()
    try:
        wb = load_workbook(BytesIO(content), data_only=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Không đọc được file Excel: {exc}") from exc

    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 2:
        raise HTTPException(status_code=400, detail="File Excel không có dữ liệu")

    existing_map = {
        _normalize_code(it.product_code): it
        for it in db.scalars(
            select(DmsNonInvoiceProduct).where(
                DmsNonInvoiceProduct.distributor_id == scoped_dist_id
            )
        ).all()
    }

    created = 0
    updated = 0
    for raw_row in rows[1:]:
        if not raw_row or not raw_row[0]:
            continue
        code = _normalize_code(str(raw_row[0]))
        if not code:
            continue
        name = str(raw_row[1]).strip() if len(raw_row) > 1 and raw_row[1] is not None else ""
        supplier = (
            str(raw_row[2]).strip().upper()
            if len(raw_row) > 2 and raw_row[2] is not None
            else ""
        )
        reason = (
            str(raw_row[3]).strip()
            if len(raw_row) > 3 and raw_row[3] is not None
            else ""
        ) or None

        if code in existing_map:
            obj = existing_map[code]
            if name:
                obj.product_name = name
            if supplier:
                obj.supplier = supplier
            if reason is not None:
                obj.reason = reason
            obj.status = "active"
            obj.updated_at = datetime.utcnow()
            updated += 1
        else:
            obj = DmsNonInvoiceProduct(
                distributor_id=scoped_dist_id,
                product_code=code,
                product_name=name,
                supplier=supplier,
                reason=reason,
                status="active",
            )
            db.add(obj)
            existing_map[code] = obj
            created += 1

    db.commit()
    return {"created": created, "updated": updated}

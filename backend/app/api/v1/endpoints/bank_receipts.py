import re
from datetime import date
import math
from typing import List, Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.auth import ensure_entity_in_distributor_scope, get_current_user, resolve_distributor_scope
from app.core.database import get_db
from app.crud import bank_receipt as crud
from app.crud.bank_receipt import DuplicateBankReceiptError
from app.models.customer import Store
from app.models.finance import BankReceipt
from app.models.user import User
from app.schemas.bank_receipt import (
    AllocatableEmployeeDayOut,
    AllocatableOrderOut,
    AllocatableStoreDebtOut,
    BankReceiptAllocateRequest,
    BankReceiptCreate,
    BankReceiptOut,
    BankReceiptPageOut,
    BankStatementCommitOut,
    BankStatementCommitRequest,
    BankStatementPreviewOut,
    BankStatementPreviewRow,
)
from app.services.bank_statement_parser import _normalize_text, parse_bank_statement

router = APIRouter(prefix="/bank-receipts", tags=["bank-receipts"])


@router.post("", response_model=BankReceiptOut)
def create_bank_receipt(
    payload: BankReceiptCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Tạo phiếu thu tiền chuyển khoản từ ngân hàng."""
    effective_dist_id = resolve_distributor_scope(current_user, None)
    try:
        return crud.create_bank_receipt(
            db, payload, created_by=current_user.username, distributor_id=effective_dist_id
        )
    except DuplicateBankReceiptError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/paginated", response_model=BankReceiptPageOut)
def list_bank_receipts_paginated(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    status: Optional[str] = None,
    store_id: Optional[int] = None,
    search: Optional[str] = None,
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lấy danh sách phiếu thu chuyển khoản có phân trang phía server."""
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    base_stmt = select(BankReceipt)
    if effective_dist_id is not None:
        base_stmt = base_stmt.where(BankReceipt.distributor_id == effective_dist_id)
    if status and status != "ALL":
        base_stmt = base_stmt.where(BankReceipt.status == status)
    if store_id is not None:
        base_stmt = base_stmt.where(BankReceipt.store_id == store_id)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        base_stmt = base_stmt.where(
            or_(
                BankReceipt.code.ilike(pattern),
                BankReceipt.ref_number.ilike(pattern),
                BankReceipt.account_number.ilike(pattern),
                BankReceipt.description.ilike(pattern),
                BankReceipt.bank_name.ilike(pattern),
            )
        )

    total = db.scalar(select(func.count()).select_from(base_stmt.subquery())) or 0
    total_pages = max(1, math.ceil(total / page_size))
    offset = (page - 1) * page_size

    items = db.scalars(
        base_stmt.options(
            selectinload(BankReceipt.store),
            selectinload(BankReceipt.customer),
            selectinload(BankReceipt.allocations),
        )
        .order_by(BankReceipt.transaction_date.desc(), BankReceipt.id.desc())
        .offset(offset)
        .limit(page_size)
    ).all()

    return BankReceiptPageOut(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.get("", response_model=List[BankReceiptOut])
def list_bank_receipts(
    status: Optional[str] = None,
    store_id: Optional[int] = None,
    from_date: Optional[date] = None,
    to_date: Optional[date] = None,
    limit: int = 200,
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lấy danh sách các khoản tiền chuyển khoản ngân hàng."""
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return crud.list_bank_receipts(
        db,
        status=status,
        store_id=store_id,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
        distributor_id=effective_dist_id,
    )


def _match_store_from_description(
    description: str,
    stores_by_phone: dict,
    stores_list: list,
):
    if not description:
        return None, None
    digits = re.findall(r"(?<!\d)0\d{8,10}(?!\d)", description)
    for phone in digits:
        if phone in stores_by_phone:
            return stores_by_phone[phone], f"Khớp SĐT {phone}"

    norm_desc = _normalize_text(description)
    for store, norm_name, norm_owner, norm_code in stores_list:
        if norm_code and len(norm_code) >= 4 and norm_code in norm_desc:
            return store, f"Khớp mã {store.code}"
        if norm_owner and len(norm_owner) >= 6 and norm_owner in norm_desc:
            return store, f"Khớp tên chủ CH"
        if norm_name and len(norm_name) >= 6 and norm_name in norm_desc:
            return store, f"Khớp tên cửa hàng"
    return None, None


@router.post("/import/preview", response_model=BankStatementPreviewOut)
async def preview_bank_statement(
    file: UploadFile = File(...),
    bank_name: Optional[str] = Form(default=None),
    account_number: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Đọc file sao kê ngân hàng (.xlsx / .csv), phát hiện trùng lặp và gợi ý cửa hàng."""
    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="File sao kê trống.")
    try:
        parsed = parse_bank_statement(file_bytes, file.filename or "statement.xlsx")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Không thể đọc file sao kê: {exc}")

    final_bank = (bank_name or "").strip() or parsed.bank_name
    final_acc = (account_number or "").strip() or parsed.account_number

    effective_dist_id = resolve_distributor_scope(current_user, None)
    existing_refs = set()
    ref_stmt = select(BankReceipt.ref_number).where(BankReceipt.ref_number.is_not(None))
    if effective_dist_id is not None:
        ref_stmt = ref_stmt.where(BankReceipt.distributor_id == effective_dist_id)
    if final_acc:
        ref_stmt = ref_stmt.where(BankReceipt.account_number == final_acc)
    existing_refs = set(db.scalars(ref_stmt).all())

    store_stmt = select(Store)
    if effective_dist_id is not None:
        store_stmt = store_stmt.where(Store.distributor_id == effective_dist_id)
    all_stores = db.scalars(store_stmt).all()
    stores_by_phone = {}
    stores_list = []
    for st in all_stores:
        if st.phone:
            clean_phone = re.sub(r"\D", "", st.phone)
            if clean_phone:
                stores_by_phone[clean_phone] = st
        stores_list.append(
            (
                st,
                _normalize_text(st.name or ""),
                _normalize_text(st.owner_name or ""),
                _normalize_text(st.code or ""),
            )
        )

    seen_in_file = set()
    preview_rows: List[BankStatementPreviewRow] = []
    ready_count = 0
    duplicate_count = 0
    invalid_count = 0
    total_ready_amount = 0.0

    for row in parsed.rows:
        if row.error:
            status = "INVALID"
            invalid_count += 1
        elif row.ref_number in existing_refs or row.ref_number in seen_in_file:
            status = "DUPLICATE"
            duplicate_count += 1
        else:
            status = "READY"
            ready_count += 1
            total_ready_amount += row.amount
        seen_in_file.add(row.ref_number)

        matched_store, match_reason = _match_store_from_description(
            row.description, stores_by_phone, stores_list
        )
        preview_rows.append(
            BankStatementPreviewRow(
                row_index=row.row_index,
                transaction_date=row.transaction_date,
                raw_date=row.raw_date,
                ref_number=row.ref_number,
                amount=row.amount,
                balance=row.balance,
                description=row.description,
                status=status,
                error=row.error,
                suggested_store_id=matched_store.id if matched_store else None,
                suggested_store_code=matched_store.code if matched_store else None,
                suggested_store_name=matched_store.name if matched_store else None,
                match_reason=match_reason,
            )
        )

    return BankStatementPreviewOut(
        bank_name=final_bank,
        account_number=final_acc,
        account_holder=parsed.account_holder,
        period_text=parsed.period_text,
        total_rows=len(preview_rows),
        ready_count=ready_count,
        duplicate_count=duplicate_count,
        invalid_count=invalid_count,
        skipped_debit_count=parsed.skipped_debit_count,
        total_ready_amount=round(total_ready_amount, 2),
        rows=preview_rows,
    )


@router.post("/import/commit", response_model=BankStatementCommitOut)
def commit_bank_statement(
    payload: BankStatementCommitRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Tạo hàng loạt phiếu thu chuyển khoản ở trạng thái UNALLOCATED (Chờ phân bổ)."""
    effective_dist_id = resolve_distributor_scope(current_user, None)
    created_receipts: List[BankReceipt] = []
    skipped_duplicate_count = 0
    failed_count = 0
    errors: List[str] = []

    for idx, item in enumerate(payload.rows, start=1):
        try:
            receipt = crud.create_bank_receipt(
                db,
                BankReceiptCreate(
                    bank_name=payload.bank_name,
                    account_number=payload.account_number,
                    ref_number=item.ref_number,
                    transaction_date=item.transaction_date,
                    store_id=item.store_id,
                    amount=item.amount,
                    description=item.description,
                ),
                created_by=current_user.username,
                distributor_id=effective_dist_id,
            )
            loaded = crud.get_bank_receipt(db, receipt.id) or receipt
            created_receipts.append(loaded)
        except DuplicateBankReceiptError:
            skipped_duplicate_count += 1
        except ValueError as exc:
            failed_count += 1
            errors.append(f"Dòng {idx} ({item.ref_number}): {exc}")

    return BankStatementCommitOut(
        created_count=len(created_receipts),
        skipped_duplicate_count=skipped_duplicate_count,
        failed_count=failed_count,
        errors=errors,
        created_receipts=created_receipts,
    )


@router.get("/{receipt_id}", response_model=BankReceiptOut)
def get_bank_receipt(
    receipt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    receipt = crud.get_bank_receipt(db, receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiếu chuyển khoản.")
    ensure_entity_in_distributor_scope(current_user, receipt.distributor_id)
    return receipt


@router.get("/{receipt_id}/allocatable-orders", response_model=List[AllocatableOrderOut])
def get_allocatable_orders(
    receipt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lấy danh sách các đơn hàng còn nợ của Cửa hàng (thuộc các chuyến/ngày khác nhau) có thể gạch nợ."""
    receipt = crud.get_bank_receipt(db, receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiếu chuyển khoản.")
    ensure_entity_in_distributor_scope(current_user, receipt.distributor_id)

    return crud.get_allocatable_orders_for_store(
        db,
        store_id=receipt.store_id,
        customer_code=receipt.customer.code if receipt.customer else None,
    )


@router.get(
    "/{receipt_id}/allocatable-employee-days",
    response_model=List[AllocatableEmployeeDayOut],
)
def get_allocatable_employee_days(
    receipt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lấy công nợ còn lại theo ngày/nhân viên có đơn thuộc cửa hàng chuyển tiền."""
    receipt = crud.get_bank_receipt(db, receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiếu chuyển khoản.")
    ensure_entity_in_distributor_scope(current_user, receipt.distributor_id)

    return crud.get_allocatable_employee_days_for_store(
        db,
        store_id=receipt.store_id,
        customer_code=receipt.customer.code if receipt.customer else None,
    )


@router.get(
    "/{receipt_id}/allocatable-store-debt",
    response_model=Optional[AllocatableStoreDebtOut],
)
def get_allocatable_store_debt(
    receipt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    receipt = crud.get_bank_receipt(db, receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiếu chuyển khoản.")
    ensure_entity_in_distributor_scope(current_user, receipt.distributor_id)
    return crud.get_allocatable_store_debt(db, receipt.store_id)


@router.post("/{receipt_id}/allocate", response_model=BankReceiptOut)
def allocate_bank_receipt(
    receipt_id: int,
    payload: BankReceiptAllocateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Phân bổ số tiền chuyển khoản của Cửa hàng cho nhiều đơn hàng / nhân viên giao hàng."""
    receipt = crud.get_bank_receipt(db, receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiếu chuyển khoản.")
    ensure_entity_in_distributor_scope(current_user, receipt.distributor_id)
    try:
        return crud.allocate_bank_receipt(
            db,
            receipt_id=receipt_id,
            allocations=payload.allocations,
            created_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{receipt_id}/allocations/{allocation_id}", response_model=BankReceiptOut)
def cancel_allocation(
    receipt_id: int,
    allocation_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Hủy một dòng phân bổ gạch nợ (phục hồi trạng thái đơn và nợ nhân viên)."""
    receipt = crud.get_bank_receipt(db, receipt_id)
    if not receipt:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiếu chuyển khoản.")
    ensure_entity_in_distributor_scope(current_user, receipt.distributor_id)
    try:
        return crud.cancel_allocation(db, receipt_id=receipt_id, allocation_id=allocation_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import List, Optional
from uuid import uuid4
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.money import MONEY_ZERO, to_money
from app.models.customer import Customer, Store
from app.models.employee import Employee
from app.models.finance import BankReceipt, DebtLedgerEntry, PaymentAllocation
from app.models.inventory import DeliveryRequest, DeliveryRequestOrder
from app.schemas.bank_receipt import (
    BankReceiptCreate,
    PaymentAllocationItemCreate,
)


class DuplicateBankReceiptError(ValueError):
    """Raised when an imported bank statement transaction already exists."""


def _net_order_amount(order: DeliveryRequestOrder) -> float:
    net_amount = getattr(order, "net_amount", None)
    if net_amount is not None:
        return max(0.0, float(net_amount))
    returned_amount = float(getattr(order, "returned_amount", 0.0) or 0.0)
    return max(0.0, float(order.amount) - returned_amount)


def _code(prefix: str) -> str:
    return f"{prefix}-{datetime.utcnow():%y%m%d%H%M%S}-{uuid4().hex[:6].upper()}"


def create_bank_receipt(
    db: Session,
    payload: BankReceiptCreate,
    created_by: Optional[str] = None,
    distributor_id: Optional[int] = None,
) -> BankReceipt:
    amount = to_money(payload.amount)
    if amount <= MONEY_ZERO:
        raise ValueError("Số tiền chuyển khoản phải lớn hơn 0.")

    resolved_dist_id = distributor_id
    if payload.store_id:
        store = db.get(Store, payload.store_id)
        if not store:
            raise ValueError(f"Không tìm thấy Cửa hàng ID {payload.store_id}.")
        if distributor_id is not None and store.distributor_id != distributor_id:
            raise ValueError("Cửa hàng không thuộc Nhà phân phối hiện tại.")
        if resolved_dist_id is None:
            resolved_dist_id = store.distributor_id

    if payload.customer_id:
        cust = db.get(Customer, payload.customer_id)
        if not cust:
            raise ValueError(f"Không tìm thấy Khách hàng ID {payload.customer_id}.")
        if distributor_id is not None and cust.distributor_id != distributor_id:
            raise ValueError("Khách hàng không thuộc Nhà phân phối hiện tại.")
        if resolved_dist_id is None:
            resolved_dist_id = cust.distributor_id

    if payload.account_number and payload.ref_number:
        dup_stmt = select(BankReceipt.id).where(
            BankReceipt.account_number == payload.account_number,
            BankReceipt.ref_number == payload.ref_number,
        )
        if resolved_dist_id is not None:
            dup_stmt = dup_stmt.where(BankReceipt.distributor_id == resolved_dist_id)
        duplicate = db.scalar(dup_stmt)
        if duplicate:
            raise DuplicateBankReceiptError("Giao dịch sao kê này đã được nhập trước đó.")

    from app.core.timezone import vn_today
    from app.services.accounting_period_service import ensure_period_not_locked

    ensure_period_not_locked(
        db,
        payload.transaction_date or vn_today(),
        distributor_id=resolved_dist_id,
        action_label="tạo phiếu thu chuyển khoản",
    )

    receipt = BankReceipt(
        distributor_id=resolved_dist_id,
        code=_code("BR"),
        bank_name=payload.bank_name,
        account_number=payload.account_number,
        ref_number=payload.ref_number,
        transaction_date=payload.transaction_date or datetime.utcnow(),
        party_type="STORE",
        store_id=payload.store_id,
        customer_id=payload.customer_id,
        amount=amount,
        allocated_amount=MONEY_ZERO,
        unallocated_amount=amount,
        status="UNALLOCATED",
        description=payload.description,
        created_by=created_by,
        created_at=datetime.utcnow(),
    )
    db.add(receipt)
    db.commit()
    db.refresh(receipt)
    return receipt


def get_bank_receipt(db: Session, receipt_id: int) -> Optional[BankReceipt]:
    return db.scalar(
        select(BankReceipt)
        .options(
            selectinload(BankReceipt.store),
            selectinload(BankReceipt.customer),
            selectinload(BankReceipt.allocations).selectinload(PaymentAllocation.order),
            selectinload(BankReceipt.allocations).selectinload(PaymentAllocation.employee),
        )
        .where(BankReceipt.id == receipt_id)
    )


def list_bank_receipts(
    db: Session,
    status: Optional[str] = None,
    store_id: Optional[int] = None,
    from_date: Optional[date] = None,
    to_date: Optional[date] = None,
    limit: int = 200,
    distributor_id: Optional[int] = None,
) -> List[BankReceipt]:
    stmt = (
        select(BankReceipt)
        .options(
            selectinload(BankReceipt.store),
            selectinload(BankReceipt.customer),
            selectinload(BankReceipt.allocations).selectinload(PaymentAllocation.order),
            selectinload(BankReceipt.allocations).selectinload(PaymentAllocation.employee),
        )
        .order_by(BankReceipt.transaction_date.desc(), BankReceipt.id.desc())
    )
    if distributor_id is not None:
        stmt = stmt.where(BankReceipt.distributor_id == distributor_id)
    if status and status != "ALL":
        stmt = stmt.where(BankReceipt.status == status)
    if store_id is not None:
        stmt = stmt.where(BankReceipt.store_id == store_id)
    if from_date is not None:
        stmt = stmt.where(BankReceipt.transaction_date >= datetime.combine(from_date, time.min))
    if to_date is not None:
        stmt = stmt.where(BankReceipt.transaction_date <= datetime.combine(to_date, time.max))

    return db.scalars(stmt.limit(limit)).all()


def get_allocatable_orders_for_store(
    db: Session,
    store_id: Optional[int] = None,
    customer_code: Optional[str] = None,
    limit: int = 150,
) -> List[dict]:
    """Lấy danh sách các đơn hàng còn nợ có thể gạch nợ từ tiền chuyển khoản của Cửa hàng."""
    customer_codes = set()
    if customer_code:
        customer_codes.add(customer_code.strip())

    if store_id:
        store_customers = db.scalars(
            select(Customer.code).where(Customer.store_id == store_id)
        ).all()
        for cc in store_customers:
            if cc:
                customer_codes.add(cc.strip())

    stmt = (
        select(DeliveryRequestOrder)
        .options(
            selectinload(DeliveryRequestOrder.request),
            selectinload(DeliveryRequestOrder.employee),
        )
        .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
        .where(
            DeliveryRequest.status == "COMPLETED",
            DeliveryRequestOrder.payment_status.notin_(("PAID", "PAID_BANK", "PAID_CASH", "RETURNED"))
        )
    )

    if customer_codes:
        stmt = stmt.where(DeliveryRequestOrder.customer_code.in_(list(customer_codes)))

    stmt = stmt.order_by(
        DeliveryRequestOrder.order_date.asc().nulls_last(),
        DeliveryRequestOrder.id.asc(),
    )
    orders = db.scalars(stmt.limit(limit)).all()
    if not orders:
        return []

    order_ids = [o.id for o in orders]
    alloc_sums = dict(
        db.execute(
            select(
                PaymentAllocation.order_id,
                func.coalesce(func.sum(PaymentAllocation.amount), 0),
            )
            .where(PaymentAllocation.order_id.in_(order_ids))
            .group_by(PaymentAllocation.order_id)
        ).all()
    )

    results = []
    for order in orders:
        allocated = float(alloc_sums.get(order.id, 0.0))
        net_amt = _net_order_amount(order)
        remaining = max(0.0, net_amt - allocated)
        if remaining > 0.01:
            results.append({
                "id": order.id,
                "delivery_request_id": order.delivery_request_id,
                "delivery_request_code": order.request.code if order.request else "",
                "order_date": order.order_date,
                "order_number": order.order_number,
                "customer_code": order.customer_code,
                "customer_name": order.customer_name,
                "employee_id": order.employee_id,
                "employee_code": order.employee_code,
                "employee_name": order.employee_name,
                "total_amount": net_amt,
                "allocated_amount": allocated,
                "remaining_amount": round(remaining, 2),
                "payment_status": order.payment_status,
            })

    return results


def get_allocatable_employee_days_for_store(
    db: Session,
    store_id: Optional[int] = None,
    customer_code: Optional[str] = None,
) -> List[dict]:
    completed_at_range = db.execute(
        select(
            func.min(DeliveryRequest.completed_at),
            func.max(DeliveryRequest.completed_at),
        ).where(
            DeliveryRequest.status == "COMPLETED",
            DeliveryRequest.completed_at.is_not(None),
            DeliveryRequest.settled_at.is_(None),
        )
    ).one()
    min_completed_at, max_completed_at = completed_at_range
    if min_completed_at is None or max_completed_at is None:
        return []

    from app.crud.delivery_request import list_daily_settlements

    utc_offset = timedelta(hours=7)
    from_date = (min_completed_at.replace(tzinfo=timezone.utc) + utc_offset).date()
    to_date = (max_completed_at.replace(tzinfo=timezone.utc) + utc_offset).date()

    # Chunk into <= 90-day windows to never trigger list_daily_settlements's 93-day guard
    settlements: list[dict] = []
    chunk_start = from_date
    while chunk_start <= to_date:
        chunk_end = min(to_date, chunk_start + timedelta(days=89))
        settlements.extend(list_daily_settlements(db, chunk_start, chunk_end))
        chunk_start = chunk_end + timedelta(days=1)
    employee_ids = {
        row["employee_id"]
        for row in settlements
        if row["employee_id"] is not None and row["remaining_employee_debt"] > 0.01
    }
    employee_names = {
        employee.id: employee.name
        for employee in db.scalars(select(Employee).where(Employee.id.in_(employee_ids))).all()
    } if employee_ids else {}
    return [
        {
            "employee_id": row["employee_id"],
            "employee_code": row["employee_code"],
            "employee_name": row["employee_name"] or employee_names.get(row["employee_id"]),
            "settlement_date": row["settlement_date"],
            "allocated_amount": row["allocated_amount"],
            "paid_bank": row["paid_bank"],
            "remaining_employee_debt": row["remaining_employee_debt"],
        }
        for row in settlements
        if row["employee_id"] is not None
        and row["remaining_employee_debt"] > 0.01
    ]


def get_allocatable_store_debt(db: Session, store_id: Optional[int]) -> dict | None:
    if store_id is None:
        return None
    store = db.get(Store, store_id)
    if not store:
        return None
    from app.crud.debt_ledger import get_store_balance

    remaining = max(0.0, get_store_balance(db, store.id))
    if remaining <= 0.01:
        return None
    return {
        "store_id": store.id,
        "store_code": store.code,
        "store_name": store.name,
        "remaining_store_debt": remaining,
    }


def allocate_bank_receipt(
    db: Session,
    receipt_id: int,
    allocations: List[PaymentAllocationItemCreate],
    created_by: Optional[str] = None,
) -> BankReceipt:
    receipt = db.scalar(
        select(BankReceipt).where(BankReceipt.id == receipt_id).with_for_update()
    )
    if not receipt:
        raise ValueError(f"Không tìm thấy phiếu chuyển khoản ID {receipt_id}.")

    from app.core.timezone import vn_today
    from app.services.accounting_period_service import ensure_period_not_locked

    ensure_period_not_locked(
        db,
        receipt.transaction_date or vn_today(),
        distributor_id=receipt.distributor_id,
        action_label=f"phân bổ gạch nợ chuyển khoản {receipt.code}",
    )

    total_alloc_req = sum(round(float(a.amount), 2) for a in allocations if float(a.amount) > 0)
    if total_alloc_req <= 0:
        raise ValueError("Tổng số tiền phân bổ phải lớn hơn 0.")

    current_unalloc = float(receipt.unallocated_amount)
    if total_alloc_req > current_unalloc + 0.01:
        raise ValueError(
            f"Tổng tiền phân bổ ({total_alloc_req:,.0f}đ) vượt quá số tiền chưa phân bổ còn lại ({current_unalloc:,.0f}đ)."
        )

    now = datetime.utcnow()
    alloc_date = receipt.transaction_date or now
    eligible_customer_codes: set[str] = set()
    if receipt.store_id is not None:
        eligible_customer_codes.update(
            code.strip().upper()
            for code in db.scalars(
                select(Customer.code).where(Customer.store_id == receipt.store_id)
            ).all()
            if code and code.strip()
        )
    if receipt.customer_id is not None:
        customer = db.get(Customer, receipt.customer_id)
        if not customer:
            raise ValueError("Không tìm thấy khách hàng gắn với phiếu chuyển khoản.")
        if eligible_customer_codes and customer.code.strip().upper() not in eligible_customer_codes:
            raise ValueError("Khách hàng trên phiếu không thuộc cửa hàng chuyển tiền.")
        eligible_customer_codes = {customer.code.strip().upper()}

    eligible_employee_days: dict[tuple[date, int], dict] | None = None
    staged_employee_day_allocations: dict[tuple[date, int], float] = {}
    staged_store_allocations: dict[int, float] = {}
    for item in allocations:
        amt = round(float(item.amount), 2)
        if amt <= 0:
            continue
        if item.order_id is not None and (item.employee_id is not None or item.settlement_date is not None):
            raise ValueError("Không thể kết hợp phân bổ theo đơn với phân bổ theo nhân viên/ngày.")
        if item.store_id is not None and (
            item.order_id is not None or item.employee_id is not None or item.settlement_date is not None
        ):
            raise ValueError("Không thể kết hợp phân bổ công nợ cửa hàng với đối tượng khác.")
        if (item.employee_id is None) != (item.settlement_date is None):
            raise ValueError("Phân bổ theo nhân viên cần có cả nhân viên và ngày quyết toán.")

        if item.order_id is None and item.employee_id is not None and item.settlement_date is not None:
            employee = db.scalar(
                select(Employee).where(Employee.id == item.employee_id).with_for_update()
            )
            if not employee:
                raise ValueError(f"Không tìm thấy nhân viên ID {item.employee_id}.")
            if eligible_employee_days is None:
                eligible_employee_days = {
                    (row["settlement_date"], row["employee_id"]): row
                    for row in get_allocatable_employee_days_for_store(
                        db,
                        store_id=receipt.store_id,
                        customer_code=receipt.customer.code if receipt.customer else None,
                    )
                }
            key = (item.settlement_date, item.employee_id)
            target = eligible_employee_days.get(key)
            if not target:
                raise ValueError(
                    "Nhân viên không có đơn hàng thuộc cửa hàng này trong ngày quyết toán đã chọn."
                )
            available = max(
                0.0,
                target["remaining_employee_debt"] - staged_employee_day_allocations.get(key, 0.0),
            )
            if amt > available + 0.01:
                raise ValueError(
                    f"Số tiền phân bổ vượt công nợ còn lại của nhân viên trong ngày ({available:,.0f}đ)."
                )

            pa = PaymentAllocation(
                code=_code("PA"),
                bank_receipt_id=receipt.id,
                order_id=None,
                employee_id=employee.id,
                store_id=receipt.store_id,
                settlement_date=item.settlement_date,
                amount=amt,
                allocation_date=alloc_date,
                note=item.note or f"Gạch nợ NV {employee.code} ngày {item.settlement_date:%d/%m/%Y}",
                created_by=created_by,
                created_at=now,
            )
            db.add(pa)
            db.flush()
            db.add(
                DebtLedgerEntry(
                    party_type="EMPLOYEE",
                    party_id=employee.id,
                    entry_type="BANK_RECEIPT",
                    amount=-Decimal(str(amt)),
                    source_type="PAYMENT_ALLOCATION",
                    source_id=pa.id,
                    source_code=pa.code,
                    document_date=alloc_date,
                    note=f"Khách CK ({receipt.code}) gạch nợ NV {employee.code} ngày {item.settlement_date:%d/%m/%Y}",
                    created_by=created_by,
                    created_at=now,
                )
            )
            staged_employee_day_allocations[key] = staged_employee_day_allocations.get(key, 0.0) + amt

        elif item.order_id:
            order = db.scalar(
                select(DeliveryRequestOrder)
                .where(DeliveryRequestOrder.id == item.order_id)
                .with_for_update()
            )
            if not order:
                raise ValueError(f"Không tìm thấy đơn hàng ID {item.order_id}.")
            if not eligible_customer_codes:
                raise ValueError("Phiếu chuyển khoản chưa gắn cửa hàng/khách hàng để xác nhận đơn.")
            order_customer_code = (order.customer_code or "").strip().upper()
            if order_customer_code not in eligible_customer_codes:
                raise ValueError(
                    f"Đơn {order.order_number} không thuộc cửa hàng/khách hàng trên phiếu chuyển khoản."
                )

            existing_alloc = float(
                db.scalar(
                    select(func.coalesce(func.sum(PaymentAllocation.amount), 0))
                    .where(PaymentAllocation.order_id == order.id)
                ) or 0.0
            )
            order_amt = _net_order_amount(order)
            remaining_order_amt = max(0.0, order_amt - existing_alloc)
            if amt > remaining_order_amt + 0.01:
                raise ValueError(
                    f"Số tiền gạch ({amt:,.0f}đ) vượt quá số nợ còn lại của đơn {order.order_number} ({remaining_order_amt:,.0f}đ)."
                )

            pa = PaymentAllocation(
                code=_code("PA"),
                bank_receipt_id=receipt.id,
                order_id=order.id,
                employee_id=order.employee_id,
                store_id=receipt.store_id,
                amount=amt,
                allocation_date=alloc_date,
                note=item.note or f"Gạch nợ đơn {order.order_number}",
                created_by=created_by,
                created_at=now,
            )
            db.add(pa)
            db.flush()

            new_total_alloc = existing_alloc + amt
            if new_total_alloc >= order_amt - 0.01:
                order.payment_status = "PAID_BANK"
            else:
                order.payment_status = "PARTIAL_BANK"

            order.payment_method = "BANK"
            if not order.bank_ref:
                order.bank_ref = receipt.ref_number or receipt.code
            order.paid_at = now

            # Ledger debit reduction for Employee
            if order.employee_id:
                db.add(
                    DebtLedgerEntry(
                        party_type="EMPLOYEE",
                        party_id=order.employee_id,
                        entry_type="BANK_RECEIPT",
                        amount=-Decimal(str(amt)),
                        source_type="PAYMENT_ALLOCATION",
                        source_id=pa.id,
                        source_code=pa.code,
                        document_date=alloc_date,
                        note=f"Khách CK ({receipt.code}) gạch nợ đơn {order.order_number}"
                        + (f" ({receipt.description})" if receipt.description else ""),
                        created_by=created_by,
                        created_at=now,
                    )
                )

        elif item.employee_id is not None or item.settlement_date is not None:
                raise ValueError("Phân bổ theo nhân viên cần có cả nhân viên và ngày quyết toán, không gắn mã đơn.")

        elif item.store_id:
            if item.store_id != receipt.store_id:
                raise ValueError("Chỉ được phân bổ trực tiếp cho cửa hàng đã gắn với phiếu chuyển khoản.")
            store = db.scalar(
                select(Store).where(Store.id == item.store_id).with_for_update()
            )
            if not store:
                raise ValueError(f"Không tìm thấy Cửa hàng ID {item.store_id}.")
            from app.crud.debt_ledger import get_store_balance

            store_balance = max(0.0, get_store_balance(db, store.id))
            available = max(0.0, store_balance - staged_store_allocations.get(store.id, 0.0))
            if amt > available + 0.01:
                raise ValueError(
                    f"Số tiền phân bổ vượt công nợ còn lại của cửa hàng ({available:,.0f}đ)."
                )

            pa = PaymentAllocation(
                code=_code("PA"),
                bank_receipt_id=receipt.id,
                order_id=None,
                employee_id=None,
                store_id=item.store_id,
                amount=amt,
                allocation_date=alloc_date,
                note=item.note or f"Gạch giảm nợ Cửa hàng {store.code}",
                created_by=created_by,
                created_at=now,
            )
            db.add(pa)
            db.flush()

            # Ledger debit reduction for Store
            db.add(
                DebtLedgerEntry(
                    party_type="STORE",
                    party_id=item.store_id,
                    entry_type="BANK_RECEIPT",
                    amount=-Decimal(str(amt)),
                    source_type="PAYMENT_ALLOCATION",
                    source_id=pa.id,
                    source_code=pa.code,
                    document_date=alloc_date,
                    note=f"Thu chuyển khoản giảm nợ theo phiếu {receipt.code}",
                    created_by=created_by,
                    created_at=now,
                )
            )
            staged_store_allocations[store.id] = staged_store_allocations.get(store.id, 0.0) + amt

    # Recalculate receipt allocated & unallocated
    total_allocated = float(
        db.scalar(
            select(func.coalesce(func.sum(PaymentAllocation.amount), 0))
            .where(PaymentAllocation.bank_receipt_id == receipt.id)
        ) or 0.0
    )
    receipt_total = float(receipt.amount)
    unallocated = max(0.0, receipt_total - total_allocated)

    receipt.allocated_amount = total_allocated
    receipt.unallocated_amount = unallocated
    if unallocated <= 0.01:
        receipt.status = "FULLY_ALLOCATED"
    elif total_allocated > 0.01:
        receipt.status = "PARTIALLY_ALLOCATED"
    else:
        receipt.status = "UNALLOCATED"

    db.commit()
    db.refresh(receipt)
    return get_bank_receipt(db, receipt.id) or receipt


def cancel_allocation(
    db: Session,
    receipt_id: int,
    allocation_id: int,
) -> BankReceipt:
    receipt = db.scalar(
        select(BankReceipt).where(BankReceipt.id == receipt_id).with_for_update()
    )
    if not receipt:
        raise ValueError("Không tìm thấy phiếu chuyển khoản.")

    pa = db.scalar(
        select(PaymentAllocation).where(
            PaymentAllocation.id == allocation_id,
            PaymentAllocation.bank_receipt_id == receipt_id,
        )
    )
    if not pa:
        raise ValueError("Không tìm thấy bút toán phân bổ.")

    from app.core.timezone import vn_today
    from app.services.accounting_period_service import ensure_period_not_locked

    ensure_period_not_locked(
        db,
        pa.allocation_date or receipt.transaction_date or vn_today(),
        distributor_id=receipt.distributor_id,
        action_label=f"hủy phân bổ gạch nợ {pa.code}",
    )

    order_id = pa.order_id

    # 1. Delete associated DebtLedgerEntry
    ledger_entries = db.scalars(
        select(DebtLedgerEntry).where(
            DebtLedgerEntry.source_type == "PAYMENT_ALLOCATION",
            DebtLedgerEntry.source_id == pa.id,
        )
    ).all()
    for entry in ledger_entries:
        db.delete(entry)

    # 2. Delete the allocation
    db.delete(pa)
    db.flush()

    # 3. Re-evaluate order status
    if order_id:
        order = db.get(DeliveryRequestOrder, order_id)
        if order:
            remaining_alloc = float(
                db.scalar(
                    select(func.coalesce(func.sum(PaymentAllocation.amount), 0))
                    .where(PaymentAllocation.order_id == order.id)
                ) or 0.0
            )
            order_amt = _net_order_amount(order)
            if remaining_alloc <= 0.01:
                order.payment_status = "UNPAID"
                order.payment_method = None
                order.paid_at = None
            elif remaining_alloc >= order_amt - 0.01:
                order.payment_status = "PAID_BANK"
            else:
                order.payment_status = "PARTIAL_BANK"

    # 4. Recalculate receipt status
    total_allocated = float(
        db.scalar(
            select(func.coalesce(func.sum(PaymentAllocation.amount), 0))
            .where(PaymentAllocation.bank_receipt_id == receipt.id)
        ) or 0.0
    )
    receipt_total = float(receipt.amount)
    unallocated = max(0.0, receipt_total - total_allocated)
    receipt.allocated_amount = total_allocated
    receipt.unallocated_amount = unallocated
    if unallocated <= 0.01:
        receipt.status = "FULLY_ALLOCATED"
    elif total_allocated > 0.01:
        receipt.status = "PARTIALLY_ALLOCATED"
    else:
        receipt.status = "UNALLOCATED"

    db.commit()
    db.refresh(receipt)
    return get_bank_receipt(db, receipt.id) or receipt

from datetime import date, datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict


class PaymentAllocationItemCreate(BaseModel):
    order_id: Optional[int] = None
    employee_id: Optional[int] = None
    settlement_date: Optional[date] = None
    store_id: Optional[int] = None
    amount: float
    note: Optional[str] = None


class BankReceiptCreate(BaseModel):
    bank_name: Optional[str] = None
    account_number: Optional[str] = None
    ref_number: Optional[str] = None
    transaction_date: Optional[datetime] = None
    store_id: Optional[int] = None
    customer_id: Optional[int] = None
    amount: float
    description: Optional[str] = None


class BankReceiptAllocateRequest(BaseModel):
    allocations: List[PaymentAllocationItemCreate]


class PaymentAllocationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    bank_receipt_id: int
    order_id: Optional[int] = None
    order_number: Optional[str] = None
    employee_id: Optional[int] = None
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    store_id: Optional[int] = None
    settlement_date: Optional[date] = None
    amount: float
    allocation_date: datetime
    note: Optional[str] = None
    created_by: Optional[str] = None
    created_at: datetime


class BankReceiptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    bank_name: Optional[str] = None
    account_number: Optional[str] = None
    ref_number: Optional[str] = None
    transaction_date: datetime
    party_type: str
    store_id: Optional[int] = None
    store_code: Optional[str] = None
    store_name: Optional[str] = None
    customer_id: Optional[int] = None
    amount: float
    allocated_amount: float
    unallocated_amount: float
    status: str
    description: Optional[str] = None
    created_by: Optional[str] = None
    created_at: datetime
    allocations: List[PaymentAllocationOut] = []


class AllocatableOrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    delivery_request_id: int
    delivery_request_code: str
    order_date: Optional[date] = None
    order_number: str
    customer_code: Optional[str] = None
    customer_name: Optional[str] = None
    employee_id: Optional[int] = None
    employee_code: str
    employee_name: Optional[str] = None
    total_amount: float
    allocated_amount: float
    remaining_amount: float
    payment_status: str


class AllocatableEmployeeDayOut(BaseModel):
    employee_id: int
    employee_code: str
    employee_name: Optional[str] = None
    settlement_date: date
    allocated_amount: float
    paid_bank: float
    remaining_employee_debt: float


class AllocatableStoreDebtOut(BaseModel):
    store_id: int
    store_code: str
    store_name: str
    remaining_store_debt: float


class BankStatementPreviewRow(BaseModel):
    row_index: int
    transaction_date: Optional[datetime] = None
    raw_date: str
    ref_number: str
    amount: float
    balance: Optional[float] = None
    description: str
    status: str  # READY | DUPLICATE | INVALID
    error: Optional[str] = None
    suggested_store_id: Optional[int] = None
    suggested_store_code: Optional[str] = None
    suggested_store_name: Optional[str] = None
    match_reason: Optional[str] = None


class BankStatementPreviewOut(BaseModel):
    bank_name: str
    account_number: Optional[str] = None
    account_holder: Optional[str] = None
    period_text: Optional[str] = None
    total_rows: int
    ready_count: int
    duplicate_count: int
    invalid_count: int
    skipped_debit_count: int
    total_ready_amount: float
    rows: List[BankStatementPreviewRow]


class BankStatementCommitRow(BaseModel):
    transaction_date: datetime
    ref_number: str
    amount: float
    description: Optional[str] = None
    store_id: Optional[int] = None


class BankStatementCommitRequest(BaseModel):
    bank_name: str = "VietinBank"
    account_number: Optional[str] = None
    rows: List[BankStatementCommitRow]


class BankStatementCommitOut(BaseModel):
    created_count: int
    skipped_duplicate_count: int
    failed_count: int
    errors: List[str] = []
    created_receipts: List[BankReceiptOut] = []


class BankReceiptPageOut(BaseModel):
    items: List[BankReceiptOut]
    total: int
    page: int
    page_size: int
    total_pages: int

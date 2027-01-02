from datetime import date, datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field


class DeliveryOrderSourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    delivery_order_id: int
    order_number: str
    delivery_request_order_id: Optional[int] = None
    order_date: Optional[date] = None
    customer_code: Optional[str] = None
    customer_name: Optional[str] = None
    amount: float = 0.0
    total_qty: int = 0


class DeliveryOrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    delivery_order_id: int
    source_order_number: Optional[str] = None
    source_order_line_id: Optional[int] = None
    product_id: int
    sku: str
    product_name: str
    invoice_product_code: Optional[str] = None
    invoice_product_name: Optional[str] = None
    unit_name: Optional[str] = None
    boxes_per_carton: int = 1
    effective_boxes_per_carton: int = 1
    sale_qty: int = 0
    promo_qty: int = 0
    quantity: int
    unit_price: float = 0.0
    discount_amount: float = 0.0
    amount: float = 0.0


class DeliveryOrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    is_master: bool = False
    store_id: Optional[int] = None
    store_code: Optional[str] = None
    store_name: Optional[str] = None
    store_route: Optional[str] = None
    store_phone: Optional[str] = None
    customer_code: Optional[str] = None
    customer_name: Optional[str] = None
    customer_address: Optional[str] = None
    employee_id: Optional[int] = None
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    sales_employee_id: Optional[int] = None
    sales_employee_code: Optional[str] = None
    sales_employee_name: Optional[str] = None
    delivery_request_id: Optional[int] = None
    delivery_request_code: Optional[str] = None
    delivery_request_status: Optional[str] = None
    status: str
    variance_type: str = "NORMAL"
    approval_status: str = "APPROVED"
    offset_target_do_id: Optional[int] = None
    total_amount: float = 0.0
    total_qty: int = 0
    order_count: int = 1
    planned_date: Optional[date] = None
    delivered_at: Optional[datetime] = None
    pod_image_url: Optional[str] = None
    fail_reason: Optional[str] = None
    note: Optional[str] = None
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    suppliers: List[str] = Field(default_factory=list)
    partial_settled: bool = False
    settled_order_numbers: List[str] = Field(default_factory=list)
    sources: List[DeliveryOrderSourceOut] = Field(default_factory=list)
    items: List[DeliveryOrderItemOut] = Field(default_factory=list)


class PendingOrderForDOOut(BaseModel):
    order_number: str
    order_date: Optional[date] = None
    store_id: Optional[int] = None
    store_code: Optional[str] = None
    store_name: Optional[str] = None
    store_route: Optional[str] = None
    customer_code: Optional[str] = None
    customer_name: Optional[str] = None
    customer_address: Optional[str] = None
    total_qty: int = 0
    total_amount: float = 0.0
    line_count: int = 0
    already_exported: bool = False
    delivery_request_code: Optional[str] = None
    employee_code: Optional[str] = None


class UnregisteredDmsProductOut(BaseModel):
    product_code: str
    product_name: str
    supplier: Optional[str] = None
    unit: Optional[str] = None
    unit_price: float = 0.0
    order_count: int = 0
    total_qty: int = 0
    order_numbers: List[str] = Field(default_factory=list)
    latest_order_date: Optional[date] = None


class CreateDOFromOrdersRequest(BaseModel):
    order_numbers: List[str] = Field(min_length=1)
    auto_merge_by_store: bool = True
    planned_date: Optional[date] = None
    note: Optional[str] = Field(default=None, max_length=255)


class MergeDeliveryOrdersRequest(BaseModel):
    delivery_order_ids: List[int] = Field(min_length=2)
    employee_id: Optional[int] = None
    note: Optional[str] = Field(default=None, max_length=255)


class MergeSuggestionOrderOut(BaseModel):
    order_number: str
    order_date: Optional[date] = None
    total_qty: int = 0
    amount: float = 0.0


class MergeSuggestionItemOut(BaseModel):
    source_order_number: Optional[str] = None
    sku: str
    product_name: str
    invoice_product_code: Optional[str] = None
    invoice_product_name: Optional[str] = None
    unit_name: Optional[str] = None
    sale_qty: int = 0
    promo_qty: int = 0
    quantity: int
    unit_price: float = 0.0
    discount_amount: float = 0.0
    amount: float = 0.0


class MergeSuggestionDOOut(BaseModel):
    id: int
    code: str
    status: str
    order_count: int = 0
    total_qty: int = 0
    total_amount: float = 0.0
    planned_date: Optional[date] = None
    created_at: Optional[datetime] = None
    orders: List[MergeSuggestionOrderOut] = Field(default_factory=list)
    items: List[MergeSuggestionItemOut] = Field(default_factory=list)


class MergeSuggestionGroupOut(BaseModel):
    group_key: str
    merge_date: Optional[date] = None
    store_id: Optional[int] = None
    store_name: Optional[str] = None
    customer_code: Optional[str] = None
    customer_name: Optional[str] = None
    delivery_order_ids: List[int]
    delivery_order_codes: List[str]
    order_count: int
    total_qty: int
    total_amount: float
    delivery_orders: List[MergeSuggestionDOOut] = Field(default_factory=list)


class SplitDOItemInput(BaseModel):
    item_id: int = Field(gt=0)
    move_qty: int = Field(gt=0)


class SplitDeliveryOrderRequest(BaseModel):
    items: List[SplitDOItemInput] = Field(min_length=1)
    variance_type: str = Field(
        default="NORMAL",
        description="NORMAL (Tách giao thường) | NEGATIVE_HOLD (Tách Âm kho - Chờ giao)",
    )
    note: Optional[str] = Field(default=None, max_length=255)


class PositiveAdvanceItemInput(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0)
    unit_price: Optional[float] = Field(default=None, ge=0)


class CreatePositiveAdvanceDORequest(BaseModel):
    employee_id: int = Field(gt=0)
    store_id: Optional[int] = None
    customer_code: Optional[str] = Field(default=None, max_length=120)
    customer_name: Optional[str] = Field(default=None, max_length=255)
    customer_address: Optional[str] = Field(default=None, max_length=500)
    planned_date: Optional[date] = None
    note: Optional[str] = Field(default=None, max_length=255)
    auto_approve: bool = False
    items: List[PositiveAdvanceItemInput] = Field(min_length=1)


class ApproveVarianceDORequest(BaseModel):
    approve: bool = True
    note: Optional[str] = Field(default=None, max_length=255)


class ReleaseNegativeHoldRequest(BaseModel):
    store_id: Optional[int] = None
    customer_code: Optional[str] = Field(default=None, max_length=120)
    customer_name: Optional[str] = Field(default=None, max_length=255)
    customer_address: Optional[str] = Field(default=None, max_length=500)
    planned_date: Optional[date] = None
    note: Optional[str] = Field(default=None, max_length=255)


class OffsetPositiveDORequest(BaseModel):
    advance_do_id: int = Field(gt=0)
    note: Optional[str] = Field(default=None, max_length=255)


class ReportNegativeByOrderItemInput(BaseModel):
    item_id: int = Field(gt=0)
    negative_qty: int = Field(gt=0)


class ReportNegativeByOrderRequest(BaseModel):
    order_number: str = Field(min_length=1, max_length=120)
    items: List[ReportNegativeByOrderItemInput] = Field(min_length=1)
    sales_employee_id: Optional[int] = None
    note: Optional[str] = Field(default=None, max_length=255)


class OrderDOItemForNegativeOut(BaseModel):
    item_id: int
    delivery_order_id: int
    delivery_order_code: str
    delivery_order_status: str
    is_master: bool = False
    product_id: int
    sku: str
    product_name: str
    quantity: int
    unit_price: float = 0.0
    amount: float = 0.0


class StockVarianceSkuSummaryOut(BaseModel):
    product_id: int
    sku: str
    product_name: str
    negative_hold_qty: int = 0
    positive_advance_qty: int = 0
    net_variance_qty: int = 0  # dương (+) = Dương kho, âm (-) = Âm kho
    negative_hold_amount: float = 0.0
    positive_advance_amount: float = 0.0


class StockVarianceEmployeeSummaryOut(BaseModel):
    employee_id: Optional[int] = None
    employee_code: Optional[str] = None
    employee_name: str
    negative_hold_do_count: int = 0
    positive_advance_do_count: int = 0
    pending_approval_count: int = 0
    negative_hold_qty: int = 0
    positive_advance_qty: int = 0
    net_variance_qty: int = 0
    negative_hold_amount: float = 0.0
    positive_advance_amount: float = 0.0
    skus: List[StockVarianceSkuSummaryOut] = Field(default_factory=list)


class StockVarianceSummaryOut(BaseModel):
    total_negative_hold_dos: int = 0
    total_positive_advance_dos: int = 0
    total_pending_approval_dos: int = 0
    total_negative_hold_qty: int = 0
    total_positive_advance_qty: int = 0
    total_negative_hold_amount: float = 0.0
    total_positive_advance_amount: float = 0.0
    employees: List[StockVarianceEmployeeSummaryOut] = Field(default_factory=list)


class DispatchDOsToRequestPayload(BaseModel):
    delivery_order_ids: List[int] = Field(min_length=1)
    warehouse_id: int = Field(gt=0)
    employee_id: Optional[int] = Field(default=None, gt=0)
    vehicle_id: Optional[int] = None
    driver_id: Optional[int] = None
    route_code: Optional[str] = Field(default=None, max_length=60)
    note: Optional[str] = Field(default=None, max_length=255)
    submit_to_warehouse: bool = True


class DispatchDOsResultOut(BaseModel):
    delivery_request_id: int
    delivery_request_code: str
    delivery_request_status: str = "DRAFT"
    submitted_to_warehouse: bool = False
    assigned_do_count: int
    total_qty: int
    total_amount: float


class DispatchPreviewRequest(BaseModel):
    delivery_order_ids: List[int] = Field(min_length=1)
    warehouse_id: int = Field(gt=0)
    employee_id: Optional[int] = None


class DispatchPreviewPickOut(BaseModel):
    lot_id: Optional[int] = None
    location_code: Optional[str] = None
    lot_number: Optional[str] = None
    expiry_date: Optional[datetime] = None
    quantity: int = 0
    cartons: int = 0
    loose_boxes: int = 0
    allocation_strategy: str = "DETERMINISTIC_STOCK"


class DispatchPreviewItemOut(BaseModel):
    product_id: int
    invoice_product_id: Optional[int] = None
    sku: str
    product_name: str
    unit_name: Optional[str] = None
    mapped_to_invoice_product: bool = False
    source_dms_skus: List[str] = Field(default_factory=list)
    boxes_per_carton: int = 1
    quantity: int
    cartons: int = 0
    loose_boxes: int = 0
    available_quantity: int = 0
    planned_quantity: int = 0
    shortage_quantity: int = 0
    picks: List[DispatchPreviewPickOut] = Field(default_factory=list)


class DispatchEmployeeDebtPreviewOut(BaseModel):
    employee_id: int
    employee_code: str
    employee_name: str
    current_debt: float = 0.0
    pending_delivery_debt: float = 0.0
    trip_amount: float = 0.0
    projected_debt: float = 0.0
    debt_limit: float = 500000000.0
    is_over_limit: bool = False


class DispatchPreviewOut(BaseModel):
    warehouse_id: int
    total_dos: int = 0
    total_orders: int = 0
    total_qty: int = 0
    total_amount: float = 0.0
    items: List[DispatchPreviewItemOut] = Field(default_factory=list)
    employee_debt: Optional[DispatchEmployeeDebtPreviewOut] = None
    can_submit: bool = False
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class UpdateDOStatusRequest(BaseModel):
    status: str = Field(description="DRAFT | ASSIGNED | IN_TRANSIT | DELIVERED | PARTIAL_DELIVERED | FAILED | CANCELLED")
    fail_reason: Optional[str] = Field(default=None, max_length=255)
    pod_image_url: Optional[str] = Field(default=None, max_length=500)
    note: Optional[str] = Field(default=None, max_length=255)


class BulkCancelDraftDOsRequest(BaseModel):
    delivery_order_ids: Optional[List[int]] = None
    before_date: Optional[date] = None
    reason: Optional[str] = Field(default=None, max_length=255)


class BulkAssignEmployeeRequest(BaseModel):
    delivery_order_ids: List[int] = Field(min_length=1)
    employee_id: Optional[int] = None  # None = gỡ NVGH

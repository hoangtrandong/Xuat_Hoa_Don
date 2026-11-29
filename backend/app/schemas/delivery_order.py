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
    product_id: int
    sku: str
    product_name: str
    boxes_per_carton: int = 1
    quantity: int
    unit_price: float = 0.0
    amount: float = 0.0


class DeliveryOrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    is_master: bool = False
    store_id: Optional[int] = None
    store_code: Optional[str] = None
    store_name: Optional[str] = None
    customer_code: Optional[str] = None
    customer_name: Optional[str] = None
    customer_address: Optional[str] = None
    employee_id: Optional[int] = None
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    delivery_request_id: Optional[int] = None
    delivery_request_code: Optional[str] = None
    status: str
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
    sources: List[DeliveryOrderSourceOut] = Field(default_factory=list)
    items: List[DeliveryOrderItemOut] = Field(default_factory=list)


class PendingOrderForDOOut(BaseModel):
    order_number: str
    order_date: Optional[date] = None
    store_id: Optional[int] = None
    store_code: Optional[str] = None
    store_name: Optional[str] = None
    customer_code: Optional[str] = None
    customer_name: Optional[str] = None
    customer_address: Optional[str] = None
    total_qty: int = 0
    total_amount: float = 0.0
    line_count: int = 0
    already_exported: bool = False
    delivery_request_code: Optional[str] = None
    employee_code: Optional[str] = None


class CreateDOFromOrdersRequest(BaseModel):
    order_numbers: List[str] = Field(min_length=1)
    auto_merge_by_store: bool = True
    planned_date: Optional[date] = None
    note: Optional[str] = Field(default=None, max_length=255)


class MergeDeliveryOrdersRequest(BaseModel):
    delivery_order_ids: List[int] = Field(min_length=2)
    employee_id: Optional[int] = None
    note: Optional[str] = Field(default=None, max_length=255)


class MergeSuggestionGroupOut(BaseModel):
    group_key: str
    store_id: Optional[int] = None
    store_name: Optional[str] = None
    customer_code: Optional[str] = None
    customer_name: Optional[str] = None
    delivery_order_ids: List[int]
    delivery_order_codes: List[str]
    order_count: int
    total_qty: int
    total_amount: float


class SplitDOItemInput(BaseModel):
    item_id: int = Field(gt=0)
    move_qty: int = Field(gt=0)


class SplitDeliveryOrderRequest(BaseModel):
    items: List[SplitDOItemInput] = Field(min_length=1)
    note: Optional[str] = Field(default=None, max_length=255)


class DispatchDOsToRequestPayload(BaseModel):
    delivery_order_ids: List[int] = Field(min_length=1)
    warehouse_id: int = Field(gt=0)
    employee_id: int = Field(gt=0)
    vehicle_id: Optional[int] = None
    driver_id: Optional[int] = None
    route_code: Optional[str] = Field(default=None, max_length=60)
    note: Optional[str] = Field(default=None, max_length=255)


class DispatchDOsResultOut(BaseModel):
    delivery_request_id: int
    delivery_request_code: str
    assigned_do_count: int
    total_qty: int
    total_amount: float


class UpdateDOStatusRequest(BaseModel):
    status: str = Field(description="DRAFT | ASSIGNED | IN_TRANSIT | DELIVERED | PARTIAL_DELIVERED | FAILED | CANCELLED")
    fail_reason: Optional[str] = Field(default=None, max_length=255)
    pod_image_url: Optional[str] = Field(default=None, max_length=500)
    note: Optional[str] = Field(default=None, max_length=255)

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field


class DmsNonInvoiceProductItem(BaseModel):
    id: int
    distributor_id: Optional[int] = None
    product_code: str
    product_name: str = ""
    supplier: str = ""
    reason: Optional[str] = None
    status: str = "active"
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class DmsNonInvoiceProductCreate(BaseModel):
    distributor_id: Optional[int] = None
    product_code: str = Field(..., min_length=1, max_length=60)
    product_name: str = Field(default="", max_length=255)
    supplier: str = Field(default="", max_length=120)
    reason: Optional[str] = Field(default=None, max_length=300)
    status: str = Field(default="active", max_length=20)


class DmsNonInvoiceProductUpdate(BaseModel):
    product_code: Optional[str] = Field(default=None, min_length=1, max_length=60)
    product_name: Optional[str] = Field(default=None, max_length=255)
    supplier: Optional[str] = Field(default=None, max_length=120)
    reason: Optional[str] = Field(default=None, max_length=300)
    status: Optional[str] = Field(default=None, max_length=20)


class DmsNonInvoiceProductBulkDelete(BaseModel):
    ids: List[int] = Field(..., min_length=1)


class DmsNonInvoiceProductBulkAddItem(BaseModel):
    product_code: str = Field(..., min_length=1, max_length=60)
    product_name: str = Field(default="", max_length=255)
    supplier: str = Field(default="", max_length=120)
    reason: Optional[str] = Field(default=None, max_length=300)


class DmsNonInvoiceProductBulkAdd(BaseModel):
    distributor_id: Optional[int] = None
    items: List[DmsNonInvoiceProductBulkAddItem] = Field(..., min_length=1)


class DmsOrderProductCandidate(BaseModel):
    product_code: str
    product_name: str = ""
    supplier: str = ""
    order_count: int = 0
    already_excluded: bool = False

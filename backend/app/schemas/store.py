from datetime import datetime
from pydantic import BaseModel, ConfigDict
from typing import Optional


class StoreBase(BaseModel):
    distributor_id: Optional[int] = None
    code: str
    name: str
    phone: Optional[str] = None
    owner_name: Optional[str] = None
    address: Optional[str] = None
    district: Optional[str] = None
    city: Optional[str] = None
    route: Optional[str] = None
    status: str = "active"


class StoreCreate(StoreBase):
    pass


class StoreUpdate(BaseModel):
    distributor_id: Optional[int] = None
    name: Optional[str] = None
    phone: Optional[str] = None
    owner_name: Optional[str] = None
    address: Optional[str] = None
    district: Optional[str] = None
    city: Optional[str] = None
    route: Optional[str] = None
    status: Optional[str] = None


class Store(StoreBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    distributor_code: Optional[str] = None
    distributor_name: Optional[str] = None
    customer_count: int = 0
    created_at: datetime

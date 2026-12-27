from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RoleResponse(BaseModel):
    id: int
    name: str
    display_name: Optional[str] = None
    description: Optional[str] = None
    distributor_id: Optional[int] = None
    is_system: bool = False

    model_config = ConfigDict(from_attributes=True)


class RoleDetailResponse(RoleResponse):
    permissions: List[str] = Field(default_factory=list)
    member_count: int = 0
    member_ids: List[int] = Field(default_factory=list)


class RoleCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=255)
    permission_codes: List[str] = Field(default_factory=list)
    clone_from_role_id: Optional[int] = None


class RoleUpdateIn(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    description: Optional[str] = Field(default=None, max_length=255)
    permission_codes: Optional[List[str]] = None


class RoleMembersUpdateIn(BaseModel):
    user_ids: List[int] = Field(default_factory=list)


class UserCreate(BaseModel):
    username: Optional[str] = Field(default=None, max_length=50)
    email: str = Field(min_length=3, max_length=120)
    full_name: str = Field(min_length=1, max_length=120)
    password: str
    role_ids: List[int] = Field(default_factory=list)
    employee_id: Optional[int] = None
    distributor_id: Optional[int] = None

    @field_validator("password")
    @classmethod
    def _password_strength(cls, value: str) -> str:
        if len(value) < 6:
            raise ValueError("Mật khẩu phải có tối thiểu 6 ký tự.")
        return value


class UserUpdate(BaseModel):
    is_active: Optional[bool] = None
    role_ids: Optional[List[int]] = None
    full_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    employee_id: Optional[int] = None
    distributor_id: Optional[int] = None
    password: Optional[str] = None


class UserResponse(BaseModel):
    id: int
    username: str
    email: str
    full_name: str
    is_active: bool
    employee_id: Optional[int]
    employee_code: Optional[str] = None
    employee_name: Optional[str] = None
    distributor_id: Optional[int] = None
    distributor_code: Optional[str] = None
    distributor_name: Optional[str] = None
    distributor_tax_code: Optional[str] = None
    created_at: datetime
    roles: List[RoleResponse]

    model_config = ConfigDict(from_attributes=True)

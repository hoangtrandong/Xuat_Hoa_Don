import asyncio
from collections import defaultdict
from datetime import date, datetime, timedelta
from io import BytesIO
from typing import Any
import httpx
import zipfile
from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Response, UploadFile
from fastapi.responses import StreamingResponse
from app.core.idempotency import check_idempotency, store_idempotency
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.job_queue import job_manager

from app.core.auth import (
    ensure_entity_in_distributor_scope,
    get_current_user,
    hash_password,
    is_super_admin_user,
    require_sod_permission,
    resolve_distributor_scope,
)
from app.core.database import SessionLocal, get_db
from app.models.multi_tenant_invoice import (
    Distributor,
    DistributorInvoiceConfig,
    DistributorSupplierConfig,
    IssuedInvoice,
    IssuedInvoiceItem,
    ManualInvoiceRequest,
    ManualInvoiceRequestItem,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    TaxAuthorityCredential,
)
from app.services.gdt_purchase_invoice_service import (
    authenticate_gdt_taxpayer,
    compute_purchase_goods_summary,
    fetch_gdt_captcha,
    interactive_gdt_login_and_capture_token,
    normalize_bearer_token,
    sync_gdt_purchase_invoices,
)
from app.models.user import Role, User
from app.models.vinamilk import VinamilkOrderSnapshot
from app.services.einvoice_gateway import (
    InvoiceFormEngine,
    MockEInvoiceBlockedError,
    get_einvoice_provider,
)
from app.services.intrust_einvoice_client import (
    IntrustEInvoiceClient,
    IntrustEInvoiceError,
    map_intrust_status_to_internal,
)
from app.services.supplier_connectors import (
    DynamicFieldMapper,
    RestApiSupplierConnector,
    SUPPLIER_FIELD_MAPPING_PRESETS,
    parse_curl_command,
    parse_excel_with_dynamic_mapping,
    persist_canonical_orders_to_snapshots,
)
from app.services.supplier_secrets import decrypt_supplier_secret, encrypt_supplier_secret

router = APIRouter(prefix="/einvoice", tags=["Multi-Tenant & E-Invoice Gateway"])


class DistributorCreateRequest(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=200)
    tax_code: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    representative_name: str | None = None
    company_allocation_mode: str = "BY_CUSTOMER"  # BY_CUSTOMER | BY_PRODUCT | HYBRID_CUSTOMER_FIRST | HYBRID_PRODUCT_FIRST
    invoice_source_mode: str = "DMS_ORDER"  # DMS_ORDER | ACTUAL_DELIVERY
    status: str = "active"
    login_username: str | None = None
    login_password: str | None = None


def _ensure_distributor_account(
    db: Session,
    dist: Distributor,
    login_username: str | None = None,
    login_password: str | None = None,
) -> User | None:
    """Tạo hoặc cập nhật tài khoản đăng nhập quản lý riêng cho một Nhà phân phối (NPP)."""
    existing_user = db.scalar(
        select(User).where(User.distributor_id == dist.id).order_by(User.id)
    )
    default_username = (
        (login_username or "").strip().lower()
        or dist.code.strip().lower().replace("-", "_")
    )
    if existing_user is None:
        # Nếu chưa có user gắn với NPP này, kiểm tra trùng username
        by_name = db.scalar(select(User).where(func.lower(User.username) == default_username))
        if by_name is not None and by_name.distributor_id is None and by_name.username.lower() != "admin":
            existing_user = by_name
            existing_user.distributor_id = dist.id
        elif by_name is not None:
            default_username = f"{default_username}_{dist.id}"

    admin_role = db.scalar(select(Role).where(Role.name == "admin"))
    roles = [admin_role] if admin_role else []

    if existing_user is None:
        raw_pass = (login_password or "").strip() or "123456"
        if len(raw_pass) < 6:
            raise HTTPException(status_code=400, detail="Mật khẩu đăng nhập NPP phải có tối thiểu 6 ký tự.")
        email_candidate = (dist.email or "").strip() or f"{default_username}@npp.dms.local"
        if db.scalar(select(User.id).where(func.lower(User.email) == email_candidate.lower())):
            email_candidate = f"{default_username}.{dist.id}@npp.dms.local"
        new_user = User(
            username=default_username,
            email=email_candidate,
            full_name=f"Quản trị {dist.name}",
            hashed_password=hash_password(raw_pass),
            is_active=True,
            must_change_password=False,
            distributor_id=dist.id,
            roles=roles,
        )
        db.add(new_user)
        db.flush()
        return new_user
    else:
        if login_username and login_username.strip():
            new_uname = login_username.strip()
            conflict = db.scalar(
                select(User).where(
                    func.lower(User.username) == new_uname.lower(),
                    User.id != existing_user.id,
                )
            )
            if conflict is not None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Tên đăng nhập '{new_uname}' đã được sử dụng.",
                )
            existing_user.username = new_uname
        if login_password and login_password.strip():
            raw_pass = login_password.strip()
            if len(raw_pass) < 6:
                raise HTTPException(status_code=400, detail="Mật khẩu đăng nhập NPP phải có tối thiểu 6 ký tự.")
            existing_user.hashed_password = hash_password(raw_pass)
            existing_user.must_change_password = False
            existing_user.failed_login_attempts = 0
            existing_user.locked_until = None
        existing_user.full_name = f"Quản trị {dist.name}"
        if not existing_user.roles and roles:
            existing_user.roles = roles
        db.add(existing_user)
        db.flush()
        return existing_user


class SupplierConfigUpsertRequest(BaseModel):
    distributor_id: int
    supplier_code: str = Field(min_length=1, max_length=50)
    supplier_name: str = Field(min_length=1, max_length=200)
    connector_type: str = "REST_API"
    api_endpoint_url: str | None = None
    auth_type: str = "BEARER_TOKEN"
    username: str | None = None
    encrypted_secret: str | None = None
    session_cookie: str | None = None
    field_mapping: dict[str, Any] = Field(default_factory=dict)
    request_config: dict[str, Any] = Field(default_factory=dict)
    status: str = "active"


class InvoiceConfigUpsertRequest(BaseModel):
    distributor_id: int
    config_name: str = "Cấu hình HĐĐT mặc định"
    provider: str = "MISA"
    api_url: str | None = None
    app_id: str | None = None
    username: str | None = None
    encrypted_secret: str | None = None
    invoice_template_code: str = "1/001"
    invoice_series: str = "1C26TDD"
    default_vat_rate: float = 8.0
    combine_orders: bool = False
    promo_handling: str = "ZERO_PRICE"
    discount_display: str = "BY_LINE"
    product_code_source: str = "SUPPLIER_SKU"
    default_payment_method: str = "TM/CK"
    seller_bank_account: str | None = None
    seller_bank_name: str | None = None
    form_layout_config: dict[str, Any] = Field(default_factory=dict)
    auto_sign: bool = False
    is_default: bool = True
    status: str = "active"


class SupplierTestConnectionRequest(BaseModel):
    connector_type: str = "REST_API"
    api_endpoint_url: str | None = None
    auth_type: str = "BEARER_TOKEN"
    username: str | None = None
    encrypted_secret: str | None = None
    session_cookie: str | None = None
    supplier_code: str | None = None
    request_config: dict[str, Any] | None = None
    supplier_config_id: int | None = None


class SyncSupplierOrdersRequest(BaseModel):
    from_date: date | None = None
    to_date: date | None = None
    custom_raw_rows: list[dict[str, Any]] | None = None


class SupplierCurlSyncRequest(BaseModel):
    curl_command: str = Field(min_length=10)
    save_config: bool = True
    from_date: date | None = None
    to_date: date | None = None


class CurlParseRequest(BaseModel):
    curl_command: str = Field(min_length=10)


class InvoicePreviewRequest(BaseModel):
    distributor_id: int
    invoice_config_id: int | None = None
    order_numbers: list[str] = Field(min_length=1)
    buyer_override: dict[str, Any] | None = None


class InvoiceIssueRequest(BaseModel):
    distributor_id: int
    invoice_config_id: int | None = None
    order_numbers: list[str] = Field(min_length=1)
    publish_immediately: bool = True
    buyer_override: dict[str, Any] | None = None


_DEFAULT_DISTRIBUTORS_CHECKED = False


def _ensure_default_distributors_seeded(db: Session) -> None:
    """Khởi tạo sẵn dữ liệu mẫu chuẩn cho Nhà phân phối, Nguồn đơn NCC và Cấu hình HĐĐT nếu bảng đang trống."""
    global _DEFAULT_DISTRIBUTORS_CHECKED
    if _DEFAULT_DISTRIBUTORS_CHECKED:
        return
    count = db.scalar(select(func.count(Distributor.id))) or 0
    if count == 0:
        npp1 = Distributor(
            code="NPP-DONGDO",
            name="Công ty TNHH Phân Phối Đông Đô (NPP Mặc định)",
            tax_code="0108899123",
            phone="0903 111 222",
            email="ketoan@dongdodist.vn",
            address="Số 168 Đường Láng, Quận Đống Đa, TP. Hà Nội",
            representative_name="Hoàng Trần Đông",
            status="active",
        )
        npp2 = Distributor(
            code="NPP-NAMVIET",
            name="Công ty Cổ phần Thương mại & Tiếp vận Nam Việt",
            tax_code="0315566789",
            phone="0918 333 444",
            email="einvoice@namvietfmcg.vn",
            address="245 Điện Biên Phủ, Quận Bình Thạnh, TP. Hồ Chí Minh",
            representative_name="Nguyễn Minh Quân",
            status="active",
        )
        db.add_all([npp1, npp2])
        db.flush()

        # Seed cấu hình nguồn đơn hàng NCC cho NPP 1 (Vinamilk + Masan + Unilever + KiotViet)
        for sup_code in ("VINAMILK", "MASAN", "UNILEVER", "KIOTVIET"):
            preset = SUPPLIER_FIELD_MAPPING_PRESETS[sup_code]
            db.add(
                DistributorSupplierConfig(
                    distributor_id=npp1.id,
                    supplier_code=sup_code,
                    supplier_name=preset["supplier_name"],
                    connector_type=preset["connector_type"],
                    api_endpoint_url=preset["api_endpoint_url"],
                    auth_type=preset["auth_type"],
                    username="ctyquyanhna/0972926456" if sup_code == "KIOTVIET" else f"dongdo_{sup_code.lower()}",
                    field_mapping=preset["field_mapping"],
                    request_config={"root_data_path": "Data" if sup_code == "KIOTVIET" else "data", "live_http": sup_code == "KIOTVIET"},
                    status="active",
                )
            )

        # Seed cấu hình nguồn đơn hàng NCC cho NPP 2 (Masan + Nestlé)
        for sup_code in ("MASAN", "NESTLE"):
            preset = SUPPLIER_FIELD_MAPPING_PRESETS[sup_code]
            db.add(
                DistributorSupplierConfig(
                    distributor_id=npp2.id,
                    supplier_code=sup_code,
                    supplier_name=preset["supplier_name"],
                    connector_type=preset["connector_type"],
                    api_endpoint_url=preset["api_endpoint_url"],
                    auth_type=preset["auth_type"],
                    username=f"namviet_{sup_code.lower()}",
                    field_mapping=preset["field_mapping"],
                    request_config={"root_data_path": "orders", "live_http": False},
                    status="active",
                )
            )

        # Seed cấu hình Form & Nhà cung cấp HĐĐT khác nhau cho từng NPP
        db.add_all(
            [
                DistributorInvoiceConfig(
                    distributor_id=npp1.id,
                    config_name="MISA meInvoice - Xuất lẻ từng đơn (Hàng KM giá 0đ)",
                    provider="MISA",
                    api_url="https://api.meinvoice.vn/api/v2/itg/invoicepublishing",
                    app_id="MISA-DONGDO-01",
                    username="ketoan@dongdodist.vn",
                    invoice_template_code="1/001",
                    invoice_series="1C26TDD",
                    default_vat_rate=8.0,
                    combine_orders=False,
                    promo_handling="ZERO_PRICE",
                    discount_display="BY_LINE",
                    product_code_source="SUPPLIER_SKU",
                    default_payment_method="TM/CK",
                    seller_bank_account="19036889999012",
                    seller_bank_name="Techcombank - CN Đống Đa",
                    form_layout_config={
                        "header_title": "HÓA ĐƠN GIÁ TRỊ GIA TĂNG (MẪU MISA MEINVOICE)",
                        "theme_color": "#0284c7",
                        "show_order_ref": True,
                        "footer_note": "Hóa đơn điện tử được khởi tạo từ phần mềm MISA meInvoice.",
                    },
                    auto_sign=True,
                    is_default=True,
                    status="active",
                ),
                DistributorInvoiceConfig(
                    distributor_id=npp1.id,
                    config_name="Viettel S-Invoice - Gộp đơn theo KH (Mã NPP nội bộ)",
                    provider="VIETTEL",
                    api_url="https://api-sinvoice.viettel.vn/services/einvoiceapplication/api/InvoiceAPI",
                    app_id="VT-SINVOICE-DD",
                    username="0108899123",
                    invoice_template_code="1/002",
                    invoice_series="1C26TAA",
                    default_vat_rate=8.0,
                    combine_orders=True,
                    promo_handling="DISCOUNT_LINE",
                    discount_display="TOTAL_BOTTOM",
                    product_code_source="DISTRIBUTOR_SKU",
                    default_payment_method="CK",
                    seller_bank_account="112000998877",
                    seller_bank_name="VietinBank - CN Hà Nội",
                    form_layout_config={
                        "header_title": "HÓA ĐƠN GTGT KIÊM PHIẾU XUẤT KHO (VIETTEL S-INVOICE)",
                        "theme_color": "#dc2626",
                        "show_order_ref": True,
                        "footer_note": "Tra cứu HĐĐT tại hệ thống S-Invoice của Tập đoàn Viettel.",
                    },
                    auto_sign=False,
                    is_default=False,
                    status="active",
                ),
                DistributorInvoiceConfig(
                    distributor_id=npp2.id,
                    config_name="VNPT e-Invoice - Gộp đơn & Ghi chú hàng KM",
                    provider="VNPT",
                    api_url="https://namvietfmcg-tt78.vnpt-invoice.com.vn/PublishService.asmx",
                    app_id="VNPT-NV-78",
                    username="namviet_admin",
                    invoice_template_code="1/001",
                    invoice_series="1C26MNV",
                    default_vat_rate=10.0,
                    combine_orders=True,
                    promo_handling="NOTE_ONLY",
                    discount_display="BY_LINE",
                    product_code_source="SUPPLIER_SKU",
                    default_payment_method="TM/CK",
                    seller_bank_account="0071001234567",
                    seller_bank_name="Vietcombank - CN TP.HCM",
                    form_layout_config={
                        "header_title": "HÓA ĐƠN GIÁ TRỊ GIA TĂNG (VNPT INVOICE)",
                        "theme_color": "#2563eb",
                        "show_order_ref": True,
                        "footer_note": "Đơn vị cung cấp giải pháp HĐĐT: Tập đoàn Bưu chính Viễn thông Việt Nam (VNPT).",
                    },
                    auto_sign=True,
                    is_default=True,
                    status="active",
                ),
            ]
        )
        db.commit()

    # Tự động cập nhật nếu có config KiotViet đang chứa URL cũ public.kiotapi.com
    old_kv_cfgs = db.scalars(
        select(DistributorSupplierConfig).where(
            DistributorSupplierConfig.supplier_code == "KIOTVIET",
            DistributorSupplierConfig.api_endpoint_url.ilike("%public.kiotapi.com%"),
        )
    ).all()
    if old_kv_cfgs:
        for old_cfg in old_kv_cfgs:
            old_cfg.api_endpoint_url = "https://api-man1.kiotviet.vn/api/invoices?format=json&$top=15"
            db.add(old_cfg)
        db.commit()

    # Không tự động tái tạo NPP-MAIGOLD hoặc tài khoản User sau khi Quản trị viên đã chủ động xóa.
    changed_legacy_secrets = False
    for supplier_cfg in db.scalars(select(DistributorSupplierConfig)).all():
        encrypted_secret = encrypt_supplier_secret(supplier_cfg.encrypted_secret)
        encrypted_cookie = encrypt_supplier_secret(supplier_cfg.session_cookie)
        if encrypted_secret != supplier_cfg.encrypted_secret:
            supplier_cfg.encrypted_secret = encrypted_secret
            changed_legacy_secrets = True
        if encrypted_cookie != supplier_cfg.session_cookie:
            supplier_cfg.session_cookie = encrypted_cookie
            changed_legacy_secrets = True
    for invoice_cfg in db.scalars(select(DistributorInvoiceConfig)).all():
        encrypted_secret = encrypt_supplier_secret(invoice_cfg.encrypted_secret)
        if encrypted_secret != invoice_cfg.encrypted_secret:
            invoice_cfg.encrypted_secret = encrypted_secret
            changed_legacy_secrets = True
    if changed_legacy_secrets:
        db.commit()
    _DEFAULT_DISTRIBUTORS_CHECKED = True


def _enforce_user_distributor_scope(
    current_user: User | None,
    requested_distributor_id: int | None,
) -> int | None:
    """Nếu người dùng thuộc 1 NPP cố định, khóa cứng mọi truy vấn/thao tác vào NPP đó."""
    if current_user is not None and current_user.distributor_id is not None:
        return current_user.distributor_id
    return requested_distributor_id


def _ensure_user_can_access_supplier_config(
    current_user: User,
    distributor_id: int,
) -> None:
    if is_super_admin_user(current_user):
        return
    if current_user.distributor_id is None or current_user.distributor_id != distributor_id:
        raise HTTPException(
            status_code=403,
            detail="Bạn chỉ được phép truy cập cấu hình nhà cung cấp của Nhà phân phối mình.",
        )


@router.get("/supplier-presets")
def get_supplier_presets() -> dict[str, Any]:
    return SUPPLIER_FIELD_MAPPING_PRESETS


@router.get("/distributors")
def list_distributors(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    _ensure_default_distributors_seeded(db)
    stmt = select(Distributor).order_by(Distributor.id)
    if current_user.distributor_id is not None:
        stmt = stmt.where(Distributor.id == current_user.distributor_id)
    distributors = db.scalars(stmt).all()
    dist_ids = [d.id for d in distributors]

    supplier_counts: dict[int, int] = {}
    invoice_cfg_counts: dict[int, int] = {}
    issued_inv_counts: dict[int, int] = {}
    user_by_dist: dict[int, User] = {}

    if dist_ids:
        for did, cnt in db.execute(
            select(DistributorSupplierConfig.distributor_id, func.count(DistributorSupplierConfig.id))
            .where(DistributorSupplierConfig.distributor_id.in_(dist_ids))
            .group_by(DistributorSupplierConfig.distributor_id)
        ).all():
            supplier_counts[int(did)] = int(cnt)

        for did, cnt in db.execute(
            select(DistributorInvoiceConfig.distributor_id, func.count(DistributorInvoiceConfig.id))
            .where(DistributorInvoiceConfig.distributor_id.in_(dist_ids))
            .group_by(DistributorInvoiceConfig.distributor_id)
        ).all():
            invoice_cfg_counts[int(did)] = int(cnt)

        for did, cnt in db.execute(
            select(IssuedInvoice.distributor_id, func.count(IssuedInvoice.id))
            .where(IssuedInvoice.distributor_id.in_(dist_ids))
            .group_by(IssuedInvoice.distributor_id)
        ).all():
            issued_inv_counts[int(did)] = int(cnt)

        dist_users = db.scalars(
            select(User)
            .where(User.distributor_id.in_(dist_ids))
            .order_by(User.id)
        ).all()
        for u in dist_users:
            if u.distributor_id and u.distributor_id not in user_by_dist:
                user_by_dist[u.distributor_id] = u

    return [
        {
            "id": d.id,
            "code": d.code,
            "name": d.name,
            "tax_code": d.tax_code or "",
            "phone": d.phone or "",
            "email": d.email or "",
            "address": d.address or "",
            "representative_name": d.representative_name or "",
            "company_allocation_mode": d.company_allocation_mode or "BY_CUSTOMER",
            "invoice_source_mode": (getattr(d, "invoice_source_mode", None) or "DMS_ORDER").upper(),
            "status": d.status,
            "login_username": user_by_dist[d.id].username if d.id in user_by_dist else d.code.lower().replace("-", "_"),
            "supplier_config_count": supplier_counts.get(d.id, 0),
            "invoice_config_count": invoice_cfg_counts.get(d.id, 0),
            "issued_invoice_count": issued_inv_counts.get(d.id, 0),
            "created_at": d.created_at.isoformat() if d.created_at else None,
        }
        for d in distributors
    ]


@router.post("/distributors")
def create_distributor(
    payload: DistributorCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    if not is_super_admin_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Quản trị hệ thống mới có quyền thêm Nhà phân phối mới.",
        )
    code = payload.code.strip().upper()
    existing = db.scalar(select(Distributor).where(func.upper(Distributor.code) == code))
    if existing is not None:
        raise HTTPException(status_code=400, detail=f"Mã Nhà phân phối {code} đã tồn tại.")

    dist = Distributor(
        code=code,
        name=payload.name.strip(),
        tax_code=(payload.tax_code or "").strip() or None,
        phone=(payload.phone or "").strip() or None,
        email=(payload.email or "").strip() or None,
        address=(payload.address or "").strip() or None,
        representative_name=(payload.representative_name or "").strip() or None,
        company_allocation_mode=(payload.company_allocation_mode or "BY_CUSTOMER").strip().upper(),
        invoice_source_mode=(
            "ACTUAL_DELIVERY"
            if (payload.invoice_source_mode or "").strip().upper() == "ACTUAL_DELIVERY"
            else "DMS_ORDER"
        ),
        status=payload.status or "active",
    )
    db.add(dist)
    db.flush()

    dist_user = _ensure_distributor_account(
        db,
        dist,
        login_username=payload.login_username,
        login_password=payload.login_password,
    )

    # Khởi tạo mặc định 1 cấu hình nguồn Vinamilk và 1 cấu hình HĐĐT cho NPP mới
    vnm_preset = SUPPLIER_FIELD_MAPPING_PRESETS["VINAMILK"]
    db.add(
        DistributorSupplierConfig(
            distributor_id=dist.id,
            supplier_code="VINAMILK",
            supplier_name=vnm_preset["supplier_name"],
            connector_type=vnm_preset["connector_type"],
            api_endpoint_url=vnm_preset["api_endpoint_url"],
            auth_type=vnm_preset["auth_type"],
            field_mapping=vnm_preset["field_mapping"],
            request_config={"root_data_path": "data", "live_http": False},
            status="active",
        )
    )
    db.add(
        DistributorInvoiceConfig(
            distributor_id=dist.id,
            config_name=f"MISA meInvoice - {dist.name}",
            provider="MISA",
            invoice_template_code="1/001",
            invoice_series="1C26TYY",
            default_vat_rate=8.0,
            combine_orders=False,
            promo_handling="ZERO_PRICE",
            discount_display="BY_LINE",
            product_code_source="SUPPLIER_SKU",
            default_payment_method="TM/CK",
            form_layout_config={
                "header_title": "HÓA ĐƠN GIÁ TRỊ GIA TĂNG",
                "theme_color": "#0284c7",
                "show_order_ref": True,
                "footer_note": f"Đơn vị phát hành: {dist.name}",
            },
            is_default=True,
            status="active",
        )
    )
    db.commit()
    db.refresh(dist)
    return {
        "id": dist.id,
        "code": dist.code,
        "name": dist.name,
        "login_username": dist_user.username if dist_user else None,
    }


@router.patch("/distributors/{distributor_id}")
def update_distributor(
    distributor_id: int,
    payload: DistributorCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    if current_user.distributor_id is not None and current_user.distributor_id != distributor_id:
        raise HTTPException(status_code=403, detail="Bạn chỉ được phép cập nhật thông tin Nhà phân phối của mình.")
    dist = db.get(Distributor, distributor_id)
    if dist is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy Nhà phân phối.")
    old_code = (dist.code or "").strip().upper()
    new_code = payload.code.strip().upper()
    if new_code != old_code:
        dup = db.scalar(
            select(Distributor).where(
                func.upper(Distributor.code) == new_code,
                Distributor.id != dist.id,
            )
        )
        if dup is not None:
            raise HTTPException(status_code=409, detail=f"Mã Nhà phân phối '{new_code}' đã tồn tại.")

    dist.code = new_code
    dist.name = payload.name.strip()
    dist.tax_code = (payload.tax_code or "").strip() or None
    dist.phone = (payload.phone or "").strip() or None
    dist.email = (payload.email or "").strip() or None
    dist.address = (payload.address or "").strip() or None
    dist.representative_name = (payload.representative_name or "").strip() or None
    dist.company_allocation_mode = (payload.company_allocation_mode or "BY_CUSTOMER").strip().upper()
    dist.invoice_source_mode = (
        "ACTUAL_DELIVERY"
        if (payload.invoice_source_mode or "").strip().upper() == "ACTUAL_DELIVERY"
        else "DMS_ORDER"
    )
    dist.status = payload.status or "active"
    dist_user = _ensure_distributor_account(
        db,
        dist,
        login_username=payload.login_username,
        login_password=payload.login_password,
    )

    migrated_snapshots = 0
    if old_code and new_code != old_code:
        snaps_to_update = db.scalars(
            select(VinamilkOrderSnapshot).where(
                or_(
                    func.upper(VinamilkOrderSnapshot.distributor_code) == old_code,
                    VinamilkOrderSnapshot.distributor_code.is_(None),
                )
            )
        ).all()
        for snap in snaps_to_update:
            payload_dict = dict(snap.raw_payload) if isinstance(snap.raw_payload, dict) else {}
            raw_dist = str(payload_dict.get("Mã NPP") or "").strip().upper()
            col_dist = (snap.distributor_code or "").strip().upper()
            if col_dist == old_code or raw_dist == old_code:
                snap.distributor_code = new_code
                if raw_dist == old_code or not raw_dist:
                    payload_dict["Mã NPP"] = new_code
                    snap.raw_payload = payload_dict
                if (snap.performed_by or "").strip().upper() == old_code:
                    snap.performed_by = new_code
                migrated_snapshots += 1

    db.commit()
    return {
        "id": dist.id,
        "code": dist.code,
        "name": dist.name,
        "login_username": dist_user.username if dist_user else None,
        "migrated_snapshots": migrated_snapshots,
    }


@router.delete("/distributors/{distributor_id}")
def delete_distributor(
    distributor_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    if not is_super_admin_user(current_user):
        raise HTTPException(status_code=403, detail="Chỉ Quản trị hệ thống mới được xóa Nhà phân phối.")
    dist = db.get(Distributor, distributor_id)
    if dist is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy Nhà phân phối.")
    # Xóa luôn các tài khoản đăng nhập gắn riêng với Nhà phân phối này (không xóa tài khoản đang đăng nhập / Super Admin)
    scoped_users = db.scalars(
        select(User).where(User.distributor_id == distributor_id, User.id != current_user.id)
    ).all()
    deleted_users = 0
    for u in scoped_users:
        if not is_super_admin_user(u):
            db.delete(u)
            deleted_users += 1
    db.delete(dist)
    db.commit()
    return {"deleted": True, "id": distributor_id, "deleted_users": deleted_users}


@router.get("/supplier-configs")
def list_supplier_configs(
    distributor_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    _ensure_default_distributors_seeded(db)
    if is_super_admin_user(current_user):
        effective_dist_id = distributor_id
    else:
        if current_user.distributor_id is None:
            raise HTTPException(status_code=403, detail="Tài khoản chưa được gán Nhà phân phối.")
        requested_dist_id = (
            distributor_id if distributor_id is not None else current_user.distributor_id
        )
        _ensure_user_can_access_supplier_config(current_user, requested_dist_id)
        effective_dist_id = current_user.distributor_id
    stmt = (
        select(DistributorSupplierConfig)
        .options(selectinload(DistributorSupplierConfig.distributor))
        .order_by(DistributorSupplierConfig.distributor_id, DistributorSupplierConfig.id)
    )
    if effective_dist_id is not None:
        stmt = stmt.where(DistributorSupplierConfig.distributor_id == effective_dist_id)
    rows = db.scalars(stmt).all()
    return [
        {
            "id": r.id,
            "distributor_id": r.distributor_id,
            "distributor_code": r.distributor.code if r.distributor else "",
            "distributor_name": r.distributor.name if r.distributor else "",
            "supplier_code": r.supplier_code,
            "supplier_name": r.supplier_name,
            "connector_type": r.connector_type,
            "api_endpoint_url": r.api_endpoint_url or "",
            "auth_type": r.auth_type,
            "username": r.username or "",
            "has_secret": bool(r.encrypted_secret),
            "has_cookie": bool(r.session_cookie),
            "field_mapping": r.field_mapping or {},
            "request_config": r.request_config or {},
            "status": r.status,
            "last_synced_at": r.last_synced_at.isoformat() if r.last_synced_at else None,
        }
        for r in rows
    ]


@router.post("/supplier-configs")
def create_supplier_config(
    payload: SupplierConfigUpsertRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    _ensure_user_can_access_supplier_config(current_user, payload.distributor_id)
    dist = db.get(Distributor, payload.distributor_id)
    if dist is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy Nhà phân phối.")
    sup_code = payload.supplier_code.strip().upper()
    existing = db.scalar(
        select(DistributorSupplierConfig).where(
            DistributorSupplierConfig.distributor_id == payload.distributor_id,
            func.upper(DistributorSupplierConfig.supplier_code) == sup_code,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=400,
            detail=f"Nhà phân phối {dist.code} đã có cấu hình cho nhà cung cấp {sup_code}.",
        )

    preset = SUPPLIER_FIELD_MAPPING_PRESETS.get(sup_code, {})
    mapping = payload.field_mapping or preset.get("field_mapping", {})

    cfg = DistributorSupplierConfig(
        distributor_id=payload.distributor_id,
        supplier_code=sup_code,
        supplier_name=payload.supplier_name.strip(),
        connector_type=payload.connector_type,
        api_endpoint_url=(payload.api_endpoint_url or "").strip() or preset.get("api_endpoint_url"),
        auth_type=payload.auth_type,
        username=(payload.username or "").strip() or None,
        encrypted_secret=encrypt_supplier_secret(payload.encrypted_secret),
        session_cookie=encrypt_supplier_secret(payload.session_cookie),
        field_mapping=mapping,
        request_config=payload.request_config or {"root_data_path": "data", "live_http": False},
        status=payload.status or "active",
    )
    db.add(cfg)
    db.commit()
    db.refresh(cfg)
    return {"id": cfg.id, "supplier_code": cfg.supplier_code, "supplier_name": cfg.supplier_name}


@router.patch("/supplier-configs/{config_id}")
def update_supplier_config(
    config_id: int,
    payload: SupplierConfigUpsertRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    cfg = db.get(DistributorSupplierConfig, config_id)
    if cfg is not None:
        _ensure_user_can_access_supplier_config(current_user, cfg.distributor_id)
        if cfg.distributor_id != payload.distributor_id:
            raise HTTPException(status_code=403, detail="Không thể chuyển cấu hình sang Nhà phân phối khác.")
    else:
        _ensure_user_can_access_supplier_config(current_user, payload.distributor_id)
    if cfg is None:
        sup_code = payload.supplier_code.strip().upper()
        cfg = db.scalar(
            select(DistributorSupplierConfig).where(
                DistributorSupplierConfig.distributor_id == payload.distributor_id,
                func.upper(DistributorSupplierConfig.supplier_code) == sup_code,
            )
        )
    if cfg is None:
        cfg = DistributorSupplierConfig(
            distributor_id=payload.distributor_id,
            supplier_code=payload.supplier_code.strip().upper(),
            supplier_name=payload.supplier_name.strip(),
            connector_type=payload.connector_type,
            api_endpoint_url=(payload.api_endpoint_url or "").strip() or None,
            auth_type=payload.auth_type,
            username=(payload.username or "").strip() or None,
            encrypted_secret=encrypt_supplier_secret(payload.encrypted_secret),
            session_cookie=encrypt_supplier_secret(payload.session_cookie),
            field_mapping=payload.field_mapping or {},
            request_config=payload.request_config or {},
            status=payload.status or "active",
        )
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
        return {"id": cfg.id, "supplier_code": cfg.supplier_code}

    cfg.supplier_code = payload.supplier_code.strip().upper()
    cfg.supplier_name = payload.supplier_name.strip()
    cfg.connector_type = payload.connector_type
    cfg.api_endpoint_url = (payload.api_endpoint_url or "").strip() or None
    cfg.auth_type = payload.auth_type
    cfg.username = (payload.username or "").strip() or None
    if payload.encrypted_secret is not None and payload.encrypted_secret.strip() != "":
        cfg.encrypted_secret = encrypt_supplier_secret(payload.encrypted_secret)
    if payload.session_cookie is not None and payload.session_cookie.strip() != "":
        cfg.session_cookie = encrypt_supplier_secret(payload.session_cookie)
    cfg.field_mapping = payload.field_mapping or {}
    cfg.request_config = payload.request_config or {}
    cfg.status = payload.status or "active"
    db.commit()
    return {"id": cfg.id, "supplier_code": cfg.supplier_code}


@router.delete("/supplier-configs/{config_id}")
def delete_supplier_config(
    config_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    cfg = db.get(DistributorSupplierConfig, config_id)
    if cfg is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy cấu hình nguồn Nhà cung cấp.")
    _ensure_user_can_access_supplier_config(current_user, cfg.distributor_id)

    sup_code = (cfg.supplier_code or "").strip().upper()
    dist_obj = db.get(Distributor, cfg.distributor_id)
    dist_code = (dist_obj.code or "").strip().upper() if dist_obj else ""

    # Xóa các snapshot chưa xuất kho & chưa xuất HĐĐT của nguồn NCC này; bảo vệ đơn đã có chứng từ kế toán/thuế
    deleted_snapshots = 0
    preserved_snapshots = 0
    if sup_code:
        from app.models.inventory import DeliveryRequest, DeliveryRequestOrder
        from app.models.vinamilk import VinamilkOrderSnapshot

        ncc_status = f"NCC:{sup_code}"
        payload_sync_src = func.upper(
            func.trim(func.coalesce(VinamilkOrderSnapshot.raw_payload["Nguồn đồng bộ"].as_string(), ""))
        )
        snaps = db.scalars(
            select(VinamilkOrderSnapshot).where(
                or_(
                    func.upper(VinamilkOrderSnapshot.processing_status) == ncc_status,
                    payload_sync_src == sup_code,
                )
            )
        ).all()

        matching_snaps = []
        for snap in snaps:
            payload = snap.raw_payload if isinstance(snap.raw_payload, dict) else {}
            snap_dist = str(payload.get("Mã NPP") or snap.performed_by or "").strip().upper()
            if not dist_code or not snap_dist or snap_dist == dist_code:
                matching_snaps.append(snap)

        if matching_snaps:
            order_nums = {
                (s.order_number or "").strip().upper()
                for s in matching_snaps
                if (s.order_number or "").strip()
            }
            protected_orders: set[str] = set()

            # 1. Đơn đã phát hành hóa đơn điện tử (chưa hủy)
            issued_stmt = select(IssuedInvoice.source_order_numbers).where(
                IssuedInvoice.status != "CANCELLED"
            )
            if cfg.distributor_id is not None:
                issued_stmt = issued_stmt.where(IssuedInvoice.distributor_id == cfg.distributor_id)
            for src_nums in db.scalars(issued_stmt).all():
                if isinstance(src_nums, list):
                    for num in src_nums:
                        if num:
                            protected_orders.add(str(num).strip().upper())

            # 2. Đơn đã nằm trong phiếu yêu cầu xuất kho (chưa hủy)
            if order_nums:
                dr_ord_nums = db.scalars(
                    select(DeliveryRequestOrder.order_number)
                    .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
                    .where(
                        func.upper(func.trim(DeliveryRequestOrder.order_number)).in_(order_nums),
                        DeliveryRequest.status != "CANCELLED",
                    )
                ).all()
                for num in dr_ord_nums:
                    if num:
                        protected_orders.add(str(num).strip().upper())

            for snap in matching_snaps:
                ord_key = (snap.order_number or "").strip().upper()
                if snap.warehouse_updated or (ord_key and ord_key in protected_orders):
                    preserved_snapshots += 1
                else:
                    db.delete(snap)
                    deleted_snapshots += 1

    db.delete(cfg)
    db.commit()
    return {
        "deleted": True,
        "id": config_id,
        "supplier_code": sup_code,
        "deleted_snapshots": deleted_snapshots,
        "preserved_snapshots": preserved_snapshots,
    }


@router.post("/supplier-configs/test-connection")
def test_supplier_connection(
    payload: SupplierTestConnectionRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Kiểm tra kết nối tới URL của Nhà cung cấp và lấy mẫu các trường dữ liệu thực tế
    để hỗ trợ người dùng ánh xạ (mapping) trường dữ liệu dễ dàng trên giao diện."""
    import httpx

    url = (payload.api_endpoint_url or "").strip()
    auth_type = payload.auth_type
    secret = (payload.encrypted_secret or "").strip()
    username = (payload.username or "").strip()

    # Khi chỉnh cấu hình đã lưu, ô mật khẩu/cookie để trống để bảo vệ bí mật.
    # Test kết nối vẫn phải đọc credential đã lưu nếu người dùng không nhập credential mới.
    if payload.supplier_config_id:
        cfg = db.get(DistributorSupplierConfig, payload.supplier_config_id)
        if cfg is not None:
            _ensure_user_can_access_supplier_config(current_user, cfg.distributor_id)
            if not secret:
                from app.services.supplier_secrets import decrypt_supplier_secret
                secret = decrypt_supplier_secret(cfg.encrypted_secret) or ""
            if not payload.session_cookie:
                from app.services.supplier_secrets import decrypt_supplier_secret
                payload.session_cookie = decrypt_supplier_secret(cfg.session_cookie) or None

    detected_fields: list[dict[str, Any]] = []
    sample_row: dict[str, Any] = {}
    sample_rows: list[dict[str, Any]] = []
    is_live = False
    message = ""

    if url and (url.startswith("http://") or url.startswith("https://")):
        headers = {"Accept": "application/json"}
        auth_header = secret or payload.session_cookie or ""
        clean_token = auth_header.replace("Bearer ", "").strip()

        if auth_type == "BEARER_TOKEN" and clean_token:
            headers["Authorization"] = f"Bearer {clean_token}"
        elif auth_type == "API_KEY" and secret:
            headers["X-API-Key"] = secret
        elif auth_type == "COOKIE" and (payload.session_cookie or secret):
            if clean_token.startswith("eyJ"):
                headers["Authorization"] = f"Bearer {clean_token}"
            headers["Cookie"] = payload.session_cookie or secret
        elif auth_type == "BASIC_AUTH" and (username or secret):
            import base64
            token = base64.b64encode(f"{username}:{secret}".encode("utf-8")).decode("utf-8")
            headers["Authorization"] = f"Basic {token}"

        # Hỗ trợ tự động cấu hình riêng cho Vinamilk DMS One (Web Portal xuất Excel)
        is_vinamilk = ("vinamilk" in (payload.supplier_code or "").lower() or "vinamilk" in url)
        if is_vinamilk:
            clean_user = username
            if clean_user and secret:
                try:
                    from scripts.vinamilk_login import login_and_get_cookie
                    auto_cookie = login_and_get_cookie(username_override=clean_user, password_override=secret)
                    headers["Cookie"] = auto_cookie

                    # Lấy 10 dòng đơn hàng thực tế gần nhất của nhà phân phối này
                    from app.core.database import SessionLocal
                    from app.models.vinamilk import VinamilkOrderSnapshot
                    db_snap = SessionLocal()
                    try:
                        snaps = (
                            db_snap.query(VinamilkOrderSnapshot)
                            .filter(
                                (VinamilkOrderSnapshot.customer_code.like(f"%{clean_user}%"))
                                | (VinamilkOrderSnapshot.performed_by == clean_user)
                                | (VinamilkOrderSnapshot.order_number.like("B%"))
                                | (VinamilkOrderSnapshot.order_number.like("IN%"))
                                | (VinamilkOrderSnapshot.order_number.like("GD%"))
                            )
                            .order_by(VinamilkOrderSnapshot.id.desc())
                            .limit(10)
                            .all()
                        )
                        if snaps:
                            for s in snaps:
                                raw_p = s.raw_payload or {}
                                clean_r = {k: v for k, v in raw_p.items() if not isinstance(v, (dict, list))}
                                clean_r.pop("Mã NPP", None)
                                clean_r["Nhà cung cấp"] = "VINAMILK"
                                if clean_r:
                                    sample_rows.append(clean_r)
                            if sample_rows:
                                sample_row = sample_rows[0]
                                is_live = True
                                message = f"Xác thực tài khoản Vinamilk DMS One ({clean_user}) thành công trực tiếp qua HTTP! Đã tải {len(sample_rows)} dòng đơn hàng thực tế của nhà phân phối."
                    finally:
                        db_snap.close()
                except Exception as vnm_err:
                    message = f"Xác thực Vinamilk DMS One thất bại: {vnm_err}. "
            elif payload.session_cookie:
                headers["Cookie"] = payload.session_cookie
                message = "Đã nhận diện Session Cookie Vinamilk DMS One! "

        # Hỗ trợ tự động cấu hình riêng cho KiotViet
        is_kiotviet = ("kiotviet" in (payload.supplier_code or "").lower() or "kiotviet" in url or "kiotapi" in url)
        retailer = ""
        kiot_login_error = ""
        kiot_login_ok = False
        if is_kiotviet:
            retailer = str((payload.request_config or {}).get("retailer") or "ctyquyanhna").strip().lower()
            clean_user = username
            if "/" in username:
                parts = username.split("/", 1)
                retailer, clean_user = parts[0].strip(), parts[1].strip()
            elif "@" in username and not username.endswith(".com"):
                parts = username.split("@", 1)
                clean_user, retailer = parts[0].strip(), parts[1].strip()

            # Nếu dùng cookie/bearer mà url đang để public.kiotapi.com thì tự động chuyển sang api-man1
            if "public.kiotapi.com" in url:
                url = "https://api-man1.kiotviet.vn/api/invoices?format=json&$top=15"

            headers["Retailer"] = retailer
            headers["Origin"] = f"https://{retailer}.kiotviet.vn"
            headers["Referer"] = f"https://{retailer}.kiotviet.vn/"
            headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            looks_like_bearer_token = (
                auth_type == "BEARER_TOKEN"
                or clean_token.startswith("eyJ")
                or secret.lower().startswith("bearer ")
            )
            if looks_like_bearer_token and clean_token:
                headers["Authorization"] = f"Bearer {clean_token}"
            else:
                headers.pop("Authorization", None)
            if secret and auth_type == "COOKIE" and not looks_like_bearer_token:
                try:
                    from app.services.supplier_connectors import kiotviet_login_session
                    auto_cookie, auto_token = kiotviet_login_session(retailer, clean_user, secret)
                    if auto_cookie:
                        headers["Cookie"] = auto_cookie
                    if auto_token:
                        headers["Authorization"] = f"Bearer {auto_token}"
                    else:
                        headers.pop("Authorization", None)
                    message = f"Đã tự động đăng nhập KiotViet ({retailer} / {clean_user}) thành công! "
                    kiot_login_ok = True
                except Exception as login_err:
                    message = f"Đăng nhập KiotViet thất bại: {login_err}. "
                    kiot_login_error = str(login_err)
            elif secret and looks_like_bearer_token:
                headers["Authorization"] = f"Bearer {clean_token}"

            bearer_token = (headers.get("Authorization") or "").removeprefix("Bearer ").strip()
            if bearer_token:
                try:
                    request_config = payload.request_config or {}
                    branch_ids = request_config.get("branch_ids")
                    if branch_ids is None:
                        branch_id = request_config.get("branch_id")
                        branch_ids = [branch_id] if branch_id not in (None, "") else []
                    if not isinstance(branch_ids, list):
                        raise ValueError("request_config.branch_ids phải là danh sách mã chi nhánh.")
                    branch_ids = [int(value) for value in branch_ids]

                    vietnam_today = (datetime.utcnow() + timedelta(hours=7)).date()
                    previous_month_end = vietnam_today.replace(day=1) - timedelta(days=1)
                    previous_month_start = previous_month_end.replace(day=1)
                    from app.services.supplier_connectors import _fetch_kiotviet_invoice_rows

                    with httpx.Client(timeout=30.0, follow_redirects=True) as client:
                        kiotviet_rows = _fetch_kiotviet_invoice_rows(
                            client,
                            retailer,
                            bearer_token,
                            previous_month_start,
                            previous_month_end,
                            branch_ids,
                            max_invoices=10,
                        )
                    sample_rows = []
                    for row in kiotviet_rows[:10]:
                        clean_row = {
                            key: value
                            for key, value in row.items()
                            if not isinstance(value, (dict, list))
                        }
                        clean_row.pop("Mã NPP", None)
                        clean_row.setdefault("Nhà cung cấp", "KIOTVIET")
                        sample_rows.append(clean_row)
                    if sample_rows:
                        sample_row = sample_rows[0]
                        is_live = True
                        message = (
                            "Kết nối KiotViet thành công. Đã đọc dữ liệu thật tháng trước "
                            f"và lấy mẫu {len(sample_rows)} dòng sản phẩm."
                        )
                    else:
                        message = "Kết nối KiotViet thành công nhưng tháng trước không có hóa đơn phù hợp."
                except Exception as kiotviet_err:
                    message = f"Không lấy được mẫu thật từ KiotViet: {kiotviet_err}."
            elif kiot_login_error:
                message = f"Đăng nhập KiotViet thất bại: {kiot_login_error}."
            else:
                message = "KiotViet cần Bearer token từ phiên web đã đăng nhập để gọi API hóa đơn."

        # Hỗ trợ tự động cấu hình và kiểm tra kết nối riêng cho Nazzy DMS (NPP Mai Gold)
        is_nazzy = ("nazzy" in (payload.supplier_code or "").lower() or "nazzy" in url or "billshandler" in url.lower())
        if is_nazzy:
            headers["Referer"] = "http://dms21.nazzy.vn/Pages/Bills/OrderV2.aspx"
            headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36 Edg/157.0.0.0"
            headers["X-Requested-With"] = "XMLHttpRequest"
            headers["Content-Type"] = "application/json;charset=utf-8"

            clean_base_url = url.split("?")[0].strip() or "http://dms21.nazzy.vn/handler/BillsHandler.ashx"

            req_cfg = payload.request_config or {}
            nazzy_dn = str(req_cfg.get("distributor_code") or req_cfg.get("distributorCode") or "").strip()
            clean_nv = (username or "").strip()
            if "/" in clean_nv:
                parts = clean_nv.split("/", 1)
                if not nazzy_dn:
                    nazzy_dn = parts[0].strip()
                clean_nv = parts[1].strip()

            test_cookie = (payload.session_cookie or secret or "").strip()
            # Tự động đăng nhập lấy cookie phiên nếu người dùng nhập Mã DN + Mã NV + Mật khẩu
            if nazzy_dn and clean_nv and secret:
                try:
                    from app.services.supplier_connectors import nazzy_login_and_get_cookie
                    logged_cookie = nazzy_login_and_get_cookie(nazzy_dn, clean_nv, secret, clean_base_url)
                    headers["Cookie"] = logged_cookie
                    test_cookie = logged_cookie
                    message = f"Xác thực đăng nhập Nazzy DMS thành công (Mã DN: {nazzy_dn}, Mã NV: {clean_nv})! "
                except Exception as login_err:
                    message = f"Đăng nhập Nazzy DMS thất bại: {login_err}. "

            cookies_dict: dict[str, str] = {}
            if test_cookie:
                for part in test_cookie.split(";"):
                    if "=" in part:
                        ck, cv = part.strip().split("=", 1)
                        cookies_dict[ck.strip()] = cv.strip()

            test_params = {
                "t": "GetBillsOrderGetListV5",
                "type": "4",
                "code": "",
                "note": "",
                "typePayment": "-1",
                "groupId": "1124|1064|1058|1059|1061|1062|1063|1060|-1",
                "customer": "",
                "productId": "-1",
                "depotId": "-1",
                "dicDepot": "-1",
                "saleId": "-1",
                "status": "2",
                "fromDate": datetime.utcnow().strftime("%Y/%m/%d"),
                "toDate": datetime.utcnow().strftime("%Y/%m/%d"),
                "currentPage": "1",
                "pageSize": "10",
                "orderBy": "1",
                "_": str(int(datetime.utcnow().timestamp() * 1000)),
            }
            try:
                with httpx.Client(verify=False, timeout=15.0, follow_redirects=True) as client:
                    resp = client.get(clean_base_url, params=test_params, headers=headers, cookies=cookies_dict)
                    if resp.status_code == 200:
                        data = resp.json()
                        items_b = data.get("Items", {}) if isinstance(data, dict) else {}
                        orders_b = items_b.get("Items", []) if isinstance(items_b, dict) else []
                        if orders_b:
                            first_depot_id = orders_b[0].get("BillsDepotId")
                            r_det = client.get(
                                clean_base_url,
                                params={"t": "BillsOrderGetInfo", "id": str(first_depot_id), "option": "0"},
                                headers=headers,
                                cookies=cookies_dict,
                            )
                            if r_det.status_code == 200:
                                det_data = r_det.json()
                                info = det_data.get("Info", {})
                                details = det_data.get("Details", [])
                                if details:
                                    sample_row = {**info, **details[0]}
                                    sample_rows = [{**info, **d} for d in details[:5]]
                                    is_live = True
                                    message = f"Kết nối máy chủ DMS Nazzy thành công! Tìm thấy {items_b.get('TotalRecord', len(orders_b))} đơn hàng đã duyệt trong ngày."
            except Exception as nazzy_err:
                message = f"Kết nối Nazzy DMS: {nazzy_err}. "

        # Hỗ trợ kiểm tra kết nối chuyên biệt cho Gấu Đỏ (AsiaFoods - sales.asiafoods.vn)
        is_asiafoods = (
            (payload.supplier_code or "").strip().upper() in ("GAUDO", "GAU_DO", "ASIAFOODS")
            or "asiafoods.vn" in url.lower()
        )
        if is_asiafoods and not sample_row:
            try:
                from urllib.parse import urlparse
                from app.services.supplier_connectors import (
                    _normalize_asiafoods_cookie,
                    _resolve_asiafoods_shop_id,
                    asiafoods_login_and_get_cookie,
                )

                parsed_af = urlparse(url or "https://sales.asiafoods.vn/sale-product/search-sale/search")
                af_origin = f"{parsed_af.scheme or 'https'}://{parsed_af.netloc or 'sales.asiafoods.vn'}"
                af_search_url = url if "/search-sale/search" in url else f"{af_origin}/sale-product/search-sale/search"
                af_user = (payload.username or "").strip()
                af_secret_is_cookie = "jsessionid=" in (secret or "").lower()
                af_cookie = ""
                if af_user and secret and not af_secret_is_cookie:
                    af_cookie = asiafoods_login_and_get_cookie(af_user, secret, af_origin)
                else:
                    af_cookie = _normalize_asiafoods_cookie(
                        str(headers.get("Cookie") or payload.session_cookie or secret or "")
                    )
                if not af_cookie:
                    message = "Thiếu Tài khoản/Mật khẩu hoặc Cookie JSESSIONID cho nguồn Gấu Đỏ (AsiaFoods)."
                else:
                    req_cfg = payload.request_config if isinstance(payload.request_config, dict) else {}
                    configured_shop = str(req_cfg.get("lstShopId") or req_cfg.get("shop_id") or "").strip()
                    today_dt = date.today()
                    to_dt_str = today_dt.strftime("%d/%m/%Y")
                    af_headers = {
                        "Accept": "application/json, text/javascript, */*; q=0.01",
                        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                        "Origin": af_origin,
                        "Referer": f"{af_origin}/sale-product/search-sale/info",
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                        "X-Requested-With": "XMLHttpRequest",
                        "Cookie": af_cookie,
                    }
                    with httpx.Client(timeout=20.0, follow_redirects=False) as af_client:
                        shop_id = _resolve_asiafoods_shop_id(af_client, af_origin, af_headers, configured_shop, af_user)
                        r_af = None
                        af_rows: list[Any] = []
                        total_found = 0
                        used_days_label = "hôm nay"
                        for lookback_days, lbl in ((0, "hôm nay"), (2, "3 ngày gần nhất")):
                            from_dt_str = (today_dt - timedelta(days=lookback_days)).strftime("%d/%m/%Y")
                            r_af = af_client.post(
                                af_search_url,
                                headers=af_headers,
                                data={
                                    "orderNumber": "", "refOrderNumber": "",
                                    "fromDate": from_dt_str, "toDate": to_dt_str,
                                    "deliveryDate": "", "customerCode": "", "customerName": "",
                                    "orderSource": "0", "saleStaff": "", "deliveryStaff": "",
                                    "priorityCode": "-1", "lstShopId": shop_id,
                                    "orderType": "IN", "lstSaleOrderType": "-1",
                                    "page": "1", "rows": "5",
                                },
                            )
                            if r_af.status_code != 200 or "json" not in (r_af.headers.get("content-type") or "").lower():
                                break
                            af_data = r_af.json()
                            af_rows = af_data.get("rows") or []
                            total_found = int(af_data.get("total") or len(af_rows))
                            used_days_label = lbl
                            is_live = True
                            if af_rows:
                                break
                        if is_live:
                            if af_rows:
                                first_ord = af_rows[0]
                                sample_row = first_ord
                                sample_rows = af_rows[:5]
                                # Thử lấy chi tiết dòng hàng của đơn đầu tiên
                                r_det = af_client.get(
                                    f"{af_origin}/commons/adjust-load-product-for-sale",
                                    params={
                                        "viewOnly": "1",
                                        "orderId": str(first_ord.get("id") or ""),
                                        "shopCodeFilter": str(first_ord.get("shopCode") or ""),
                                    },
                                    headers=af_headers,
                                )
                                if r_det.status_code == 200 and "json" in (r_det.headers.get("content-type") or "").lower():
                                    lots = r_det.json().get("sale_order_lot") or []
                                    if lots:
                                        sample_row = {**first_ord, **lots[0]}
                                        sample_rows = [{**first_ord, **ln} for ln in lots[:5]]
                            message = f"Kết nối Gấu Đỏ (AsiaFoods) thành công! Tìm thấy {total_found} đơn hàng (Shop {shop_id}, {used_days_label})."
                        elif r_af is not None:
                            location = r_af.headers.get("location") or ""
                            if (r_af.status_code in (301, 302, 303, 307) and "/login" in location.lower()) or r_af.status_code in (401, 403, 404):
                                message = f"Phiên đăng nhập Gấu Đỏ không hợp lệ hoặc đã hết hạn (HTTP {r_af.status_code}). Vui lòng kiểm tra Tài khoản/Mật khẩu hoặc cập nhật JSESSIONID mới."
                            else:
                                message = f"Kết nối Gấu Đỏ thất bại (HTTP {r_af.status_code}, Content-Type: {r_af.headers.get('content-type') or 'unknown'}): vui lòng kiểm tra tài khoản/mật khẩu hoặc mã Shop (lstShopId)."
            except Exception as af_err:
                message = f"Kết nối Gấu Đỏ (AsiaFoods): {af_err}."

        if not sample_row and not is_asiafoods and not is_kiotviet:
            try:
                with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                    resp = client.get(url, headers=headers)
                    if resp.status_code == 200:
                        data = resp.json()
                        raw_list: list[Any] = []
                        if isinstance(data, list):
                            raw_list = data
                        elif isinstance(data, dict):
                            for candidate in ["Data", "data", "orders", "invoices", "rows"]:
                                val = data.get(candidate)
                                if isinstance(val, list) and len(val) > 0:
                                    raw_list = val
                                    break

                        # KiotViet fallback: nếu gọi /orders mà rỗng (Data: []), tự động thử gọi /invoices
                        if is_kiotviet and (not raw_list or len(raw_list) == 0) and "/api/orders" in url:
                            try:
                                alt_url = url.replace("/api/orders", "/api/invoices")
                                alt_resp = client.get(alt_url, headers=headers)
                                if alt_resp.status_code == 200:
                                    alt_data = alt_resp.json()
                                    if isinstance(alt_data, dict) and isinstance(alt_data.get("Data"), list) and len(alt_data["Data"]) > 0:
                                        raw_list = alt_data["Data"]
                                        url = alt_url
                            except Exception:
                                pass

                        if isinstance(raw_list, list) and len(raw_list) > 0:
                            raw_list = [r for r in raw_list if isinstance(r, dict) and r.get("Id") != -1]

                            for r_item in raw_list[:10]:
                                if not isinstance(r_item, dict):
                                    continue
                                details = (
                                    r_item.get("InvoiceDetails")
                                    or r_item.get("invoiceDetails")
                                    or r_item.get("OrderDetails")
                                    or r_item.get("orderDetails")
                                    or r_item.get("items")
                                    or r_item.get("lines")
                                )
                                # Nếu chưa có details và có Id, gọi chi tiết hóa đơn/đơn hàng
                                if (not details or len(details) == 0) and r_item.get("Id") and (is_kiotviet or "/api/" in url):
                                    try:
                                        base_endpoint = url.split("?")[0].rstrip("/")
                                        det_resp = client.get(f"{base_endpoint}/{r_item['Id']}?format=json", headers=headers)
                                        if det_resp.status_code == 200:
                                            det_json = det_resp.json()
                                            r_item = {**r_item, **det_json}
                                            details = det_json.get("InvoiceDetails") or det_json.get("OrderDetails")
                                    except Exception:
                                        pass

                                if isinstance(details, list) and len(details) > 0:
                                    for det_line in details:
                                        if isinstance(det_line, dict):
                                            merged = {**r_item, **det_line}
                                            clean_r = {k: v for k, v in merged.items() if not isinstance(v, (dict, list))}
                                            clean_r.pop("Mã NPP", None)
                                            if "Nhà cung cấp" not in clean_r and "supplier" not in clean_r:
                                                clean_r["Nhà cung cấp"] = (payload.supplier_code or "KIOTVIET").upper()
                                            sample_rows.append(clean_r)
                                            if len(sample_rows) >= 10:
                                                break
                                else:
                                    clean_r = {k: v for k, v in r_item.items() if not isinstance(v, (dict, list))}
                                    clean_r.pop("Mã NPP", None)
                                    if "Nhà cung cấp" not in clean_r and "supplier" not in clean_r:
                                        clean_r["Nhà cung cấp"] = (payload.supplier_code or "KIOTVIET").upper()
                                    sample_rows.append(clean_r)

                                if len(sample_rows) >= 10:
                                    break

                            if sample_rows:
                                is_live = True
                                sample_row = sample_rows[0]
                                message = f"Kết nối trực tiếp thành công (HTTP 200)! Đã tải {len(sample_rows)} dòng dữ liệu thực tế từ máy chủ."
                    elif resp.status_code in (401, 403):
                        if is_kiotviet:
                            message = (
                                f"KiotViet từ chối truy cập (HTTP {resp.status_code}). "
                                f"Kiểm tra mã cửa hàng/retailer '{retailer}', "
                                "tài khoản dạng 'ctyquyanhna/TênĐăngNhập', và mật khẩu. "
                                "Nếu dùng Bearer JWT, kiểm tra token còn hạn."
                            )
                            if kiot_login_error:
                                message += f" Chi tiết đăng nhập: {kiot_login_error}"
                            elif kiot_login_ok:
                                message += " Tài khoản đã đăng nhập thành công nhưng quyền truy cập API hóa đơn vẫn bị từ chối."
                        else:
                            message = f"Đã kết nối tới máy chủ nhưng chưa được cấp quyền (HTTP {resp.status_code}). Vui lòng kiểm tra lại Token / Mật khẩu."
                    else:
                        message = f"Máy chủ phản hồi mã HTTP {resp.status_code}."
            except Exception as exc:
                message = f"Không thể kết nối tới URL: {exc}."

    # Chỉ dùng bộ Preset mẫu khi HOÀN TOÀN không kết nối live được
    if not is_live and not sample_row and not is_kiotviet:
        sup_code = (payload.supplier_code or "MASAN").upper()
        from app.services.supplier_connectors import generate_sample_raw_rows_for_supplier
        dummy_cfg = DistributorSupplierConfig(
            distributor_id=1,
            supplier_code=sup_code,
            supplier_name=sup_code,
            connector_type=payload.connector_type,
            api_endpoint_url=url,
            auth_type=payload.auth_type,
            field_mapping=SUPPLIER_FIELD_MAPPING_PRESETS.get(sup_code, {}).get("field_mapping", {}),
        )
        samples = generate_sample_raw_rows_for_supplier(dummy_cfg, datetime.utcnow().date())
        if samples:
            for s in samples:
                clean_s = {k: v for k, v in s.items() if not isinstance(v, (dict, list))}
                clean_s.pop("Mã NPP", None)
                if "Nhà cung cấp" not in clean_s:
                    clean_s["Nhà cung cấp"] = sup_code
                sample_rows.append(clean_s)
            sample_row = sample_rows[0]
            if not message:
                message = f"Đang hiển thị mẫu cấu trúc trường tham khảo của {sup_code}."
            else:
                message += f" Đang hiển thị mẫu cấu trúc trường tham khảo của {sup_code} do chưa kết nối được máy chủ live."

    # Chỉ bổ sung dòng nếu là dữ liệu giả lập (mock preset), KHÔNG chèn dòng ảo vào dữ liệu thật (is_live)
    if not is_live and sample_row and len(sample_rows) < 10 and not is_kiotviet:
        base_pool = sample_rows if sample_rows else [sample_row]
        cur_idx = len(sample_rows)
        while len(sample_rows) < 10:
            seed = dict(base_pool[cur_idx % len(base_pool)])
            synth_row: dict[str, Any] = {}
            for k, v in seed.items():
                if isinstance(v, (dict, list)):
                    continue
                if isinstance(v, int):
                    synth_row[k] = int(v * (1 + (cur_idx * 0.05))) if v > 10 else v + (cur_idx % 4)
                elif isinstance(v, float):
                    synth_row[k] = round(v * (1 + (cur_idx * 0.05)), 2)
                elif isinstance(v, str):
                    if any(ch.isdigit() for ch in v) and ("001" in v or "01" in v or "101" in v):
                        synth_row[k] = v.replace("001", f"{cur_idx + 1:03d}").replace("101", f"{cur_idx + 101}").replace("01", f"{cur_idx + 1:02d}")
                    else:
                        synth_row[k] = v
                else:
                    synth_row[k] = v
            sample_rows.append(synth_row)
            cur_idx += 1

    for k, v in sample_row.items():
        if isinstance(v, (dict, list)) or k == "Mã NPP":
            continue
        v_str = str(v)
        detected_fields.append({
            "key": k,
            "sample": v_str[:60] if len(v_str) > 60 else v_str,
            "type": type(v).__name__,
        })

    return {
        "success": is_live or bool(sample_row),
        "is_live": is_live,
        "message": message,
        "detected_fields": detected_fields,
        "sample_row": sample_row,
        "sample_rows": sample_rows[:10],
    }


@router.post("/supplier-configs/{config_id}/sync-orders")
def sync_orders_from_supplier_config(
    config_id: int,
    payload: SyncSupplierOrdersRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Kéo dữ liệu đơn hàng từ URL của Nhà cung cấp, chạy qua DynamicFieldMapper để chuẩn hóa
    sang Canonical Order và lưu vào hệ thống."""
    cfg = db.scalar(
        select(DistributorSupplierConfig)
        .options(selectinload(DistributorSupplierConfig.distributor))
        .where(DistributorSupplierConfig.id == config_id)
    )
    if cfg is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy cấu hình Nhà cung cấp.")
    _ensure_user_can_access_supplier_config(current_user, cfg.distributor_id)

    target_from = payload.from_date or datetime.utcnow().date()
    target_to = payload.to_date or target_from

    is_vinamilk_cfg = (
        (cfg.supplier_code or "").strip().upper() == "VINAMILK"
        or "vinamilk.dmsone.vn" in (cfg.api_endpoint_url or "").lower()
    )
    valid_remote_order_numbers: set[str] | None = set() if (is_vinamilk_cfg and not payload.custom_raw_rows) else None

    if payload.custom_raw_rows:
        raw_rows = payload.custom_raw_rows
    else:
        connector = RestApiSupplierConnector()
        try:
            raw_rows = connector.fetch_raw_orders(
                cfg,
                target_from,
                target_to,
                allow_sample_fallback=False,
                valid_order_numbers_out=valid_remote_order_numbers,
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    dist_code = cfg.distributor.code if cfg.distributor else None
    canonical_orders = DynamicFieldMapper.transform_rows_to_canonical(
        raw_rows=raw_rows,
        supplier_code=cfg.supplier_code,
        field_mapping=cfg.field_mapping or {},
        distributor_code=dist_code,
    )
    saved_lines = persist_canonical_orders_to_snapshots(
        db=db,
        canonical_orders=canonical_orders,
        distributor_code=dist_code,
    )
    reconcile_deleted_orders = 0
    if is_vinamilk_cfg and valid_remote_order_numbers is not None:
        from app.services.supplier_connectors import reconcile_unupdated_vinamilk_snapshots

        rec_res = reconcile_unupdated_vinamilk_snapshots(
            db,
            distributor_code=dist_code,
            from_date=target_from,
            to_date=target_to,
            valid_remote_order_numbers=valid_remote_order_numbers,
            commit=False,
        )
        reconcile_deleted_orders = int(rec_res.get("deleted_orders") or 0)
    cfg.last_synced_at = datetime.utcnow()
    db.commit()

    return {
        "supplier_code": cfg.supplier_code,
        "supplier_name": cfg.supplier_name,
        "distributor_code": dist_code,
        "synced_orders": len(canonical_orders),
        "synced_lines": saved_lines,
        "cleaned_unupdated_orders": reconcile_deleted_orders,
        "order_numbers": [o.order_number for o in canonical_orders],
        "canonical_preview": [o.model_dump(mode="json") for o in canonical_orders],
    }


class SyncAllSupplierOrdersAsyncRequest(BaseModel):
    distributor_id: int
    from_date: date | None = None
    to_date: date | None = None


def _run_sync_supplier_configs_worker(
    job_id: str,
    distributor_id: int,
    target_from: date,
    target_to: date,
):
    from app.core.database import SessionLocal
    db = SessionLocal()
    try:
        from app.models.multi_tenant_invoice import DistributorSupplierConfig
        from app.services.supplier_connectors import RestApiSupplierConnector, DynamicFieldMapper, persist_canonical_orders_to_snapshots

        configs = db.scalars(
            select(DistributorSupplierConfig)
            .options(selectinload(DistributorSupplierConfig.distributor))
            .where(
                DistributorSupplierConfig.distributor_id == distributor_id,
                func.lower(DistributorSupplierConfig.status) == "active"
            )
        ).all()

        if not configs:
            job_manager.set_failed(job_id, "Không có nguồn nhà cung cấp nào đang kích hoạt (active).")
            return

        total_configs = len(configs)
        total_steps = max(1, total_configs * 3 + 1)
        job_manager.set_total_steps(job_id, total_steps)
        job_manager.set_items(
            job_id,
            [
                {
                    "id": cfg.id,
                    "code": cfg.supplier_code,
                    "name": cfg.supplier_name or cfg.supplier_code,
                    "status": "PENDING",
                    "stage": "Chờ đến lượt",
                    "raw_rows": 0,
                    "new_orders": 0,
                    "updated_orders": 0,
                    "new_lines": 0,
                    "updated_lines": 0,
                    "message": "",
                }
                for cfg in configs
            ],
        )
        job_manager.start_job(
            job_id,
            f"Bắt đầu đồng bộ từ {total_configs} nguồn nhà cung cấp ({target_from:%d/%m/%Y} → {target_to:%d/%m/%Y})...",
        )
        connector = RestApiSupplierConnector()
        total_new_orders = 0
        total_updated_orders = 0
        total_new_lines = 0
        total_updated_lines = 0
        total_unchanged_lines = 0
        failed_sources = 0

        for idx, cfg in enumerate(configs, start=1):
            source_name = cfg.supplier_name or cfg.supplier_code
            base_step = (idx - 1) * 3
            job_manager.update_item(
                job_id,
                cfg.id,
                status="RUNNING",
                stage="Đang kết nối & tải đơn từ API NCC...",
            )
            job_manager.update_progress(
                job_id,
                current_step=base_step + 1,
                message=f"[{idx}/{total_configs}] {source_name}: Đang kết nối và tải đơn hàng...",
            )
            try:
                def _on_source_progress(stage_text: str, count: int = 0) -> None:
                    job_manager.update_item(
                        job_id,
                        cfg.id,
                        status="RUNNING",
                        stage=stage_text,
                        raw_rows=count,
                    )
                    job_manager.update_progress(
                        job_id,
                        current_step=base_step + 1,
                        message=f"[{idx}/{total_configs}] {source_name}: {stage_text}",
                    )

                dist_code = (cfg.distributor.code if cfg.distributor else "").strip() or None
                dist_code_upper = (dist_code or "").upper()
                sup_code_upper = (cfg.supplier_code or "").strip().upper()
                existing_order_fingerprints: dict[str, dict[str, Any]] | None = None
                if sup_code_upper == "NAZZY" or "nazzy" in (cfg.api_endpoint_url or "").lower():
                    existing_snaps = db.scalars(
                        select(VinamilkOrderSnapshot).where(
                            VinamilkOrderSnapshot.processing_status == f"NCC:{cfg.supplier_code}",
                            VinamilkOrderSnapshot.order_created_date >= target_from,
                            VinamilkOrderSnapshot.order_created_date <= target_to,
                        )
                    ).all()
                    fp_map: dict[str, dict[str, Any]] = {}
                    incomplete_orders: set[str] = set()
                    for snap in existing_snaps:
                        code = (snap.order_number or "").strip()
                        if not code:
                            continue
                        payload = snap.raw_payload if isinstance(snap.raw_payload, dict) else {}
                        # Chỉ bỏ qua tải lại đơn lịch sử nếu dòng đã gắn đủ Mã NPP & Nguồn đồng bộ đúng NPP hiện tại
                        snap_actor = (snap.performed_by or "").strip().upper()
                        payload_dist = str(payload.get("Mã NPP") or "").strip().upper()
                        payload_src = str(payload.get("Nguồn đồng bộ") or "").strip().upper()
                        if dist_code_upper and (snap_actor != dist_code_upper or payload_dist != dist_code_upper):
                            incomplete_orders.add(code)
                            continue
                        if sup_code_upper and payload_src != sup_code_upper:
                            incomplete_orders.add(code)
                            continue
                        net_val = float(payload.get("Thành tiền") or 0.0)
                        gross_val = float(payload.get("Giá trị") or 0.0)
                        entry = fp_map.setdefault(
                            code,
                            {
                                "customer_code": (snap.customer_code or "").strip(),
                                "total_amount": 0.0,
                                "gross_amount": 0.0,
                            },
                        )
                        entry["total_amount"] += net_val
                        entry["gross_amount"] += gross_val
                    for bad_code in incomplete_orders:
                        fp_map.pop(bad_code, None)
                    existing_order_fingerprints = fp_map

                is_asiafoods_cfg = (
                    (cfg.supplier_code or "").strip().upper() in ("GAUDO", "GAU_DO", "ASIAFOODS")
                    or "asiafoods.vn" in (cfg.api_endpoint_url or "").lower()
                )
                is_vinamilk_cfg = (
                    (cfg.supplier_code or "").strip().upper() == "VINAMILK"
                    or "vinamilk.dmsone.vn" in (cfg.api_endpoint_url or "").lower()
                )
                valid_remote_order_numbers: set[str] | None = (
                    set() if (is_asiafoods_cfg or is_vinamilk_cfg) else None
                )
                raw_rows = connector.fetch_raw_orders(
                    cfg,
                    target_from,
                    target_to,
                    allow_sample_fallback=False,
                    progress_cb=_on_source_progress,
                    existing_order_fingerprints=existing_order_fingerprints,
                    valid_order_numbers_out=valid_remote_order_numbers,
                )
                job_manager.update_item(
                    job_id,
                    cfg.id,
                    raw_rows=len(raw_rows),
                    stage=f"Đã tải {len(raw_rows)} dòng — đang chuẩn hóa & lưu CSDL...",
                )
                job_manager.update_progress(
                    job_id,
                    current_step=base_step + 2,
                    message=f"[{idx}/{total_configs}] {source_name}: Đã tải {len(raw_rows)} dòng dữ liệu, đang đối soát & lưu...",
                )
                canonical_orders = DynamicFieldMapper.transform_rows_to_canonical(
                    raw_rows=raw_rows,
                    supplier_code=cfg.supplier_code,
                    field_mapping=cfg.field_mapping or {},
                    distributor_code=dist_code,
                )
                def _on_persist_progress(stage_msg: str) -> None:
                    job_manager.update_item(
                        job_id,
                        cfg.id,
                        stage=stage_msg,
                    )
                    job_manager.update_progress(
                        job_id,
                        current_step=base_step + 2,
                        message=f"[{idx}/{total_configs}] {source_name}: {stage_msg}",
                    )

                stats = persist_canonical_orders_to_snapshots(
                    db=db,
                    canonical_orders=canonical_orders,
                    distributor_code=dist_code,
                    return_stats=True,
                    progress_cb=_on_persist_progress,
                )
                reconcile_deleted_orders = 0
                if is_asiafoods_cfg and valid_remote_order_numbers is not None:
                    from app.services.supplier_connectors import reconcile_cancelled_asiafoods_snapshots

                    rec_res = reconcile_cancelled_asiafoods_snapshots(
                        db,
                        supplier_code=cfg.supplier_code,
                        distributor_code=dist_code,
                        from_date=target_from,
                        to_date=target_to,
                        valid_remote_order_numbers=valid_remote_order_numbers,
                    )
                    reconcile_deleted_orders = int(rec_res.get("deleted_orders") or 0)
                elif is_vinamilk_cfg and valid_remote_order_numbers is not None:
                    from app.services.supplier_connectors import reconcile_unupdated_vinamilk_snapshots

                    rec_res = reconcile_unupdated_vinamilk_snapshots(
                        db,
                        distributor_code=dist_code,
                        from_date=target_from,
                        to_date=target_to,
                        valid_remote_order_numbers=valid_remote_order_numbers,
                    )
                    reconcile_deleted_orders = int(rec_res.get("deleted_orders") or 0)
                cfg.last_synced_at = datetime.utcnow()
                db.commit()
                n_ord = int(stats["new_orders"])
                u_ord = int(stats["updated_orders"])
                n_ln = int(stats["new_lines"])
                u_ln = int(stats["updated_lines"])
                total_new_orders += n_ord
                total_updated_orders += u_ord
                total_new_lines += n_ln
                total_updated_lines += u_ln
                total_unchanged_lines += int(stats["unchanged_lines"])
                parts: list[str] = []
                if n_ord > 0:
                    parts.append(f"+{n_ord} đơn mới ({n_ln} dòng)")
                if u_ord > 0:
                    parts.append(f"{u_ord} đơn cập nhật ({u_ln} dòng)")
                if reconcile_deleted_orders > 0:
                    parts.append(f"đã xóa {reconcile_deleted_orders} đơn hủy/trả")
                src_msg = (
                    f"{source_name}: {', '.join(parts)}"
                    if parts
                    else f"{source_name}: không có đơn mới hoặc thay đổi ({len(raw_rows)} dòng kiểm tra)."
                )
                job_manager.update_item(
                    job_id,
                    cfg.id,
                    status="SUCCESS",
                    stage="Hoàn tất",
                    raw_rows=len(raw_rows),
                    new_orders=n_ord,
                    updated_orders=u_ord,
                    new_lines=n_ln,
                    updated_lines=u_ln,
                    message=src_msg,
                )
                job_manager.update_progress(
                    job_id,
                    current_step=base_step + 3,
                    message=src_msg,
                    level="success",
                )
            except Exception as src_err:
                db.rollback()
                failed_sources += 1
                err_msg = f"Nguồn {source_name} gặp lỗi: {src_err}"
                job_manager.update_item(
                    job_id,
                    cfg.id,
                    status="FAILED",
                    stage="Lỗi đồng bộ",
                    message=str(src_err),
                )
                job_manager.update_progress(
                    job_id,
                    current_step=base_step + 3,
                    message=err_msg,
                    level="error",
                )

        summary_parts: list[str] = []
        if total_new_orders > 0:
            summary_parts.append(f"+{total_new_orders} đơn mới ({total_new_lines} dòng)")
        if total_updated_orders > 0:
            summary_parts.append(f"{total_updated_orders} đơn cập nhật ({total_updated_lines} dòng)")
        if failed_sources > 0:
            summary_parts.append(f"{failed_sources}/{total_configs} nguồn lỗi")
        final_message = (
            f"Đồng bộ hoàn tất: {', '.join(summary_parts)}."
            if summary_parts
            else "Dữ liệu đã mới nhất — không có đơn hàng mới hoặc thay đổi."
        )
        synced_at_iso = datetime.utcnow().isoformat() + "Z"
        if failed_sources >= total_configs and total_configs > 0:
            job_manager.set_failed(
                job_id,
                f"Đồng bộ thất bại ({failed_sources}/{total_configs} nguồn gặp lỗi). Vui lòng kiểm tra chi tiết từng nguồn NCC.",
            )
        else:
            job_manager.set_success(
                job_id,
                result_summary={
                    "new_orders": total_new_orders,
                    "updated_orders": total_updated_orders,
                    "new_lines": total_new_lines,
                    "updated_lines": total_updated_lines,
                    "unchanged_lines": total_unchanged_lines,
                    "failed_sources": failed_sources,
                    "total_sources": total_configs,
                    "synced_at": synced_at_iso,
                },
                message=final_message,
            )
    except Exception as exc:
        db.rollback()
        job_manager.set_failed(job_id, str(exc))
    finally:
        db.close()


@router.post("/supplier-configs/sync-all-async")
async def sync_all_supplier_configs_async(
    payload: SyncAllSupplierOrdersAsyncRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Kích hoạt đồng bộ tất cả các nguồn NCC đang kích hoạt vào Hàng Đợi Ngầm (Queue) - 0ms."""
    _ensure_user_can_access_supplier_config(current_user, payload.distributor_id)
    target_from = payload.from_date or datetime.utcnow().date()
    target_to = payload.to_date or target_from

    job = job_manager.create_job(
        job_type="SYNC_SUPPLIER_CONFIGS",
        title=f"Đồng bộ đơn hàng NCC ({target_from:%d/%m} → {target_to:%d/%m})",
        total_steps=100,
    )

    asyncio.create_task(
        asyncio.to_thread(
            _run_sync_supplier_configs_worker,
            job.id,
            payload.distributor_id,
            target_from,
            target_to,
        )
    )

    return {
        "job_id": job.id,
        "status": "RUNNING",
        "title": job.title,
        "message": "Đã đưa tiến trình đồng bộ vào hàng đợi xử lý ngầm thành công.",
    }


class ViettelExportRequest(BaseModel):
    order_numbers: list[str]
    mode: str = "AGGREGATED"  # "AGGREGATED" | "SEPARATE"
    default_tax: int = 8
    custom_note: str = ""
    distributor_id: int | None = None


@router.post("/export/viettel-sinvoice")
def export_viettel_sinvoice_endpoint(
    payload: ViettelExportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Xuất file Excel theo đúng định dạng mẫu của Viettel S-Invoice (C26TTD)."""
    from app.services.viettel_sinvoice_exporter import export_orders_to_viettel_sinvoice
    effective_dist_id = payload.distributor_id
    if current_user and current_user.distributor_id:
        effective_dist_id = current_user.distributor_id
    try:
        out = export_orders_to_viettel_sinvoice(
            db=db,
            order_numbers=payload.order_numbers,
            mode=payload.mode,
            default_tax=payload.default_tax,
            custom_note=payload.custom_note,
            distributor_id=effective_dist_id,
        )
        now_str = datetime.now().strftime("%d%m%Y_%H%M%S")
        filename = f"Viettel_SInvoice_{payload.mode}_{now_str}.xls"
        return Response(
            content=out.getvalue(),
            media_type="application/vnd.ms-excel",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Access-Control-Expose-Headers": "Content-Disposition",
            },
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/parse-curl")
def parse_curl_endpoint(
    payload: CurlParseRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Phân tích cURL đã xác thực mà không phản hồi lại thông tin bí mật."""
    parsed = parse_curl_command(payload.curl_command)
    parsed["cookies"] = ""
    parsed["cookies_dict"] = {}
    for key in list(parsed["headers"]):
        if key.lower() in {"authorization", "cookie", "x-api-key"}:
            parsed["headers"][key] = "******"
    return {
        "success": bool(parsed.get("url")),
        "parsed": parsed,
    }


@router.post("/supplier-configs/{config_id}/sync-curl")
def sync_orders_from_curl_command(
    config_id: int,
    payload: SupplierCurlSyncRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Đồng bộ đơn hàng trực tiếp bằng chuỗi lệnh bash cURL từ web Nazzy DMS hoặc NCC bất kỳ.
    Tự động trích xuất cookie phiên và cập nhật cấu hình cho NPP."""
    cfg = db.scalar(
        select(DistributorSupplierConfig)
        .options(selectinload(DistributorSupplierConfig.distributor))
        .where(DistributorSupplierConfig.id == config_id)
    )
    if cfg is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy cấu hình Nhà cung cấp.")
    _ensure_user_can_access_supplier_config(current_user, cfg.distributor_id)

    parsed = parse_curl_command(payload.curl_command)
    if not parsed.get("url"):
        raise HTTPException(status_code=400, detail="Lệnh cURL không hợp lệ: Không tìm thấy URL yêu cầu.")

    # Tự động cập nhật cookie và request config nếu người dùng bật lưu cấu hình
    if payload.save_config:
        if parsed.get("cookies"):
            cfg.session_cookie = encrypt_supplier_secret(parsed["cookies"])
        if parsed.get("url"):
            cfg.api_endpoint_url = parsed["url"]
        cur_req_cfg = dict(cfg.request_config or {})
        for p_key in [
            "groupId",
            "group_id",
            "type",
            "status",
            "pageSize",
            "depotId",
            "dicDepot",
            "saleId",
            "productId",
            "typePayment",
            "lstShopId",
            "orderType",
            "orderSource",
            "priorityCode",
            "lstSaleOrderType",
        ]:
            if p_key in parsed.get("params", {}):
                cur_req_cfg[p_key] = parsed["params"][p_key]
        cfg.request_config = cur_req_cfg
        db.add(cfg)
        db.flush()

    # Xác định khoảng ngày đồng bộ
    target_from = payload.from_date
    target_to = payload.to_date
    for date_fmt in ("%Y/%m/%d", "%d/%m/%Y", "%Y-%m-%d"):
        if not target_from and parsed.get("params", {}).get("fromDate"):
            try:
                target_from = datetime.strptime(str(parsed["params"]["fromDate"]).strip(), date_fmt).date()
            except Exception:
                pass
        if not target_to and parsed.get("params", {}).get("toDate"):
            try:
                target_to = datetime.strptime(str(parsed["params"]["toDate"]).strip(), date_fmt).date()
            except Exception:
                pass

    today = datetime.utcnow().date()
    target_from = target_from or today
    target_to = target_to or target_from

    # Đồng bộ đơn hàng qua connector
    connector = RestApiSupplierConnector()
    raw_rows = connector.fetch_raw_orders(cfg, target_from, target_to)

    dist_code = cfg.distributor.code if cfg.distributor else None
    canonical_orders = DynamicFieldMapper.transform_rows_to_canonical(
        raw_rows=raw_rows,
        supplier_code=cfg.supplier_code,
        field_mapping=cfg.field_mapping or {},
        distributor_code=dist_code,
    )
    saved_lines = persist_canonical_orders_to_snapshots(
        db=db,
        canonical_orders=canonical_orders,
        distributor_code=dist_code,
    )
    cfg.last_synced_at = datetime.utcnow()
    db.commit()

    total_value = sum(
        sum(item.line_total for item in ord_item.items)
        for ord_item in canonical_orders
    )

    return {
        "success": True,
        "supplier_code": cfg.supplier_code,
        "supplier_name": cfg.supplier_name,
        "distributor_code": dist_code,
        "from_date": target_from.isoformat(),
        "to_date": target_to.isoformat(),
        "synced_orders": len(canonical_orders),
        "synced_lines": saved_lines,
        "total_value": total_value,
        "order_numbers": [o.order_number for o in canonical_orders],
        "canonical_preview": [o.model_dump(mode="json") for o in canonical_orders[:5]],
        "message": f"Đồng bộ thành công {len(canonical_orders)} đơn hàng ({saved_lines} dòng sản phẩm) từ {cfg.supplier_name or cfg.supplier_code} cho {dist_code}!",
    }


@router.post("/supplier-configs/{config_id}/upload-excel")
async def upload_supplier_excel_orders(
    config_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Nhập file Excel có tên cột đặc thù của từng NCC -> Ánh xạ qua DynamicFieldMapper -> Lưu đơn chuẩn."""
    cfg = db.scalar(
        select(DistributorSupplierConfig)
        .options(selectinload(DistributorSupplierConfig.distributor))
        .where(DistributorSupplierConfig.id == config_id)
    )
    if cfg is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy cấu hình Nhà cung cấp.")
    _ensure_user_can_access_supplier_config(current_user, cfg.distributor_id)

    content = await file.read()
    dist_code = cfg.distributor.code if cfg.distributor else None
    try:
        canonical_orders = parse_excel_with_dynamic_mapping(
            file_bytes=content,
            config=cfg,
            distributor_code=dist_code,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Không thể đọc file Excel: {exc}") from exc

    saved_lines = persist_canonical_orders_to_snapshots(
        db=db,
        canonical_orders=canonical_orders,
        distributor_code=dist_code,
    )
    cfg.last_synced_at = datetime.utcnow()
    db.commit()

    return {
        "supplier_code": cfg.supplier_code,
        "synced_orders": len(canonical_orders),
        "synced_lines": saved_lines,
        "order_numbers": [o.order_number for o in canonical_orders],
    }


@router.get("/invoice-configs")
def list_invoice_configs(
    distributor_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    _ensure_default_distributors_seeded(db)
    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    stmt = (
        select(DistributorInvoiceConfig)
        .options(selectinload(DistributorInvoiceConfig.distributor))
        .order_by(DistributorInvoiceConfig.distributor_id, DistributorInvoiceConfig.id)
    )
    if effective_dist_id is not None:
        stmt = stmt.where(DistributorInvoiceConfig.distributor_id == effective_dist_id)
    rows = db.scalars(stmt).all()
    return [
        {
            "id": r.id,
            "distributor_id": r.distributor_id,
            "distributor_code": r.distributor.code if r.distributor else "",
            "distributor_name": r.distributor.name if r.distributor else "",
            "config_name": r.config_name,
            "provider": r.provider,
            "api_url": r.api_url or "",
            "app_id": r.app_id or "",
            "username": r.username or "",
            "invoice_template_code": r.invoice_template_code,
            "invoice_series": r.invoice_series,
            "default_vat_rate": r.default_vat_rate,
            "combine_orders": r.combine_orders,
            "promo_handling": r.promo_handling,
            "discount_display": r.discount_display,
            "product_code_source": r.product_code_source,
            "default_payment_method": r.default_payment_method,
            "seller_bank_account": r.seller_bank_account or "",
            "seller_bank_name": r.seller_bank_name or "",
            "form_layout_config": r.form_layout_config or {},
            "auto_sign": r.auto_sign,
            "is_default": r.is_default,
            "status": r.status,
        }
        for r in rows
    ]


@router.post("/invoice-configs")
def create_invoice_config(
    payload: InvoiceConfigUpsertRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    dist = db.get(Distributor, payload.distributor_id)
    if dist is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy Nhà phân phối.")

    if payload.is_default:
        other_configs = db.scalars(
            select(DistributorInvoiceConfig).where(
                DistributorInvoiceConfig.distributor_id == payload.distributor_id
            )
        ).all()
        for oc in other_configs:
            oc.is_default = False

    cfg = DistributorInvoiceConfig(
        distributor_id=payload.distributor_id,
        config_name=payload.config_name.strip(),
        provider=payload.provider.strip().upper(),
        api_url=(payload.api_url or "").strip() or None,
        app_id=(payload.app_id or "").strip() or None,
        username=(payload.username or "").strip() or None,
        encrypted_secret=encrypt_supplier_secret(payload.encrypted_secret),
        invoice_template_code=payload.invoice_template_code.strip(),
        invoice_series=payload.invoice_series.strip().upper(),
        default_vat_rate=payload.default_vat_rate,
        combine_orders=payload.combine_orders,
        promo_handling=payload.promo_handling,
        discount_display=payload.discount_display,
        product_code_source=payload.product_code_source,
        default_payment_method=payload.default_payment_method,
        seller_bank_account=(payload.seller_bank_account or "").strip() or None,
        seller_bank_name=(payload.seller_bank_name or "").strip() or None,
        form_layout_config=payload.form_layout_config or {},
        auto_sign=payload.auto_sign,
        is_default=payload.is_default,
        status=payload.status or "active",
    )
    db.add(cfg)
    db.commit()
    db.refresh(cfg)
    return {"id": cfg.id, "config_name": cfg.config_name, "provider": cfg.provider}


@router.patch("/invoice-configs/{config_id}")
def update_invoice_config(
    config_id: int,
    payload: InvoiceConfigUpsertRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cfg = db.get(DistributorInvoiceConfig, config_id)
    if cfg is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy cấu hình Hóa đơn điện tử.")

    if payload.is_default:
        other_configs = db.scalars(
            select(DistributorInvoiceConfig).where(
                DistributorInvoiceConfig.distributor_id == cfg.distributor_id,
                DistributorInvoiceConfig.id != cfg.id,
            )
        ).all()
        for oc in other_configs:
            oc.is_default = False

    cfg.config_name = payload.config_name.strip()
    cfg.provider = payload.provider.strip().upper()
    cfg.api_url = (payload.api_url or "").strip() or None
    cfg.app_id = (payload.app_id or "").strip() or None
    cfg.username = (payload.username or "").strip() or None
    if payload.encrypted_secret is not None and payload.encrypted_secret.strip() != "":
        cfg.encrypted_secret = encrypt_supplier_secret(payload.encrypted_secret)
    cfg.invoice_template_code = payload.invoice_template_code.strip()
    cfg.invoice_series = payload.invoice_series.strip().upper()
    cfg.default_vat_rate = payload.default_vat_rate
    cfg.combine_orders = payload.combine_orders
    cfg.promo_handling = payload.promo_handling
    cfg.discount_display = payload.discount_display
    cfg.product_code_source = payload.product_code_source
    cfg.default_payment_method = payload.default_payment_method
    cfg.seller_bank_account = (payload.seller_bank_account or "").strip() or None
    cfg.seller_bank_name = (payload.seller_bank_name or "").strip() or None
    cfg.form_layout_config = payload.form_layout_config or {}
    cfg.auto_sign = payload.auto_sign
    cfg.is_default = payload.is_default
    cfg.status = payload.status or "active"
    db.commit()
    return {"id": cfg.id, "config_name": cfg.config_name, "provider": cfg.provider}


@router.delete("/invoice-configs/{config_id}")
def delete_invoice_config(
    config_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    cfg = db.get(DistributorInvoiceConfig, config_id)
    if cfg is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy cấu hình Hóa đơn điện tử.")
    ensure_entity_in_distributor_scope(current_user, cfg.distributor_id)
    db.delete(cfg)
    db.commit()
    return {"deleted": True, "id": config_id}


@router.get("/candidate-orders")
def list_candidate_orders_for_invoicing(
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    supplier_code: str | None = Query(default=None),
    distributor_id: int | None = Query(default=None),
    limit: int = Query(default=300, ge=1, le=2000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    """Liệt kê danh sách đơn hàng từ mọi Nhà cung cấp (Vinamilk, Masan, Unilever...) để chọn xuất HĐĐT."""
    _ensure_default_distributors_seeded(db)
    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    target_dist_code: str | None = None
    if effective_dist_id is not None:
        dist_obj = db.get(Distributor, effective_dist_id)
        if dist_obj:
            target_dist_code = (dist_obj.code or "").strip().upper()

    stmt = select(VinamilkOrderSnapshot).where(
        VinamilkOrderSnapshot.order_number.is_not(None),
        VinamilkOrderSnapshot.product_code.is_not(None),
    )
    if from_date is not None:
        stmt = stmt.where(VinamilkOrderSnapshot.synced_from >= from_date)
    if to_date is not None:
        stmt = stmt.where(VinamilkOrderSnapshot.synced_to <= to_date)
    stmt = stmt.order_by(VinamilkOrderSnapshot.synced_from.desc(), VinamilkOrderSnapshot.id.desc()).limit(limit * 8)

    snaps = db.scalars(stmt).all()

    # Kiểm tra các đơn đã phát hành hóa đơn
    issued_stmt = select(IssuedInvoice).where(IssuedInvoice.status != "CANCELLED")
    if effective_dist_id is not None:
        issued_stmt = issued_stmt.where(IssuedInvoice.distributor_id == effective_dist_id)
    issued_rows = db.scalars(issued_stmt).all()
    invoiced_map: dict[str, dict[str, Any]] = {}
    for inv in issued_rows:
        for ord_num in inv.source_order_numbers or []:
            invoiced_map[ord_num] = {
                "invoice_id": inv.id,
                "invoice_number": inv.invoice_number,
                "invoice_series": inv.invoice_series,
                "provider": inv.provider,
                "status": inv.status,
            }

    grouped: dict[str, list[VinamilkOrderSnapshot]] = defaultdict(list)
    for s in snaps:
        if s.order_number:
            grouped[s.order_number].append(s)

    results: list[dict[str, Any]] = []
    for ord_num, rows in grouped.items():
        first = rows[0]
        raw0 = first.raw_payload if isinstance(first.raw_payload, dict) else {}
        row_dist_code = str(raw0.get("Mã NPP") or "").strip().upper()
        if target_dist_code:
            # Đơn hàng có ghi Mã NPP thì bắt buộc khớp với NPP đang chọn;
            # nếu dữ liệu lịch sử chưa gắn Mã NPP thì mặc định thuộc NPP #1 (NPP-DONGDO)
            if row_dist_code and row_dist_code != target_dist_code:
                continue
            if not row_dist_code and effective_dist_id != 1:
                continue

        sup = str(raw0.get("Nhà cung cấp") or "VINAMILK").upper()
        if supplier_code and sup != supplier_code.upper():
            continue

        total_qty = 0.0
        total_promo = 0.0
        subtotal = 0.0
        discount = 0.0
        for r in rows:
            rw = r.raw_payload if isinstance(r.raw_payload, dict) else {}
            q = float(str(rw.get("Số lượng") or rw.get("quantity") or 0).replace(",", "") or 0)
            p = float(str(rw.get("Số lượng KM") or rw.get("promotionQuantity") or 0).replace(",", "") or 0)
            price = float(str(rw.get("Giá bán") or rw.get("unitPrice") or 0).replace(",", "") or 0)
            val = float(str(rw.get("Giá trị") or rw.get("totalValue") or (q * price)).replace(",", "") or 0)
            ck = float(str(rw.get("Số tiền CK") or rw.get("discountAmount") or 0).replace(",", "") or 0)
            total_qty += q
            total_promo += p
            subtotal += val if val > 0 else (q * price)
            discount += ck
        order_discount = float(
            str(raw0.get("Chiết khấu đơn hàng") or raw0.get("OrderDiscount") or 0)
            .replace(",", "")
            or 0
        )
        discount = max(discount, order_discount)

        inv_info = invoiced_map.get(ord_num)
        results.append(
            {
                "order_number": ord_num,
                "supplier_code": sup,
                "order_date": (first.order_created_date or first.synced_from).isoformat()
                if (first.order_created_date or first.synced_from)
                else "",
                "customer_code": first.customer_code or "",
                "customer_name": first.customer_name or "",
                "customer_tax_code": str(raw0.get("Mã số thuế") or ""),
                "customer_address": str(raw0.get("Địa chỉ") or ""),
                "item_count": len(rows),
                "total_quantity": total_qty,
                "total_promo_quantity": total_promo,
                "subtotal": round(subtotal),
                "discount": round(discount),
                "net_amount": round(max(0.0, subtotal - discount)),
                "invoice_info": inv_info,
            }
        )
        if len(results) >= limit:
            break

    return results


def _resolve_distributor_and_invoice_config(
    db: Session,
    distributor_id: int,
    invoice_config_id: int | None,
) -> tuple[Distributor, DistributorInvoiceConfig]:
    dist = db.get(Distributor, distributor_id)
    if dist is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy Nhà phân phối.")

    if invoice_config_id is not None:
        cfg = db.get(DistributorInvoiceConfig, invoice_config_id)
        if cfg is None or cfg.distributor_id != distributor_id:
            raise HTTPException(status_code=404, detail="Cấu hình Hóa đơn điện tử không thuộc Nhà phân phối này.")
        return dist, cfg

    cfg = db.scalar(
        select(DistributorInvoiceConfig)
        .where(DistributorInvoiceConfig.distributor_id == distributor_id)
        .order_by(DistributorInvoiceConfig.is_default.desc(), DistributorInvoiceConfig.id)
    )
    if cfg is None:
        raise HTTPException(
            status_code=400,
            detail="Nhà phân phối này chưa có cấu hình Hóa đơn điện tử. Vui lòng tạo cấu hình trước.",
        )
    return dist, cfg


@router.post("/preview")
def preview_dynamic_einvoices(
    payload: InvoicePreviewRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Sinh bản xem trước Form Hóa Đơn Điện Tử Động theo đúng cấu hình của Nhà phân phối."""
    dist, cfg = _resolve_distributor_and_invoice_config(db, payload.distributor_id, payload.invoice_config_id)
    docs = InvoiceFormEngine.build_invoice_previews(
        db=db,
        distributor=dist,
        config=cfg,
        order_numbers=payload.order_numbers,
        buyer_override=payload.buyer_override,
    )
    if not docs:
        raise HTTPException(status_code=404, detail="Không tìm thấy dòng sản phẩm nào cho các đơn hàng đã chọn.")

    return {
        "distributor": {"id": dist.id, "code": dist.code, "name": dist.name, "tax_code": dist.tax_code},
        "invoice_config": {
            "id": cfg.id,
            "config_name": cfg.config_name,
            "provider": cfg.provider,
            "invoice_template_code": cfg.invoice_template_code,
            "invoice_series": cfg.invoice_series,
            "combine_orders": cfg.combine_orders,
            "promo_handling": cfg.promo_handling,
            "discount_display": cfg.discount_display,
            "product_code_source": cfg.product_code_source,
        },
        "invoice_count": len(docs),
        "documents": [d.model_dump(mode="json") for d in docs],
    }


@router.post("/issue")
def issue_einvoices(
    payload: InvoiceIssueRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    """Thực hiện tạo nháp hoặc ký số phát hành Hóa đơn điện tử qua cổng Provider của NPP."""
    idem_key = idempotency_key if isinstance(idempotency_key, str) else None
    is_replay, cached_resp, idem_hash = check_idempotency(
        db,
        idem_key,
        "POST:/einvoice/issue",
        payload.model_dump(mode="json"),
        user_id=getattr(current_user, "id", None),
    )
    if is_replay and cached_resp is not None:
        return cached_resp
    if payload.publish_immediately:
        require_sod_permission(
            current_user,
            "einvoice:issue",
            fallback_resource_write="einvoice:write",
            action_label="ký số & phát hành hóa đơn điện tử",
        )
    effective_dist_id = resolve_distributor_scope(
        current_user,
        payload.distributor_id,
        require_for_write=True,
    )
    # Chặn xuất trùng hóa đơn ORIGINAL cho các đơn hàng đã phát hành trước đó
    requested_upper = {
        str(num).strip().upper()
        for num in (payload.order_numbers or [])
        if str(num).strip()
    }
    if requested_upper:
        existing_invs = db.scalars(
            select(IssuedInvoice).where(
                IssuedInvoice.distributor_id == effective_dist_id,
                IssuedInvoice.invoice_type == "ORIGINAL",
                IssuedInvoice.status.notin_(("CANCELLED", "REPLACED")),
            )
        ).all()
        already_issued: set[str] = set()
        for ex in existing_invs:
            for snum in (ex.source_order_numbers or []):
                s_up = str(snum).strip().upper()
                if s_up in requested_upper:
                    already_issued.add(s_up)
        if already_issued:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Các đơn hàng đã được xuất hóa đơn trước đó: {', '.join(sorted(already_issued))}. "
                    "Không thể phát hành trùng; vui lòng dùng chức năng Điều chỉnh/Thay thế hóa đơn."
                ),
            )

    dist, cfg = _resolve_distributor_and_invoice_config(db, effective_dist_id, payload.invoice_config_id)
    docs = InvoiceFormEngine.build_invoice_previews(
        db=db,
        distributor=dist,
        config=cfg,
        order_numbers=payload.order_numbers,
        buyer_override=payload.buyer_override,
    )
    if not docs:
        raise HTTPException(status_code=404, detail="Không tìm thấy dữ liệu đơn hàng để phát hành hóa đơn.")

    provider_impl = get_einvoice_provider(cfg.provider)
    created_invoices: list[dict[str, Any]] = []

    for doc in docs:
        from app.services.accounting_period_service import ensure_period_not_locked
        ensure_period_not_locked(
            db,
            getattr(doc, "invoice_date", None) or date.today(),
            distributor_id=dist.id,
            company_id=doc.seller_company_id,
            action_label="phát hành hóa đơn điện tử",
        )
        from app.services.einvoice_gateway import (
            DuplicateInvoiceOrderError,
            ensure_orders_not_already_invoiced,
            register_invoice_order_links,
        )
        try:
            ensure_orders_not_already_invoiced(db, dist.id, doc.source_order_numbers)
        except DuplicateInvoiceOrderError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        try:
            issue_res = provider_impl.issue_invoice(
                doc=doc,
                config=cfg,
                publish_immediately=payload.publish_immediately,
            )
        except MockEInvoiceBlockedError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except IntrustEInvoiceError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        inv = IssuedInvoice(
            distributor_id=dist.id,
            invoice_config_id=cfg.id,
            seller_company_id=doc.seller_company_id,
            seller_tax_code=doc.seller_tax_code or dist.tax_code,
            provider=cfg.provider,
            invoice_template_code=issue_res.get("invoice_template_code") or cfg.invoice_template_code,
            invoice_series=issue_res.get("invoice_series") or cfg.invoice_series,
            invoice_number=issue_res.get("invoice_number"),
            tax_authority_code=issue_res.get("tax_authority_code"),
            transaction_id=issue_res.get("transaction_id"),
            other_id=issue_res.get("other_id"),
            external_invoice_id=issue_res.get("external_invoice_id"),
            verify_code=issue_res.get("verify_code"),
            link_pdf_file=issue_res.get("link_pdf_file"),
            provider_status=issue_res.get("provider_status"),
            provider_error=issue_res.get("provider_error"),
            status=issue_res.get("status", "ISSUED"),
            supplier_code=doc.supplier_code,
            source_order_numbers=doc.source_order_numbers,
            buyer_code=doc.buyer_code,
            buyer_name=doc.buyer_name,
            buyer_legal_name=doc.buyer_legal_name,
            buyer_tax_code=doc.buyer_tax_code,
            buyer_address=doc.buyer_address,
            payment_method=doc.payment_method,
            subtotal_before_tax=doc.subtotal_before_tax,
            discount_amount=doc.discount_amount,
            vat_rate=doc.vat_rate,
            vat_amount=doc.vat_amount,
            total_payment=doc.total_payment,
            amount_in_words=doc.amount_in_words,
            note=doc.note,
            provider_payload=issue_res.get("provider_payload", {}),
            provider_response=issue_res,
            issued_by=current_user.username if current_user else "admin",
            issued_at=datetime.utcnow() if payload.publish_immediately else None,
        )
        db.add(inv)
        db.flush()
        try:
            register_invoice_order_links(db, dist.id, inv.id, doc.source_order_numbers)
        except DuplicateInvoiceOrderError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        for line in doc.items:
            db.add(
                IssuedInvoiceItem(
                    invoice_id=inv.id,
                    line_number=line.line_number,
                    item_type=line.item_type,
                    product_code=line.product_code,
                    product_name=line.product_name,
                    unit_name=line.unit_name,
                    quantity=line.quantity,
                    unit_price=line.unit_price,
                    discount_rate=line.discount_rate,
                    discount_amount=line.discount_amount,
                    amount_before_tax=line.amount_before_tax,
                    vat_rate=line.vat_rate,
                    vat_amount=line.vat_amount,
                    total_amount=line.total_amount,
                    source_order_number=line.source_order_number,
                    source_sku=line.source_sku or line.product_code,
                    source_quantity=line.source_quantity if line.source_quantity is not None else line.quantity,
                    source_unit=line.source_unit or line.unit_name,
                    conversion_ratio=line.conversion_ratio,
                )
            )

        # Đồng bộ ngược trạng thái đã xuất HĐĐT sang DeliveryRequestOrder để hook trả hàng tự gắn cờ ADJUSTMENT_REQUIRED
        if doc.source_order_numbers:
            from app.models.inventory import DeliveryRequestOrder
            src_upper = [str(n).strip().upper() for n in doc.source_order_numbers if str(n).strip()]
            if src_upper:
                matched_dros = db.scalars(
                    select(DeliveryRequestOrder).where(
                        func.upper(DeliveryRequestOrder.order_number).in_(src_upper)
                    )
                ).all()
                for dro in matched_dros:
                    dro.einvoice_status = "ISSUED"
                    dro.issued_invoice_id = inv.id

        created_invoices.append(
            {
                "id": inv.id,
                "provider": inv.provider,
                "invoice_template_code": inv.invoice_template_code,
                "invoice_series": inv.invoice_series,
                "invoice_number": inv.invoice_number,
                "tax_authority_code": inv.tax_authority_code,
                "transaction_id": inv.transaction_id,
                "status": inv.status,
                "source_order_numbers": inv.source_order_numbers,
                "buyer_name": inv.buyer_name,
                "total_payment": float(inv.total_payment),
            }
        )

    db.commit()
    result_payload = {
        "issued_count": len(created_invoices),
        "invoices": created_invoices,
    }
    store_idempotency(
        db,
        idem_key,
        "POST:/einvoice/issue",
        idem_hash,
        result_payload,
        status_code=200,
        user_id=getattr(current_user, "id", None),
    )
    return result_payload


@router.get("/adjustment-required")
def list_adjustment_required_orders(
    distributor_id: int | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    """Danh sách đơn hàng đã xuất HĐĐT nhưng phát sinh trả hàng sau xuất HĐ (cần xuất HĐ điều chỉnh giảm NĐ 123)."""
    from app.models.inventory import DeliveryRequest, DeliveryRequestOrder

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    stmt = (
        select(DeliveryRequestOrder)
        .where(DeliveryRequestOrder.einvoice_status == "ADJUSTMENT_REQUIRED")
    )
    if effective_dist_id is not None:
        stmt = (
            stmt.outerjoin(IssuedInvoice, IssuedInvoice.id == DeliveryRequestOrder.issued_invoice_id)
            .outerjoin(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
            .where(
                (IssuedInvoice.distributor_id == effective_dist_id)
                | (DeliveryRequest.distributor_id == effective_dist_id)
            )
        )
    rows = db.scalars(stmt.order_by(DeliveryRequestOrder.id.desc()).limit(limit)).all()
    return [
        {
            "order_id": r.id,
            "delivery_request_id": r.delivery_request_id,
            "order_number": r.order_number,
            "customer_code": r.customer_code,
            "customer_name": r.customer_name,
            "amount": float(r.amount or 0),
            "returned_amount": float(r.returned_amount or 0),
            "net_amount": float(r.net_amount) if r.net_amount is not None else float(r.amount or 0),
            "einvoice_status": r.einvoice_status,
            "issued_invoice_id": r.issued_invoice_id,
        }
        for r in rows
    ]


@router.get("/issued")
def list_issued_invoices(
    distributor_id: int | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    _ensure_default_distributors_seeded(db)
    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    stmt = (
        select(IssuedInvoice)
        .options(selectinload(IssuedInvoice.distributor), selectinload(IssuedInvoice.items))
        .order_by(IssuedInvoice.id.desc())
        .limit(limit)
    )
    if effective_dist_id is not None:
        stmt = stmt.where(IssuedInvoice.distributor_id == effective_dist_id)
    rows = db.scalars(stmt).all()
    return [
        {
            "id": r.id,
            "distributor_id": r.distributor_id,
            "distributor_code": r.distributor.code if r.distributor else "",
            "distributor_name": r.distributor.name if r.distributor else "",
            "provider": r.provider,
            "invoice_template_code": r.invoice_template_code,
            "invoice_series": r.invoice_series,
            "invoice_number": r.invoice_number or "NHÁP",
            "tax_authority_code": r.tax_authority_code or "",
            "transaction_id": r.transaction_id or "",
            "other_id": r.other_id or "",
            "verify_code": r.verify_code or "",
            "link_pdf_file": r.link_pdf_file or "",
            "provider_status": r.provider_status or "",
            "provider_error": r.provider_error or "",
            "status": r.status,
            "seller_company_id": r.seller_company_id,
            "seller_tax_code": r.seller_tax_code or "",
            "invoice_type": r.invoice_type or "ORIGINAL",
            "parent_invoice_id": r.parent_invoice_id,
            "adjustment_reason": r.adjustment_reason or "",
            "return_reference": r.return_reference or "",
            "supplier_code": r.supplier_code or "VINAMILK",
            "source_order_numbers": r.source_order_numbers or [],
            "buyer_code": r.buyer_code or "",
            "buyer_name": r.buyer_name,
            "buyer_legal_name": r.buyer_legal_name or "",
            "buyer_tax_code": r.buyer_tax_code or "",
            "buyer_address": r.buyer_address or "",
            "payment_method": r.payment_method,
            "subtotal_before_tax": float(r.subtotal_before_tax or 0),
            "discount_amount": float(r.discount_amount or 0),
            "vat_rate": r.vat_rate,
            "vat_amount": float(r.vat_amount or 0),
            "total_payment": float(r.total_payment or 0),
            "amount_in_words": r.amount_in_words or "",
            "note": r.note or "",
            "issued_by": r.issued_by or "",
            "issued_at": r.issued_at.isoformat() if r.issued_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "provider_payload": r.provider_payload or {},
            "items": [
                {
                    "id": it.id,
                    "line_number": it.line_number,
                    "item_type": it.item_type,
                    "product_code": it.product_code,
                    "product_name": it.product_name,
                    "unit_name": it.unit_name,
                    "quantity": it.quantity,
                    "unit_price": float(it.unit_price or 0),
                    "discount_rate": it.discount_rate,
                    "discount_amount": float(it.discount_amount or 0),
                    "amount_before_tax": float(it.amount_before_tax or 0),
                    "vat_rate": it.vat_rate,
                    "vat_amount": float(it.vat_amount or 0),
                    "total_amount": float(it.total_amount or 0),
                    "source_order_number": it.source_order_number,
                    "source_sku": it.source_sku,
                    "source_quantity": it.source_quantity,
                    "source_unit": it.source_unit,
                    "conversion_ratio": it.conversion_ratio,
                }
                for it in r.items
            ],
        }
        for r in rows
    ]


class AdjustOrReplaceItemIn(BaseModel):
    parent_item_id: int | None = None
    product_code: str
    product_name: str | None = None
    unit_name: str | None = None
    quantity: float
    unit_price: float | None = None
    vat_rate: float | None = None
    amount_before_tax: float | None = None


class AdjustOrReplaceInvoiceRequest(BaseModel):
    mode: str = Field(default="ADJUSTMENT")  # ADJUSTMENT | REPLACEMENT
    reason: str
    return_reference: str | None = None
    items: list[AdjustOrReplaceItemIn]
    adjustment_reason_code: str | None = None
    doc_relate_symbol: str | None = None
    doc_relate_date: str | None = None
    push_to_intrust: bool = False
    publish_immediately: bool = False


@router.get("/tax-inventory")
def get_tax_inventory_by_mst(
    distributor_id: int | None = Query(default=None),
    company_tax_code: str | None = Query(default=None),
    search: str | None = Query(default=None),
    only_negative: bool = Query(default=False),
    status_filter: str | None = Query(default=None),
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    include_draft: bool = Query(default=True),
    low_threshold: float = Query(default=5.0, ge=0),
    group_by: str = Query(default="MST_SKU"),  # MST_SKU | NPP_SKU
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=0, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Sổ Nhập – Xuất – Tồn Thuế (mặc định tách chi tiết theo từng cặp MST × Mã SP xuất HĐ)."""
    from app.services.tax_inventory_service import compute_tax_inventory_by_mst

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    data = compute_tax_inventory_by_mst(
        db,
        distributor_id=effective_dist_id,
        company_tax_code=company_tax_code,
        search=search,
        only_negative=only_negative,
        status_filter=status_filter,
        from_date=from_date,
        to_date=to_date,
        include_draft=include_draft,
        low_threshold=low_threshold,
        group_by=group_by,
        page=page,
        page_size=page_size,
    )
    return {
        "group_by": data["group_by"],
        "summary": data["summary"],
        "data_quality": data["data_quality"],
        "pagination": data["pagination"],
        "available_msts": data["available_msts"],
        "items": data["items"],
    }


@router.get("/tax-inventory/card")
def get_tax_inventory_card(
    tax_code: str = Query(..., min_length=1),
    sku: str = Query(..., min_length=1),
    distributor_id: int | None = Query(default=None),
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    include_draft: bool = Query(default=True),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Thẻ kho thuế chi tiết (Sổ chi tiết N-X-T theo trục thời gian) cho 1 cặp (MST, SKU)."""
    from app.services.tax_inventory_service import get_tax_inventory_card_detail

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    try:
        return get_tax_inventory_card_detail(
            db,
            tax_code=tax_code,
            sku=sku,
            distributor_id=effective_dist_id,
            from_date=from_date,
            to_date=to_date,
            include_draft=include_draft,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/tax-inventory/export")
def export_tax_inventory_by_mst(
    distributor_id: int | None = Query(default=None),
    company_tax_code: str | None = Query(default=None),
    search: str | None = Query(default=None),
    only_negative: bool = Query(default=False),
    status_filter: str | None = Query(default=None),
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    include_draft: bool = Query(default=True),
    low_threshold: float = Query(default=5.0, ge=0),
    group_by: str = Query(default="MST_SKU"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Xuất file Excel (.xlsx) Sổ Nhập – Xuất – Tồn Thuế."""
    from app.services.tax_inventory_service import (
        compute_tax_inventory_by_mst,
        export_tax_inventory_excel,
    )

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    data = compute_tax_inventory_by_mst(
        db,
        distributor_id=effective_dist_id,
        company_tax_code=company_tax_code,
        search=search,
        only_negative=only_negative,
        status_filter=status_filter,
        from_date=from_date,
        to_date=to_date,
        include_draft=include_draft,
        low_threshold=low_threshold,
        group_by=group_by,
        page=1,
        page_size=0,
    )
    buf = export_tax_inventory_excel(data)
    mst_suffix = f"_{company_tax_code.strip()}" if company_tax_code and company_tax_code.strip() else ""
    filename = f"So_Ton_Kho_Thue{mst_suffix}_{datetime.utcnow().strftime('%Y%m%d')}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/tax-inventory/sku-mapping-explanation/export")
def export_tax_sku_mapping_explanation(
    distributor_id: int | None = Query(default=None),
    company_tax_code: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Xuất file Excel Bảng Giải Trình Ánh Xạ & Quy Đổi Mã Hàng, Tên Hàng Đầu Vào – Đầu Ra phục vụ quyết toán thuế."""
    from app.services.tax_inventory_service import export_sku_mapping_explanation_excel

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    buf = export_sku_mapping_explanation_excel(
        db,
        distributor_id=effective_dist_id,
        company_tax_code=company_tax_code,
    )
    filename = f"Bang_Giai_Trinh_Anh_Xa_Ma_Hang_Thue_{datetime.utcnow().strftime('%Y%m%d')}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/tax-inventory/daily")
def get_daily_tax_inventory(
    sku: str = Query(..., min_length=1),
    from_date: date = Query(...),
    to_date: date = Query(...),
    tax_code: str | None = Query(default=None),
    distributor_id: int | None = Query(default=None),
    include_draft: bool = Query(default=True),
    only_active_days: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Nhật ký Nhập – Xuất – Tồn Thuế theo từng ngày cho 1 Mã SP nội bộ NPP (hoặc 1 cặp MST + SKU)."""
    from app.services.tax_inventory_service import get_daily_tax_inventory_ledger

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    try:
        return get_daily_tax_inventory_ledger(
            db,
            sku=sku,
            from_date=from_date,
            to_date=to_date,
            tax_code=tax_code,
            distributor_id=effective_dist_id,
            include_draft=include_draft,
            only_active_days=only_active_days,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/tax-inventory/daily/export")
def export_daily_tax_inventory(
    sku: str = Query(..., min_length=1),
    from_date: date = Query(...),
    to_date: date = Query(...),
    tax_code: str | None = Query(default=None),
    distributor_id: int | None = Query(default=None),
    include_draft: bool = Query(default=True),
    only_active_days: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Xuất file Excel Nhật ký Nhập – Xuất – Tồn Thuế theo từng ngày."""
    from app.services.tax_inventory_service import (
        export_daily_tax_inventory_excel,
        get_daily_tax_inventory_ledger,
    )

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    try:
        daily_data = get_daily_tax_inventory_ledger(
            db,
            sku=sku,
            from_date=from_date,
            to_date=to_date,
            tax_code=tax_code,
            distributor_id=effective_dist_id,
            include_draft=include_draft,
            only_active_days=only_active_days,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    buf = export_daily_tax_inventory_excel(daily_data)
    filename = f"Nhat_Ky_NXT_Ngay_{sku.strip()}_{from_date.isoformat()}_{to_date.isoformat()}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


class OpeningBalanceUpsertIn(BaseModel):
    distributor_id: int | None = None
    tax_code: str
    sku: str
    as_of_date: date
    opening_qty: float
    opening_amount: float = 0.0
    product_name: str | None = None
    unit_name: str | None = None
    note: str | None = None


class MapUnmappedSkuIn(BaseModel):
    sku: str
    apply_same_name: bool = True


@router.get("/tax-inventory/opening-balances")
def get_tax_opening_balances(
    distributor_id: int | None = Query(default=None),
    tax_code: str | None = Query(default=None),
    search: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    from app.services.tax_inventory_service import list_opening_balances

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    return list_opening_balances(
        db,
        distributor_id=effective_dist_id,
        tax_code=tax_code,
        search=search,
    )


@router.post("/tax-inventory/opening-balances")
def save_tax_opening_balance(
    payload: OpeningBalanceUpsertIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.tax_inventory_service import upsert_opening_balance

    effective_dist_id = _enforce_user_distributor_scope(current_user, payload.distributor_id)
    try:
        row = upsert_opening_balance(
            db,
            distributor_id=effective_dist_id,
            tax_code=payload.tax_code,
            sku=payload.sku,
            as_of_date=payload.as_of_date,
            opening_qty=payload.opening_qty,
            opening_amount=payload.opening_amount,
            product_name=payload.product_name,
            unit_name=payload.unit_name,
            note=payload.note,
            updated_by=getattr(current_user, "username", None) or "ADMIN",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "id": row.id,
        "tax_code": row.tax_code,
        "sku": row.sku,
        "as_of_date": row.as_of_date.isoformat(),
        "opening_qty": float(row.opening_qty or 0),
        "opening_amount": float(row.opening_amount or 0),
    }


@router.delete("/tax-inventory/opening-balances/{balance_id}")
def delete_tax_opening_balance(
    balance_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.models.multi_tenant_invoice import TaxInventoryOpeningBalance

    row = db.get(TaxInventoryOpeningBalance, balance_id)
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy bản ghi tồn đầu kỳ.")
    if row.distributor_id is not None:
        _enforce_user_distributor_scope(current_user, row.distributor_id)
    db.delete(row)
    db.commit()
    return {"ok": True}


@router.get("/tax-inventory/opening-balances/template")
def download_opening_balance_template(
    current_user: User = Depends(get_current_user),
):
    from app.services.tax_inventory_service import build_opening_balance_template_excel

    buf = build_opening_balance_template_excel()
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="Mau_Ton_Dau_Ky_Thue_MST.xlsx"'},
    )


@router.post("/tax-inventory/opening-balances/import-excel")
async def import_tax_opening_balances_excel(
    file: UploadFile = File(...),
    distributor_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.tax_inventory_service import import_opening_balances_excel

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="File Excel trống.")
    try:
        return import_opening_balances_excel(
            db,
            file_bytes=content,
            distributor_id=effective_dist_id,
            updated_by=getattr(current_user, "username", None) or "ADMIN",
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Lỗi đọc file Excel: {exc}") from exc


@router.get("/tax-inventory/unmapped-items")
def get_unmapped_tax_purchase_items(
    distributor_id: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    from app.services.tax_inventory_service import list_unmapped_purchase_items

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    return list_unmapped_purchase_items(db, distributor_id=effective_dist_id, limit=limit)


@router.patch("/tax-inventory/unmapped-items/{item_id}/map-sku")
def map_unmapped_tax_purchase_item(
    item_id: int,
    payload: MapUnmappedSkuIn,
    distributor_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.tax_inventory_service import map_unmapped_purchase_item_sku

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    try:
        return map_unmapped_purchase_item_sku(
            db,
            item_id=item_id,
            sku=payload.sku,
            distributor_id=effective_dist_id,
            apply_same_name=payload.apply_same_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class CqtUnitConversionIn(BaseModel):
    cqt_sku: str = Field(..., min_length=1, max_length=100)
    cqt_unit: str = Field(..., min_length=1, max_length=60)
    conversion_num: int = Field(..., ge=1, le=100000)
    conversion_den: int = Field(default=1, ge=1, le=100000)
    company_id: int | None = None
    invoice_product_id: int | None = None
    cqt_name: str | None = None


@router.get("/tax-inventory/cqt-unit-mismatches")
def get_cqt_unit_mismatches(
    distributor_id: int | None = Query(default=None),
    include_configured: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    """Liệt kê các cặp (SKU CQT, ĐVT CQT) lệch ĐVT so với ĐVT nhỏ nhất SP XHĐ cần khai báo hệ số quy đổi."""
    from app.services.tax_inventory_service import list_cqt_unit_mismatches

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    return list_cqt_unit_mismatches(
        db,
        distributor_id=effective_dist_id,
        include_configured=include_configured,
    )


@router.put("/tax-inventory/cqt-unit-conversion")
def save_cqt_unit_conversion(
    payload: CqtUnitConversionIn,
    distributor_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Lưu hệ số quy đổi ĐVT CQT -> ĐVT nhỏ nhất SP XHĐ (VD: 1 Thùng = 24 Chai)."""
    from app.services.tax_inventory_service import upsert_cqt_unit_conversion

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    try:
        return upsert_cqt_unit_conversion(
            db,
            cqt_sku=payload.cqt_sku,
            cqt_unit=payload.cqt_unit,
            conversion_num=payload.conversion_num,
            conversion_den=payload.conversion_den,
            company_id=payload.company_id,
            distributor_id=effective_dist_id,
            invoice_product_id=payload.invoice_product_id,
            cqt_name=payload.cqt_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/issued/{invoice_id}/cancel-draft")
def cancel_draft_issued_invoice(
    invoice_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Hủy bản hóa đơn NHÁP (DRAFT) hoặc lỗi chưa cấp mã (ERROR) trên DMS và nhả khóa đơn hàng để cho phép xuất lại."""
    from app.services.einvoice_gateway import release_invoice_order_links

    inv = db.get(IssuedInvoice, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy hóa đơn cần hủy nháp.")
    ensure_entity_in_distributor_scope(current_user, inv.distributor_id)

    current_status = (inv.status or "").upper()
    provider_status = (inv.provider_status or "").upper()
    if provider_status in {"DMS_ISSUING", "DMS_ISSUE_UNCERTAIN"}:
        raise HTTPException(
            status_code=409,
            detail=(
                "Hóa đơn đang phát hành hoặc chưa xác định kết quả ở Intrust. "
                "Không thể hủy/nhả khóa đơn cho đến khi đối soát trên Intrust hoàn tất."
            ),
        )
    if current_status == "CANCELLED":
        release_invoice_order_links(db, inv.id)
        db.commit()
        return {
            "status": "success",
            "invoice_id": inv.id,
            "new_status": inv.status,
            "released_orders": list(inv.source_order_numbers or []),
            "message": "Hóa đơn nháp này đã được hủy trước đó.",
        }

    if current_status not in {"DRAFT", "ERROR"} or (inv.tax_authority_code or "").strip():
        raise HTTPException(
            status_code=400,
            detail=(
                "Chỉ được phép hủy nháp các hóa đơn ở trạng thái NHÁP (DRAFT) hoặc Lỗi (ERROR) chưa có mã CQT. "
                "Với hóa đơn đã phát hành, vui lòng dùng chức năng Điều chỉnh / Thay thế theo NĐ 123."
            ),
        )

    inv.status = "CANCELLED"
    actor = getattr(current_user, "username", None) or "admin"
    cancel_tag = f"[Hủy nháp bởi {actor} lúc {datetime.utcnow().strftime('%Y-%m-%d %H:%M')}]"
    inv.note = f"{inv.note} | {cancel_tag}".strip(" |") if inv.note else cancel_tag
    release_invoice_order_links(db, inv.id)
    db.add(inv)
    db.commit()

    return {
        "status": "success",
        "invoice_id": inv.id,
        "new_status": inv.status,
        "released_orders": list(inv.source_order_numbers or []),
        "message": (
            f"Đã hủy hóa đơn nháp #{inv.id} và nhả khóa {len(inv.source_order_numbers or [])} đơn hàng về trạng thái Chờ xuất."
        ),
    }


@router.post("/issued/{invoice_id}/adjust-or-replace")
def adjust_or_replace_issued_invoice(
    invoice_id: int,
    payload: AdjustOrReplaceInvoiceRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Lập Hóa đơn Điều chỉnh giảm (ADJUSTMENT) hoặc Thay thế (REPLACEMENT) khi có trả hàng theo NĐ 123."""
    from app.services.tax_inventory_service import create_adjustment_or_replacement_invoice

    parent = db.scalar(
        select(IssuedInvoice)
        .options(selectinload(IssuedInvoice.items))
        .where(IssuedInvoice.id == invoice_id)
    )
    if not parent:
        raise HTTPException(status_code=404, detail="Không tìm thấy hóa đơn gốc.")
    ensure_entity_in_distributor_scope(current_user, parent.distributor_id)
    require_sod_permission(
        current_user,
        "einvoice:cancel_adjust",
        fallback_resource_write="einvoice:write",
        action_label="điều chỉnh/thay thế hóa đơn điện tử",
    )
    from app.services.accounting_period_service import ensure_period_not_locked

    ensure_period_not_locked(
        db,
        parent.issued_at or parent.created_at,
        distributor_id=parent.distributor_id,
        action_label="điều chỉnh/thay thế hóa đơn điện tử",
    )

    try:
        new_inv = create_adjustment_or_replacement_invoice(
            db,
            parent_invoice=parent,
            mode=payload.mode,
            reason=payload.reason,
            items_payload=[it.model_dump() for it in payload.items],
            return_reference=payload.return_reference,
            issued_by=getattr(current_user, "username", None) or getattr(current_user, "email", None) or "ADMIN",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    intrust_pushed = False
    intrust_error: str | None = None
    if payload.push_to_intrust:
        if (parent.provider or "").upper() != "INTRUST":
            raise HTTPException(
                status_code=400,
                detail="Hóa đơn gốc không thuộc nhà cung cấp IntrustDSS nên không thể đẩy điều chỉnh/thay thế sang IntrustDSS.",
            )
        origin_id = (parent.external_invoice_id or "").strip()
        if not origin_id:
            raise HTTPException(
                status_code=400,
                detail="Hóa đơn gốc chưa có ID hóa đơn trên IntrustDSS (origin_id). Vui lòng đồng bộ trạng thái IntrustDSS trước.",
            )
        reason_code = (payload.adjustment_reason_code or "").strip()
        if not reason_code:
            raise HTTPException(
                status_code=400,
                detail="Bắt buộc chọn Mã lý do điều chỉnh/thay thế (Phụ lục XVII QĐ 1233) khi đẩy sang IntrustDSS.",
            )

        cfg = db.get(DistributorInvoiceConfig, parent.invoice_config_id) if parent.invoice_config_id else None
        if cfg is None or (cfg.provider or "").upper() != "INTRUST":
            cfg = db.scalar(
                select(DistributorInvoiceConfig)
                .where(
                    DistributorInvoiceConfig.distributor_id == parent.distributor_id,
                    func.upper(DistributorInvoiceConfig.provider) == "INTRUST",
                    DistributorInvoiceConfig.status == "active",
                )
                .order_by(DistributorInvoiceConfig.is_default.desc(), DistributorInvoiceConfig.id.desc())
            )
        if cfg is None:
            raise HTTPException(status_code=400, detail="Không tìm thấy cấu hình cổng IntrustDSS cho NPP này.")

        dist = db.get(Distributor, parent.distributor_id)
        from app.services.einvoice_gateway import (
            IntrustEInvoiceProvider,
            PreviewInvoiceDocument,
            PreviewInvoiceLine,
            number_to_vietnamese_words,
        )

        new_inv_items = list(
            db.scalars(
                select(IssuedInvoiceItem)
                .where(IssuedInvoiceItem.issued_invoice_id == new_inv.id)
                .order_by(IssuedInvoiceItem.line_number.asc(), IssuedInvoiceItem.id.asc())
            ).all()
        )
        preview_lines = [
            PreviewInvoiceLine(
                line_number=it.line_number or idx,
                item_type="NORMAL",
                product_code=it.product_code or "",
                product_name=it.product_name or "Hàng hóa",
                unit_name=it.unit_name or "Đơn vị",
                quantity=float(it.quantity or 0.0),
                unit_price=float(it.unit_price or 0.0),
                discount_rate=0.0,
                discount_amount=0.0,
                amount_before_tax=float(it.amount_before_tax or 0.0),
                vat_rate=float(it.vat_rate if it.vat_rate is not None else (cfg.default_vat_rate or 8.0)),
                vat_amount=float(it.vat_amount or 0.0),
                total_amount=float(it.total_amount or 0.0),
            )
            for idx, it in enumerate(new_inv_items, start=1)
        ]

        adj_type = 5 if (payload.mode or "").upper() == "ADJUSTMENT" else 3
        total_pay = float(new_inv.total_payment or 0.0)
        doc = PreviewInvoiceDocument(
            distributor_id=parent.distributor_id,
            distributor_code=dist.code if dist else "",
            distributor_name=dist.name if dist else "",
            seller_company_id=parent.seller_company_id,
            seller_tax_code=(parent.seller_tax_code or (dist.tax_code if dist else "") or "").strip(),
            seller_address=(dist.address if dist else "") or "",
            seller_phone=(dist.phone if dist else "") or "",
            seller_bank_account=cfg.seller_bank_account or "",
            seller_bank_name=cfg.seller_bank_name or "",
            invoice_config_id=cfg.id,
            provider="INTRUST",
            invoice_template_code=parent.invoice_template_code or cfg.invoice_template_code,
            invoice_series=parent.invoice_series or cfg.invoice_series,
            supplier_code=parent.supplier_code or "DMS",
            source_order_numbers=list(parent.source_order_numbers or []),
            buyer_code=parent.buyer_code or "",
            buyer_name=parent.buyer_name or "Khách lẻ",
            buyer_legal_name=parent.buyer_legal_name or parent.buyer_name or "",
            buyer_tax_code=parent.buyer_tax_code or "",
            buyer_address=parent.buyer_address or "Việt Nam",
            buyer_email=parent.buyer_email or "",
            payment_method=parent.payment_method or cfg.default_payment_method or "TM/CK",
            subtotal_before_tax=float(new_inv.subtotal_before_tax or 0.0),
            discount_amount=0.0,
            vat_rate=float(parent.vat_rate or cfg.default_vat_rate or 8.0),
            vat_amount=float(new_inv.vat_amount or 0.0),
            total_payment=total_pay,
            amount_in_words=number_to_vietnamese_words(abs(total_pay)),
            note=new_inv.note or payload.reason,
            adjustment_type=adj_type,
            origin_id=origin_id,
            adjustment_reason_code=reason_code,
            destroy_reason=payload.reason.strip(),
            doc_relate_symbol=payload.doc_relate_symbol,
            doc_relate_date=payload.doc_relate_date,
            items=preview_lines,
        )

        try:
            issue_res = IntrustEInvoiceProvider().issue_invoice(
                doc=doc,
                config=cfg,
                publish_immediately=payload.publish_immediately,
            )
            new_inv.provider = "INTRUST"
            new_inv.invoice_config_id = cfg.id
            new_inv.invoice_template_code = issue_res.get("invoice_template_code") or new_inv.invoice_template_code
            new_inv.invoice_series = issue_res.get("invoice_series") or new_inv.invoice_series
            new_inv.invoice_number = issue_res.get("invoice_number") or new_inv.invoice_number
            new_inv.tax_authority_code = issue_res.get("tax_authority_code")
            new_inv.transaction_id = issue_res.get("transaction_id")
            new_inv.other_id = issue_res.get("other_id")
            new_inv.external_invoice_id = issue_res.get("external_invoice_id")
            new_inv.verify_code = issue_res.get("verify_code")
            new_inv.link_pdf_file = issue_res.get("link_pdf_file")
            new_inv.provider_status = issue_res.get("provider_status")
            new_inv.status = issue_res.get("status", "ISSUED" if payload.publish_immediately else "DRAFT")
            new_inv.provider_payload = issue_res.get("provider_payload", {})
            new_inv.provider_response = issue_res
            if payload.publish_immediately:
                new_inv.issued_at = datetime.utcnow()
            db.add(new_inv)
            db.commit()
            intrust_pushed = True
        except IntrustEInvoiceError as exc:
            intrust_error = str(exc)
            raise HTTPException(status_code=502, detail=f"Đã lưu nháp nội bộ #{new_inv.id}, nhưng đẩy sang IntrustDSS thất bại: {intrust_error}") from exc

    return {
        "ok": True,
        "id": new_inv.id,
        "invoice_type": new_inv.invoice_type,
        "parent_invoice_id": new_inv.parent_invoice_id,
        "parent_status": parent.status,
        "status": new_inv.status,
        "invoice_number": new_inv.invoice_number,
        "provider_status": new_inv.provider_status,
        "intrust_pushed": intrust_pushed,
        "subtotal_before_tax": float(new_inv.subtotal_before_tax or 0),
        "vat_amount": float(new_inv.vat_amount or 0),
        "total_payment": float(new_inv.total_payment or 0),
        "note": new_inv.note or "",
    }


# ==============================================================================
# HÓA ĐƠN ĐIỆN TỬ MUA VÀO (TỔNG CỤC THUẾ - hoadondientu.gdt.gov.vn)
# ==============================================================================


class GdtAuthRequest(BaseModel):
    distributor_id: int
    credential_id: int | None = None
    username: str
    password: str | None = None
    ckey: str | None = None
    cvalue: str | None = None
    manual_bearer_token: str | None = None


class GdtSyncPurchaseRequest(BaseModel):
    distributor_id: int
    tax_credential_id: int | None = None
    from_date: date
    to_date: date


class GdtInteractiveLoginSyncRequest(BaseModel):
    distributor_id: int
    tax_credential_id: int | None = None
    from_date: date
    to_date: date
    username: str | None = None
    password: str | None = None


def _inspect_gdt_bearer_token(
    bearer_token: str | None,
    token_updated_at: datetime | None,
) -> dict[str, Any]:
    """Giải mã hạn sử dụng (exp) từ JWT Bearer Token Cổng Thuế GDT (fallback token_updated_at + 24h)."""
    import base64
    import json as _json
    from datetime import timedelta, timezone

    raw = (bearer_token or "").strip()
    if not raw:
        return {
            "token_status": "MISSING",
            "token_is_expired": False,
            "token_expires_at": None,
            "token_remaining_seconds": None,
        }

    jwt_str = raw[7:].strip() if raw.lower().startswith("bearer ") else raw
    expires_dt: datetime | None = None
    parts = jwt_str.split(".")
    if len(parts) == 3 and parts[1]:
        try:
            padded = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
            payload_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
            payload_obj = _json.loads(payload_bytes.decode("utf-8"))
            exp_val = payload_obj.get("exp") if isinstance(payload_obj, dict) else None
            if isinstance(exp_val, (int, float)) and exp_val > 0:
                expires_dt = datetime.fromtimestamp(float(exp_val), tz=timezone.utc)
        except Exception:
            expires_dt = None

    if expires_dt is None and token_updated_at is not None:
        base_dt = (
            token_updated_at
            if token_updated_at.tzinfo is not None
            else token_updated_at.replace(tzinfo=timezone.utc)
        )
        expires_dt = base_dt + timedelta(hours=24)

    if expires_dt is None:
        return {
            "token_status": "VALID",
            "token_is_expired": False,
            "token_expires_at": None,
            "token_remaining_seconds": None,
        }

    now_utc = datetime.now(timezone.utc)
    remaining_seconds = int((expires_dt - now_utc).total_seconds())
    if remaining_seconds <= 0:
        status_code = "EXPIRED"
        is_expired = True
    elif remaining_seconds <= 7200:
        status_code = "EXPIRING_SOON"
        is_expired = False
    else:
        status_code = "VALID"
        is_expired = False

    return {
        "token_status": status_code,
        "token_is_expired": is_expired,
        "token_expires_at": expires_dt.isoformat(),
        "token_remaining_seconds": remaining_seconds,
    }


@router.get("/purchase-invoices/credentials")
def get_gdt_credentials_status(
    distributor_id: int = Query(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    _ensure_default_distributors_seeded(db)
    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id) or distributor_id
    dist = db.get(Distributor, effective_dist_id)
    if not dist:
        raise HTTPException(status_code=404, detail="Không tìm thấy Nhà phân phối.")

    credentials = list(
        db.scalars(
            select(TaxAuthorityCredential)
            .where(TaxAuthorityCredential.distributor_id == effective_dist_id)
            .order_by(TaxAuthorityCredential.id)
        )
    )
    accounts = []
    for cred in credentials:
        token_info = _inspect_gdt_bearer_token(cred.bearer_token, cred.token_updated_at)
        accounts.append(
            {
                "id": cred.id,
                "username": cred.username or "",
                "has_password": bool(cred.encrypted_password),
                "has_bearer_token": bool(cred.bearer_token and cred.bearer_token.strip()),
                "token_preview": (
                    f"{cred.bearer_token[:28]}..."
                    if cred.bearer_token and len(cred.bearer_token) > 28
                    else (cred.bearer_token or "")
                ),
                "token_updated_at": (
                    cred.token_updated_at.isoformat() if cred.token_updated_at else None
                ),
                "last_synced_at": cred.last_synced_at.isoformat() if cred.last_synced_at else None,
                "invoice_count": db.scalar(
                    select(func.count(PurchaseInvoice.id)).where(
                        PurchaseInvoice.tax_credential_id == cred.id
                    )
                )
                or 0,
                **token_info,
            }
        )
    expired_usernames = [
        account["username"]
        for account in accounts
        if account.get("token_is_expired") and account.get("username")
    ]
    return {
        "distributor_id": effective_dist_id,
        "distributor_name": dist.name,
        "username": accounts[0]["username"] if accounts else (dist.tax_code or ""),
        "accounts": accounts,
        "expired_usernames": expired_usernames,
        "has_bearer_token": any(account["has_bearer_token"] for account in accounts),
        "last_synced_at": max(
            (account["last_synced_at"] for account in accounts if account["last_synced_at"]),
            default=None,
        ),
    }


@router.get("/purchase-invoices/captcha")
def get_gdt_captcha() -> dict[str, str]:
    try:
        return fetch_gdt_captcha()
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Không thể lấy CAPTCHA từ Cổng Tổng cục Thuế: {exc}",
        ) from exc


@router.post("/purchase-invoices/authenticate")
def authenticate_gdt_account(
    payload: GdtAuthRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    dist = db.get(Distributor, payload.distributor_id)
    if not dist:
        raise HTTPException(status_code=404, detail="Không tìm thấy Nhà phân phối.")

    username = payload.username.strip()
    if not username:
        raise HTTPException(status_code=400, detail="Vui lòng nhập mã số thuế đăng nhập CQT.")

    cred = None
    if payload.credential_id is not None:
        cred = db.get(TaxAuthorityCredential, payload.credential_id)
        if not cred or cred.distributor_id != payload.distributor_id:
            raise HTTPException(status_code=404, detail="Không tìm thấy tài khoản CQT.")
    else:
        cred = db.scalar(
            select(TaxAuthorityCredential).where(
                TaxAuthorityCredential.distributor_id == payload.distributor_id,
                TaxAuthorityCredential.username == username,
            )
        )
    if cred is None:
        cred = TaxAuthorityCredential(distributor_id=payload.distributor_id, username=username)
        db.add(cred)
        db.flush()

    duplicate = db.scalar(
        select(TaxAuthorityCredential).where(
            TaxAuthorityCredential.distributor_id == payload.distributor_id,
            TaxAuthorityCredential.username == username,
            TaxAuthorityCredential.id != cred.id,
        )
    )
    if duplicate:
        raise HTTPException(status_code=409, detail="Mã số thuế này đã được đăng ký cho NPP.")
    cred.username = username

    effective_password = (payload.password or "").strip() or (cred.encrypted_password or "")
    if payload.manual_bearer_token and payload.manual_bearer_token.strip():
        cred.bearer_token = normalize_bearer_token(payload.manual_bearer_token)
        cred.token_updated_at = datetime.utcnow()
    elif payload.ckey and payload.cvalue:
        if not effective_password:
            raise HTTPException(status_code=400, detail="Vui lòng nhập mật khẩu Cổng Thuế.")
        try:
            cred.bearer_token = authenticate_gdt_taxpayer(
                username=username,
                password=effective_password,
                ckey=payload.ckey,
                cvalue=payload.cvalue,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cred.token_updated_at = datetime.utcnow()
    elif not (cred.bearer_token and cred.bearer_token.strip()):
        raise HTTPException(
            status_code=400,
            detail="Vui lòng nhập CAPTCHA hoặc dán token Cổng Thuế.",
        )

    if payload.password is not None and payload.password.strip():
        cred.encrypted_password = payload.password.strip()

    cred.updated_by = getattr(current_user, "username", None) or "admin"
    db.commit()

    return {
        "success": True,
        "credential_id": cred.id,
        "username": cred.username,
        "password": cred.encrypted_password or "",
        "has_password": bool(cred.encrypted_password),
        "has_bearer_token": bool(cred.bearer_token),
        "token_preview": f"{cred.bearer_token[:28]}..." if cred.bearer_token else "",
        "token_updated_at": cred.token_updated_at.isoformat() if cred.token_updated_at else None,
    }


def _parse_sync_error_reason(exc: Exception) -> str:
    """Xác định và diễn giải nguyên nhân lỗi thân thiện với người dùng khi đồng bộ Cổng Thuế."""
    if isinstance(exc, PermissionError) or "cqt_token_expired" in str(exc).lower():
        return "Phiên Bearer Token đã hết hạn (Cổng Thuế hết hạn sau 24h). Vui lòng cập nhật Bearer Token mới."

    err_str = str(exc).strip()
    err_lower = err_str.lower()

    if "401" in err_str or "unauthorized" in err_lower:
        return "Xác thực không thành công (HTTP 401 Unauthorized) - Bearer Token không đúng hoặc đã hết hạn."
    if "403" in err_str or "forbidden" in err_lower:
        return "Bị từ chối truy cập (HTTP 403 Forbidden) - Cổng Thuế tạm chặn kết nối hoặc giới hạn tần suất gọi."
    if (
        isinstance(exc, (httpx.TimeoutException, TimeoutError))
        or "timeout" in err_lower
        or "timed out" in err_lower
    ):
        return "Hết thời gian chờ phản hồi từ Cổng Thuế (Timeout). Máy chủ Thuế đang tải cao hoặc phản hồi chậm."
    if (
        isinstance(exc, (httpx.NetworkError, httpx.ConnectError))
        or "connection" in err_lower
        or "không thể kết nối" in err_lower
    ):
        return "Không thể kết nối đến máy chủ Cổng Thuế (hoadondientu.gdt.gov.vn). Lỗi mạng hoặc gián đoạn đường truyền."
    if any(code in err_str for code in ["500", "502", "503", "504"]):
        return f"Máy chủ Cổng Thuế đang gặp sự cố nội bộ ({err_str}). Vui lòng thử lại sau ít phút."
    if "json" in err_lower or "decode" in err_lower:
        return "Dữ liệu trả về từ Cổng Thuế không hợp lệ (máy chủ Thuế trả về định dạng bất thường)."
    if "integrityerror" in err_lower or "duplicate" in err_lower or "unique" in err_lower:
        return "Xung đột ràng buộc dữ liệu trong CSDL hệ thống."
    return err_str or "Lỗi không xác định khi gọi Cổng Thuế."


@router.post("/purchase-invoices/sync")
def sync_purchase_invoices_endpoint(
    payload: GdtSyncPurchaseRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if payload.to_date < payload.from_date:
        raise HTTPException(status_code=400, detail="Từ ngày không được lớn hơn Đến ngày.")

    credentials_stmt = select(TaxAuthorityCredential).where(
        TaxAuthorityCredential.distributor_id == payload.distributor_id
    )
    if payload.tax_credential_id is not None:
        credentials_stmt = credentials_stmt.where(
            TaxAuthorityCredential.id == payload.tax_credential_id
        )
    credentials = list(db.scalars(credentials_stmt.order_by(TaxAuthorityCredential.id)))
    if not credentials:
        raise HTTPException(status_code=404, detail="Không tìm thấy tài khoản CQT để đồng bộ.")
    ready_credentials = [
        cred for cred in credentials if cred.bearer_token and cred.bearer_token.strip()
    ]
    unready_credentials = [
        cred for cred in credentials if not cred.bearer_token or not cred.bearer_token.strip()
    ]
    if not ready_credentials:
        raise HTTPException(
            status_code=428,
            detail="CQT_TOKEN_REQUIRED: Chưa có phiên đăng nhập Cổng Thuế. Vui lòng xác thực tài khoản CQT.",
        )

    try:
        combined = {
            "total_found": 0,
            "saved_invoices": 0,
            "xml_extracted_count": 0,
            "synced_accounts": 0,
            "skipped_accounts": len(unready_credentials),
            "skipped_account_names": [
                cred.username or f"Tài khoản #{cred.id}" for cred in unready_credentials
            ],
            "errors": [],
            "warnings": [],
        }
        saved_invoice_ids: set[int] = set()
        for cred in ready_credentials:
            cred_label = cred.username or f"Tài khoản #{cred.id}"
            try:
                result = sync_gdt_purchase_invoices(
                    db=db,
                    distributor_id=payload.distributor_id,
                    tax_credential_id=cred.id,
                    from_date=payload.from_date,
                    to_date=payload.to_date,
                    bearer_token=cred.bearer_token,
                    sync_products=False,
                )
                for key in ("total_found", "saved_invoices", "xml_extracted_count"):
                    combined[key] += result[key]
                saved_invoice_ids.update(result.get("saved_invoice_ids", []))
                for w in result.get("warnings", []):
                    w_str = str(w)
                    if not w_str.startswith("["):
                        w_str = f"[{cred_label}] {w_str}"
                    combined["warnings"].append(w_str)
                combined["synced_accounts"] += 1
            except Exception as exc:
                db.rollback()
                reason = _parse_sync_error_reason(exc)
                combined["errors"].append(
                    {
                        "credential_id": cred.id,
                        "username": cred_label,
                        "reason": reason,
                        "detail": str(exc),
                    }
                )
        if combined["synced_accounts"] == 0 and combined["errors"]:
            if all(
                "cqt_token_expired" in (err.get("detail", "") + err.get("reason", "")).lower()
                for err in combined["errors"]
            ):
                raise PermissionError(
                    "Phiên Bearer Token Cổng Thuế đã hết hạn. Vui lòng đăng nhập lại Cổng Thuế để làm mới phiên."
                )
            err_msgs = [
                f"{e.get('username')}: {e.get('reason') or e.get('detail')}"
                for e in combined["errors"]
            ]
            raise RuntimeError(
                f"Không tài khoản CQT nào đồng bộ thành công: {'; '.join(err_msgs)}"
            )
        if saved_invoice_ids:
            from app.crud.product import sync_products_from_system_data

            try:
                db.flush()
                sync_products_from_system_data(
                    db, invoice_ids=sorted(saved_invoice_ids), commit=False
                )
                db.commit()
            except Exception as exc:
                db.rollback()
                combined["warnings"].append(
                    f"Đã lưu hóa đơn nhưng chưa đồng bộ được danh mục sản phẩm: {exc}"
                )
        return {"success": True, **combined}
    except PermissionError as exc:
        raise HTTPException(
            status_code=428,
            detail="CQT_TOKEN_EXPIRED: Phiên Bearer Token Cổng Thuế đã hết hạn. Vui lòng đăng nhập lại Cổng Thuế để làm mới phiên.",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Lỗi khi đồng bộ hóa đơn mua vào từ Tổng cục Thuế: {exc}",
        ) from exc


@router.post("/purchase-invoices/sync-stream")
def sync_purchase_invoices_stream_endpoint(
    payload: GdtSyncPurchaseRequest,
    db: Session = Depends(get_db),
):
    """Đồng bộ hóa đơn mua vào từ Cổng Tổng cục Thuế với tính năng phát tiến trình trực tiếp (Live Stream Events)."""
    if payload.to_date < payload.from_date:
        raise HTTPException(status_code=400, detail="Từ ngày không được lớn hơn Đến ngày.")

    credentials_stmt = select(TaxAuthorityCredential).where(
        TaxAuthorityCredential.distributor_id == payload.distributor_id
    )
    if payload.tax_credential_id is not None:
        credentials_stmt = credentials_stmt.where(
            TaxAuthorityCredential.id == payload.tax_credential_id
        )
    credentials = list(db.scalars(credentials_stmt.order_by(TaxAuthorityCredential.id)))
    if not credentials:
        raise HTTPException(status_code=404, detail="Không tìm thấy tài khoản CQT để đồng bộ.")
    ready_credentials = [
        cred for cred in credentials if cred.bearer_token and cred.bearer_token.strip()
    ]
    unready_credentials = [
        cred for cred in credentials if not cred.bearer_token or not cred.bearer_token.strip()
    ]
    if not ready_credentials:
        raise HTTPException(
            status_code=428,
            detail="CQT_TOKEN_REQUIRED: Chưa có phiên đăng nhập Cổng Thuế. Vui lòng xác thực tài khoản CQT.",
        )

    import json
    import queue
    import threading

    event_q: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def sync_worker():
        with SessionLocal() as worker_db:
            try:
                combined = {
                    "total_found": 0,
                    "saved_invoices": 0,
                    "xml_extracted_count": 0,
                    "synced_accounts": 0,
                    "skipped_accounts": len(unready_credentials),
                    "skipped_account_names": [
                        cred.username or f"Tài khoản #{cred.id}" for cred in unready_credentials
                    ],
                    "errors": [],
                    "warnings": [],
                }
                saved_invoice_ids: set[int] = set()

                event_q.put({
                    "type": "start",
                    "total_accounts": len(ready_credentials),
                    "skipped_accounts": len(unready_credentials),
                    "skipped_names": combined["skipped_account_names"],
                    "message": f"Bắt đầu đồng bộ cho {len(ready_credentials)} tài khoản CQT...",
                })

                for idx, cred in enumerate(ready_credentials):
                    cred_label = cred.username or f"Tài khoản #{cred.id}"
                    event_q.put({
                        "type": "account_start",
                        "account_index": idx + 1,
                        "total_accounts": len(ready_credentials),
                        "username": cred_label,
                        "message": f"[{idx + 1}/{len(ready_credentials)}] Đang kết nối tài khoản: {cred_label}...",
                    })

                    def on_account_progress(progress_data: dict[str, Any]):
                        event_q.put({
                            "type": "progress",
                            "account_index": idx + 1,
                            "total_accounts": len(ready_credentials),
                            "username": cred_label,
                            **progress_data,
                        })

                    try:
                        result = sync_gdt_purchase_invoices(
                            db=worker_db,
                            distributor_id=payload.distributor_id,
                            tax_credential_id=cred.id,
                            from_date=payload.from_date,
                            to_date=payload.to_date,
                            bearer_token=cred.bearer_token,
                            sync_products=False,
                            progress_callback=on_account_progress,
                        )
                        for key in ("total_found", "saved_invoices", "xml_extracted_count"):
                            combined[key] += result[key]
                        saved_invoice_ids.update(result.get("saved_invoice_ids", []))
                        for w in result.get("warnings", []):
                            w_str = str(w)
                            if not w_str.startswith("["):
                                w_str = f"[{cred_label}] {w_str}"
                            combined["warnings"].append(w_str)
                        combined["synced_accounts"] += 1

                        event_q.put({
                            "type": "account_done",
                            "account_index": idx + 1,
                            "total_accounts": len(ready_credentials),
                            "username": cred_label,
                            "found": result["total_found"],
                            "saved": result["saved_invoices"],
                            "xml_count": result["xml_extracted_count"],
                            "message": f"[{idx + 1}/{len(ready_credentials)}] Hoàn tất {cred_label}: {result['saved_invoices']} HĐ đã lưu, {result['xml_extracted_count']} XML",
                        })
                    except Exception as exc:
                        worker_db.rollback()
                        reason = _parse_sync_error_reason(exc)
                        combined["errors"].append({
                            "credential_id": cred.id,
                            "username": cred_label,
                            "reason": reason,
                            "detail": str(exc),
                        })
                        event_q.put({
                            "type": "account_error",
                            "account_index": idx + 1,
                            "total_accounts": len(ready_credentials),
                            "username": cred_label,
                            "reason": reason,
                            "detail": str(exc),
                            "message": f"[{idx + 1}/{len(ready_credentials)}] Lỗi {cred_label}: {reason}",
                        })

                if saved_invoice_ids:
                    event_q.put({
                        "type": "sync_products",
                        "message": "Đang đồng bộ danh mục sản phẩm từ hóa đơn...",
                    })
                    from app.crud.product import sync_products_from_system_data
                    try:
                        worker_db.flush()
                        sync_products_from_system_data(worker_db, invoice_ids=sorted(saved_invoice_ids), commit=False)
                        worker_db.commit()
                    except Exception as exc:
                        worker_db.rollback()
                        combined["warnings"].append(f"Đã lưu hóa đơn nhưng chưa đồng bộ được danh mục sản phẩm: {exc}")

                event_q.put({
                    "type": "complete",
                    "success": True,
                    "data": combined,
                    "message": f"Hoàn tất: Đồng bộ {combined['synced_accounts']}/{len(ready_credentials)} tài khoản thành công ({combined['total_found']} HĐ, {combined['saved_invoices']} đã lưu).",
                })
            except Exception as exc:
                event_q.put({
                    "type": "fatal_error",
                    "message": str(exc),
                })
            finally:
                event_q.put(None)

    threading.Thread(target=sync_worker, daemon=True).start()

    def stream_generator():
        while True:
            item = event_q.get()
            if item is None:
                break
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        stream_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/purchase-invoices/interactive-login-sync")
def interactive_login_and_sync_purchase_invoices(
    payload: GdtInteractiveLoginSyncRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Mở cửa sổ trình duyệt tới hoadondientu.gdt.gov.vn để người dùng đăng nhập thủ công.
    Ngay khi người dùng đăng nhập xong, tự động bắt Bearer Token, lưu vào DB và chạy đồng bộ Hóa đơn mua vào."""
    if payload.to_date < payload.from_date:
        raise HTTPException(status_code=400, detail="Từ ngày không được lớn hơn Đến ngày.")

    dist = db.get(Distributor, payload.distributor_id)
    if not dist:
        raise HTTPException(status_code=404, detail="Không tìm thấy Nhà phân phối.")

    username = (payload.username or "").strip()
    cred = None
    if payload.tax_credential_id is not None:
        cred = db.get(TaxAuthorityCredential, payload.tax_credential_id)
        if not cred or cred.distributor_id != payload.distributor_id:
            raise HTTPException(status_code=404, detail="Không tìm thấy tài khoản CQT.")
    elif username:
        cred = db.scalar(
            select(TaxAuthorityCredential).where(
                TaxAuthorityCredential.distributor_id == payload.distributor_id,
                TaxAuthorityCredential.username == username,
            )
        )
    if not cred and not username:
        raise HTTPException(status_code=400, detail="Vui lòng nhập mã số thuế đăng nhập CQT.")
    if cred is None:
        cred = TaxAuthorityCredential(distributor_id=payload.distributor_id, username=username)
        db.add(cred)
        db.flush()

    if username:
        cred.username = username
    elif not cred.username and dist.tax_code:
        cred.username = dist.tax_code.strip()

    if payload.password and payload.password.strip():
        cred.encrypted_password = payload.password.strip()
    db.commit()

    try:
        token = interactive_gdt_login_and_capture_token(
            username=cred.username,
            password=cred.encrypted_password,
            timeout_seconds=180,
        )
    except (ModuleNotFoundError, ImportError):
        raise HTTPException(
            status_code=400,
            detail=(
                "Môi trường máy chủ/cloud không hỗ trợ mở trình duyệt Playwright trực tiếp. "
                "Vui lòng dán Bearer Token CQT (hoặc lệnh cURL từ F12 DevTools của hoadondientu.gdt.gov.vn) vào ô nhập Token để đồng bộ."
            ),
        )
    except Exception as exc:
        err_str = str(exc)
        if "playwright" in err_str.lower() or "no module" in err_str.lower():
            raise HTTPException(
                status_code=400,
                detail=(
                    "Môi trường máy chủ/cloud không hỗ trợ mở trình duyệt Playwright trực tiếp. "
                    "Vui lòng dán Bearer Token CQT (hoặc lệnh cURL từ F12 DevTools của hoadondientu.gdt.gov.vn) vào ô nhập Token để đồng bộ."
                ),
            )
        raise HTTPException(
            status_code=400,
            detail=f"Không lấy được phiên đăng nhập từ cửa sổ trình duyệt: {exc}",
        ) from exc

    cred.bearer_token = token
    cred.token_updated_at = datetime.utcnow()
    cred.updated_by = getattr(current_user, "username", None) or "admin"
    db.commit()

    try:
        result = sync_gdt_purchase_invoices(
            db=db,
            distributor_id=payload.distributor_id,
            tax_credential_id=cred.id,
            from_date=payload.from_date,
            to_date=payload.to_date,
            bearer_token=cred.bearer_token,
        )
        return {
            "success": True,
            "token_captured": True,
            **result,
        }
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Đã bắt được Bearer Token nhưng gặp lỗi khi tải hóa đơn: {exc}",
        ) from exc


@router.delete("/purchase-invoices/credentials/{credential_id}")
def delete_gdt_credential(
    credential_id: int,
    distributor_id: int = Query(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id) or distributor_id
    cred = db.get(TaxAuthorityCredential, credential_id)
    if not cred or cred.distributor_id != effective_dist_id:
        raise HTTPException(status_code=404, detail="Không tìm thấy tài khoản CQT.")
    invoice_count = db.scalar(
        select(func.count(PurchaseInvoice.id)).where(
            PurchaseInvoice.tax_credential_id == credential_id
        )
    ) or 0
    username = cred.username
    db.delete(cred)
    db.commit()
    return {
        "success": True,
        "credential_id": credential_id,
        "username": username,
        "deleted_invoices": invoice_count,
    }


class PurchaseInvoiceZipDownloadRequest(BaseModel):
    distributor_id: int
    invoice_ids: list[int] | None = None
    file_type: str = "all"  # "all" | "xml" | "html"


def _extract_invoice_discount_and_fee(r: PurchaseInvoice) -> tuple[float, float]:
    raw = r.raw_metadata if isinstance(r.raw_metadata, dict) else {}
    disc = raw.get("ttcktmai") or raw.get("tgtcktm") or raw.get("chietKhau")
    if disc is not None:
        try:
            disc_val = float(disc)
        except (TypeError, ValueError):
            disc_val = 0.0
    else:
        disc_val = sum(float(it.discount_amount or 0) for it in r.items)

    fee = raw.get("tgtphi") or raw.get("tphi") or raw.get("tongPhi") or 0
    try:
        fee_val = float(fee)
    except (TypeError, ValueError):
        fee_val = 0.0
    return round(disc_val, 2), round(fee_val, 2)


def _resolve_tthai_code(r: PurchaseInvoice, is_replaced: bool) -> str:
    raw = r.raw_metadata if isinstance(r.raw_metadata, dict) else {}
    tthai = str(raw.get("tthai") or "").strip()
    if tthai in ("1", "2", "3", "4", "5", "6"):
        return tthai
    if is_replaced:
        return "4"
    if (r.replaced_invoice_number or "").strip():
        return "2"
    return "1"


TTHAI_LABELS: dict[str, str] = {
    "1": "Hóa đơn mới",
    "2": "Hóa đơn thay thế",
    "3": "Hóa đơn điều chỉnh",
    "4": "Hóa đơn đã bị thay thế",
    "5": "Hóa đơn đã bị điều chỉnh",
    "6": "Hóa đơn đã bị hủy",
}

KQKT_LABELS: dict[str, str] = {
    "5": "Đã cấp mã hóa đơn",
    "6": "Cục Thuế đã nhận không mã",
    "8": "Đã cấp mã HĐ khởi tạo từ máy tính tiền",
}


@router.get("/purchase-invoices")
def list_purchase_invoices(
    distributor_id: int = Query(...),
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    category: str = Query(default="ALL"),
    seller_tax_code: str = Query(default=""),
    buyer_identity: str = Query(default=""),
    status_filter: str = Query(default="ALL"),
    check_result: str = Query(default="ALL"),
    invoice_number: str = Query(default=""),
    invoice_template: str = Query(default=""),
    invoice_symbol: str = Query(default=""),
    search: str = Query(default=""),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    _ensure_default_distributors_seeded(db)
    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id) or distributor_id
    stmt = (
        select(PurchaseInvoice)
        .options(
            selectinload(PurchaseInvoice.items),
            selectinload(PurchaseInvoice.tax_credential),
        )
        .where(PurchaseInvoice.distributor_id == effective_dist_id)
        .order_by(PurchaseInvoice.invoice_date.desc(), PurchaseInvoice.id.desc())
    )
    if from_date is not None:
        stmt = stmt.where(
            PurchaseInvoice.invoice_date >= datetime.combine(from_date, datetime.min.time())
        )
    if to_date is not None:
        stmt = stmt.where(
            PurchaseInvoice.invoice_date <= datetime.combine(to_date, datetime.max.time())
        )
    if category and category.upper() != "ALL":
        stmt = stmt.where(PurchaseInvoice.invoice_category == category.upper())

    base_rows = list(db.scalars(stmt).all())

    # Danh sách Nhà cung cấp (Người bán) duy nhất trong khoảng ngày để hiển thị gợi ý trên bộ lọc
    sellers_map: dict[str, str] = {}
    for r in base_rows:
        mst = (r.seller_tax_code or "").strip()
        if mst and mst not in sellers_map:
            sellers_map[mst] = (r.seller_name or mst).strip()
    sellers_list = [
        {"tax_code": k, "name": v}
        for k, v in sorted(sellers_map.items(), key=lambda x: x[1].lower())
    ]

    # Xác định tập hợp các số hóa đơn đã bị thay thế trong danh sách
    replaced_shds: set[str] = set()
    replaced_by_map: dict[str, str] = {}
    for r in base_rows:
        if r.replaced_invoice_number:
            for part in r.replaced_invoice_number.split("/"):
                clean_shd = part.strip()
                if clean_shd:
                    replaced_shds.add(clean_shd)
                    replaced_by_map[clean_shd] = r.invoice_number

    all_rows = base_rows

    # 1. Lọc theo MST người bán (hoặc tên người bán)
    if seller_tax_code and seller_tax_code.strip() and seller_tax_code.upper() != "ALL":
        sq = seller_tax_code.strip().lower()
        all_rows = [
            r
            for r in all_rows
            if sq in (r.seller_tax_code or "").lower() or sq in (r.seller_name or "").lower()
        ]

    # 2. Lọc theo CCCD / MST người mua
    if buyer_identity and buyer_identity.strip():
        bq = buyer_identity.strip().lower()
        all_rows = [
            r
            for r in all_rows
            if bq in (r.buyer_tax_code or "").lower() or bq in (r.buyer_name or "").lower()
        ]

    # 3. Lọc theo Kết quả kiểm tra (ttxly: 5, 6, 8)
    if check_result and check_result.strip() and check_result.upper() != "ALL":
        cr = check_result.strip()
        all_rows = [
            r
            for r in all_rows
            if (r.ttxly or "").strip() == cr
            or (cr == "5" and r.invoice_category == "CO_MA")
            or (cr == "6" and r.invoice_category == "KHONG_MA")
            or (cr == "8" and (r.invoice_category == "MAY_TINH_TIEN" or r.is_mtt))
        ]

    # 4. Lọc theo Trạng thái hóa đơn (tthai: 1..6 hoặc VALID/REPLACEMENT/REPLACED)
    if status_filter and status_filter.strip() and status_filter.upper() != "ALL":
        sf = status_filter.strip().upper()
        if sf == "VALID":
            all_rows = [
                r for r in all_rows if (r.invoice_number or "").strip() not in replaced_shds
            ]
        elif sf == "REPLACEMENT":
            all_rows = [r for r in all_rows if bool((r.replaced_invoice_number or "").strip())]
        elif sf == "REPLACED":
            all_rows = [
                r for r in all_rows if (r.invoice_number or "").strip() in replaced_shds
            ]
        elif sf in ("1", "2", "3", "4", "5", "6"):
            all_rows = [
                r
                for r in all_rows
                if _resolve_tthai_code(r, (r.invoice_number or "").strip() in replaced_shds) == sf
            ]

    # 5. Lọc theo Số hóa đơn
    if invoice_number and invoice_number.strip():
        inq = invoice_number.strip().lower()
        all_rows = [r for r in all_rows if inq in (r.invoice_number or "").lower()]

    # 6. Lọc theo Ký hiệu mẫu số hóa đơn (1..6)
    if invoice_template and invoice_template.strip() and invoice_template.upper() != "ALL":
        itq = invoice_template.strip().lower()
        all_rows = [r for r in all_rows if (r.invoice_template or "").strip().lower() == itq]

    # 7. Lọc theo Ký hiệu hóa đơn (VD: C26THP)
    if invoice_symbol and invoice_symbol.strip():
        isq = invoice_symbol.strip().lower()
        all_rows = [r for r in all_rows if isq in (r.invoice_symbol or "").lower()]

    # 8. Tìm kiếm tổng hợp
    if search and search.strip():
        q = search.strip().lower()
        all_rows = [
            r
            for r in all_rows
            if q in (r.invoice_number or "").lower()
            or q in (r.invoice_symbol or "").lower()
            or q in (r.seller_tax_code or "").lower()
            or q in (r.seller_name or "").lower()
            or any(
                q in (it.product_code or "").lower() or q in (it.product_name or "").lower()
                for it in r.items
            )
        ]

    goods_summary = compute_purchase_goods_summary(all_rows)

    co_ma_count = sum(1 for r in all_rows if r.invoice_category == "CO_MA")
    khong_ma_count = sum(1 for r in all_rows if r.invoice_category == "KHONG_MA")
    mtt_count = sum(1 for r in all_rows if r.invoice_category == "MAY_TINH_TIEN" or r.is_mtt)
    hddt_count = sum(1 for r in all_rows if not (r.invoice_category == "MAY_TINH_TIEN" or r.is_mtt))
    replaced_count = sum(1 for r in all_rows if (r.invoice_number or "").strip() in replaced_shds)

    net_before_tax = 0.0
    net_tax = 0.0
    net_discount = 0.0
    net_fee = 0.0
    net_total = 0.0
    serialized_invoices: list[dict[str, Any]] = []

    for r in all_rows:
        is_rep = (r.invoice_number or "").strip() in replaced_shds
        mult = -1.0 if is_rep else 1.0
        disc_val, fee_val = _extract_invoice_discount_and_fee(r)
        tthai_code = _resolve_tthai_code(r, is_rep)
        ttxly_code = (r.ttxly or ("8" if r.is_mtt else "5")).strip()

        net_before_tax += float(r.amount_before_tax or 0) * mult
        net_tax += float(r.tax_amount or 0) * mult
        net_discount += disc_val * mult
        net_fee += fee_val * mult
        net_total += float(r.total_amount or 0) * mult

        meta = r.raw_metadata if isinstance(r.raw_metadata, dict) else {}
        is_manual_inv = str(meta.get("source") or "").upper() == "MANUAL"
        serialized_invoices.append(
            {
                "id": r.id,
                "distributor_id": r.distributor_id,
                "tax_credential_id": r.tax_credential_id,
                "tax_account_username": (
                    r.tax_credential.username if r.tax_credential else ("Nhập tay" if is_manual_inv else "")
                ),
                "is_manual": is_manual_inv,
                "seller_cccd": str(meta.get("seller_cccd") or ""),
                "note": str(meta.get("note") or ""),
                "invoice_template": r.invoice_template,
                "invoice_symbol": r.invoice_symbol,
                "invoice_number": r.invoice_number,
                "invoice_date": r.invoice_date.strftime("%d/%m/%Y") if r.invoice_date else "",
                "invoice_date_iso": r.invoice_date.isoformat() if r.invoice_date else None,
                "seller_tax_code": r.seller_tax_code,
                "seller_name": r.seller_name,
                "seller_address": r.seller_address or "",
                "buyer_tax_code": r.buyer_tax_code or "",
                "buyer_name": r.buyer_name or "",
                "invoice_category": r.invoice_category,
                "ttxly": ttxly_code,
                "kqkt_label": "Nhập thủ công" if is_manual_inv else KQKT_LABELS.get(ttxly_code, "Đã cấp mã hóa đơn"),
                "tthai": tthai_code,
                "tthai_label": TTHAI_LABELS.get(tthai_code, "Hóa đơn mới"),
                "is_mtt": r.is_mtt,
                "replaced_invoice_number": r.replaced_invoice_number or "",
                "replaced_invoice_date": r.replaced_invoice_date or "",
                "is_replaced": is_rep,
                "replaced_by_invoice_number": replaced_by_map.get((r.invoice_number or "").strip(), ""),
                "amount_before_tax": float(r.amount_before_tax or 0),
                "tax_amount": float(r.tax_amount or 0),
                "discount_amount": disc_val,
                "fee_amount": fee_val,
                "total_amount": float(r.total_amount or 0),
                "currency": r.currency or "VND",
                "xml_downloaded": r.xml_downloaded,
                "has_html": bool(r.html_content),
                "item_count": len(r.items),
                "synced_at": r.synced_at.isoformat() if r.synced_at else None,
                "items": [
                    {
                        "id": it.id,
                        "line_number": it.line_number,
                        "item_nature": int(it.item_nature or 1),
                        "product_code": it.product_code or "",
                        "product_name": it.product_name,
                        "unit_name": it.unit_name or "",
                        "quantity": it.quantity,
                        "unit_price": float(it.unit_price or 0),
                        "discount_amount": float(it.discount_amount or 0),
                        "amount_before_tax": float(it.amount_before_tax or 0),
                        "vat_rate": it.vat_rate or "",
                    }
                    for it in r.items
                ],
            }
        )

    return {
        "stats": {
            "total_invoices": len(all_rows),
            "hddt_count": hddt_count,
            "co_ma_count": co_ma_count,
            "khong_ma_count": khong_ma_count,
            "mtt_count": mtt_count,
            "replaced_count": replaced_count,
            "total_before_tax": round(net_before_tax, 2),
            "total_tax": round(net_tax, 2),
            "total_discount": round(net_discount, 2),
            "total_fee": round(net_fee, 2),
            "total_payment": round(net_total, 2),
        },
        "sellers": sellers_list,
        "invoices": serialized_invoices,
        "goods_summary": goods_summary,
    }


@router.get("/purchase-invoices/{invoice_id}/detail")
def get_purchase_invoice_detail(
    invoice_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    inv = db.scalar(
        select(PurchaseInvoice)
        .options(
            selectinload(PurchaseInvoice.items),
            selectinload(PurchaseInvoice.tax_credential),
        )
        .where(PurchaseInvoice.id == invoice_id)
    )
    if not inv:
        raise HTTPException(status_code=404, detail="Không tìm thấy hóa đơn mua vào.")
    inv_dist_id = inv.tax_credential.distributor_id if inv.tax_credential else inv.distributor_id
    if inv_dist_id is not None:
        ensure_entity_in_distributor_scope(current_user, inv_dist_id)
    disc_val, fee_val = _extract_invoice_discount_and_fee(inv)
    tthai_code = _resolve_tthai_code(inv, False)
    ttxly_code = (inv.ttxly or ("8" if inv.is_mtt else "5")).strip()
    meta = inv.raw_metadata if isinstance(inv.raw_metadata, dict) else {}
    is_manual_inv = str(meta.get("source") or "").upper() == "MANUAL"
    return {
        "id": inv.id,
        "distributor_id": inv.distributor_id,
        "tax_credential_id": inv.tax_credential_id,
        "tax_account_username": (
            inv.tax_credential.username if inv.tax_credential else ("Nhập tay" if is_manual_inv else "")
        ),
        "is_manual": is_manual_inv,
        "seller_cccd": str(meta.get("seller_cccd") or ""),
        "note": str(meta.get("note") or ""),
        "invoice_template": inv.invoice_template,
        "invoice_symbol": inv.invoice_symbol,
        "invoice_number": inv.invoice_number,
        "invoice_date": inv.invoice_date.strftime("%d/%m/%Y") if inv.invoice_date else "",
        "invoice_date_iso": inv.invoice_date.date().isoformat() if inv.invoice_date else "",
        "seller_tax_code": inv.seller_tax_code,
        "seller_name": inv.seller_name,
        "seller_address": inv.seller_address or "",
        "buyer_tax_code": inv.buyer_tax_code or "",
        "buyer_name": inv.buyer_name or "",
        "ttxly": ttxly_code,
        "kqkt_label": "Nhập thủ công" if is_manual_inv else KQKT_LABELS.get(ttxly_code, "Đã cấp mã hóa đơn"),
        "tthai": tthai_code,
        "tthai_label": TTHAI_LABELS.get(tthai_code, "Hóa đơn mới"),
        "replaced_invoice_number": inv.replaced_invoice_number or "",
        "replaced_invoice_date": inv.replaced_invoice_date or "",
        "amount_before_tax": float(inv.amount_before_tax or 0),
        "tax_amount": float(inv.tax_amount or 0),
        "discount_amount": disc_val,
        "fee_amount": fee_val,
        "total_amount": float(inv.total_amount or 0),
        "xml_content": inv.xml_content or "",
        "html_content": inv.html_content or "",
        "items": [
            {
                "id": it.id,
                "line_number": it.line_number,
                "item_nature": int(it.item_nature or 1),
                "product_code": it.product_code or "",
                "product_name": it.product_name,
                "unit_name": it.unit_name or "",
                "quantity": it.quantity,
                "unit_price": float(it.unit_price or 0),
                "discount_amount": float(it.discount_amount or 0),
                "amount_before_tax": float(it.amount_before_tax or 0),
                "vat_rate": it.vat_rate or "",
            }
            for it in inv.items
        ],
    }


@router.post("/purchase-invoices/download-zip")
def download_purchase_invoices_zip(
    payload: PurchaseInvoiceZipDownloadRequest,
    db: Session = Depends(get_db),
) -> Response:
    """Tải riêng file .XML, file .HTML bản thể hiện, hoặc gói .ZIP (XML + HTML) của các hóa đơn mua vào."""
    stmt = select(PurchaseInvoice).where(PurchaseInvoice.distributor_id == payload.distributor_id)
    if payload.invoice_ids:
        stmt = stmt.where(PurchaseInvoice.id.in_(payload.invoice_ids))
    stmt = stmt.order_by(PurchaseInvoice.invoice_date.desc(), PurchaseInvoice.id.desc())
    rows = list(db.scalars(stmt).all())
    if not rows:
        raise HTTPException(status_code=404, detail="Không có hóa đơn nào để tải về.")

    ft = (payload.file_type or "all").strip().lower()

    # Nếu chỉ tải 1 hóa đơn với định dạng riêng lẻ (xml hoặc html) -> trả trực tiếp file .xml hoặc .html
    if len(rows) == 1 and ft in ("xml", "html"):
        inv = rows[0]
        base_name = f"{inv.seller_tax_code}_{inv.invoice_template}_{inv.invoice_symbol}_{inv.invoice_number}"
        if ft == "xml":
            if not inv.xml_content:
                raise HTTPException(status_code=404, detail="Hóa đơn này chưa có nội dung XML.")
            return Response(
                content=("\ufeff" + inv.xml_content).encode("utf-8"),
                media_type="application/xml; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{base_name}.xml"'},
            )
        if ft == "html":
            if not inv.html_content:
                raise HTTPException(status_code=404, detail="Hóa đơn này chưa có bản thể hiện HTML.")
            return Response(
                content=inv.html_content.encode("utf-8"),
                media_type="text/html; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{base_name}.html"'},
            )

    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for inv in rows:
            base_name = f"{inv.seller_tax_code}_{inv.invoice_template}_{inv.invoice_symbol}_{inv.invoice_number}"
            if ft in ("all", "xml") and inv.xml_content:
                path_xml = f"{base_name}.xml" if ft == "xml" else f"{base_name}/invoice_{base_name}.xml"
                zf.writestr(path_xml, inv.xml_content.encode("utf-8"))
            if ft in ("all", "html") and inv.html_content:
                path_html = f"{base_name}.html" if ft == "html" else f"{base_name}/invoice_{base_name}.html"
                zf.writestr(path_html, inv.html_content.encode("utf-8"))

    zip_bytes = zip_buf.getvalue()
    suffix = "XML" if ft == "xml" else ("HTML" if ft == "html" else "XML_HTML")
    filename = f"Hoa_don_mua_vao_{suffix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


class ManualPurchaseInvoiceLineIn(BaseModel):
    item_nature: int = Field(default=1, ge=1, le=4)  # 1=HHDV, 2=Khuyến mãi, 3=CKTM, 4=Ghi chú
    product_code: str | None = Field(default="", max_length=100)
    product_name: str = Field(..., min_length=1, max_length=500)
    unit_name: str | None = Field(default="", max_length=60)
    quantity: float = Field(default=0.0)
    unit_price: float = Field(default=0.0)
    discount_amount: float = Field(default=0.0)
    amount_before_tax: float | None = None
    vat_rate: str | None = Field(default="8%", max_length=30)


class ManualPurchaseInvoiceIn(BaseModel):
    distributor_id: int | None = None
    buyer_tax_code: str = Field(..., min_length=1, max_length=40)
    buyer_name: str | None = Field(default="", max_length=255)
    seller_tax_code: str | None = Field(default="", max_length=40)
    seller_cccd: str | None = Field(default="", max_length=40)
    seller_name: str | None = Field(default="", max_length=255)
    seller_address: str | None = Field(default="", max_length=500)
    invoice_template: str | None = Field(default="1", max_length=40)
    invoice_symbol: str | None = Field(default="", max_length=40)
    invoice_number: str | None = Field(default="", max_length=40)
    invoice_date: date | None = None
    note: str | None = Field(default="", max_length=500)
    lines: list[ManualPurchaseInvoiceLineIn] = Field(min_length=1)


def _parse_manual_vat_pct(vat_rate_raw: str | None) -> float:
    text = (vat_rate_raw or "").strip().upper().replace("%", "").replace(",", ".")
    if not text or text in ("KCT", "KKKNT", "KHONG CHIU THUE", "KHÔNG CHỊU THUẾ"):
        return 0.0
    try:
        val = float(text)
        return max(0.0, min(100.0, val))
    except ValueError:
        return 0.0


def _generate_manual_purchase_invoice_number(db: Session, distributor_id: int, inv_date: date) -> str:
    prefix = f"HDV-{inv_date.strftime('%y%m%d')}-"
    existing_nums = db.scalars(
        select(PurchaseInvoice.invoice_number).where(
            PurchaseInvoice.distributor_id == distributor_id,
            PurchaseInvoice.invoice_number.like(f"{prefix}%"),
        )
    ).all()
    max_seq = 0
    for num in existing_nums:
        tail = (num or "")[len(prefix):]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{prefix}{max_seq + 1:03d}"


def _build_manual_purchase_items_and_totals(
    lines: list[ManualPurchaseInvoiceLineIn],
) -> tuple[list[PurchaseInvoiceItem], float, float, float, float]:
    items: list[PurchaseInvoiceItem] = []
    total_before_tax = 0.0
    total_tax = 0.0
    total_discount = 0.0

    for idx, line in enumerate(lines, start=1):
        nature = int(line.item_nature or 1)
        qty = float(line.quantity or 0.0)
        price = float(line.unit_price or 0.0)
        disc = float(line.discount_amount or 0.0)
        if line.amount_before_tax is not None:
            amt_before = round(float(line.amount_before_tax), 2)
        elif nature == 2 or nature == 4:
            amt_before = 0.0
        elif nature == 3:
            raw_amt = round(qty * price - disc, 2) if (qty and price) else round(disc, 2)
            amt_before = -abs(raw_amt)
        else:
            amt_before = round(qty * price - disc, 2)

        vat_str = (line.vat_rate or "").strip()
        vat_pct = _parse_manual_vat_pct(vat_str)
        vat_amt = round(amt_before * vat_pct / 100.0, 2)

        total_before_tax += amt_before
        total_tax += vat_amt
        total_discount += max(0.0, disc)

        items.append(
            PurchaseInvoiceItem(
                line_number=idx,
                item_nature=nature,
                product_code=(line.product_code or "").strip().upper() or None,
                product_name=line.product_name.strip(),
                unit_name=(line.unit_name or "").strip() or None,
                quantity=qty,
                unit_price=round(price, 2),
                discount_amount=round(disc, 2),
                amount_before_tax=amt_before,
                vat_rate=vat_str or None,
                vat_amount=vat_amt,
            )
        )

    total_before_tax = round(total_before_tax, 2)
    total_tax = round(total_tax, 2)
    total_amount = round(total_before_tax + total_tax, 2)
    total_discount = round(total_discount, 2)
    return items, total_before_tax, total_tax, total_amount, total_discount


@router.post("/purchase-invoices/manual", status_code=201)
def create_manual_purchase_invoice(
    payload: ManualPurchaseInvoiceIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Tạo mới hóa đơn đầu vào thủ công (cập nhật trực tiếp vào Sổ Kho Thuế theo MST bên mua)."""
    from app.core.auth import is_admin_or_accountant_user
    from app.services.accounting_period_service import ensure_period_not_locked

    if not is_admin_or_accountant_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Quản trị viên hoặc Kế toán mới được tạo hóa đơn đầu vào thủ công.",
        )

    effective_dist_id = _enforce_user_distributor_scope(current_user, payload.distributor_id)
    if effective_dist_id is None:
        effective_dist_id = payload.distributor_id or getattr(current_user, "distributor_id", None) or 1

    inv_date = payload.invoice_date or date.today()
    inv_dt = datetime.combine(inv_date, datetime.min.time())
    ensure_period_not_locked(
        db,
        inv_dt,
        distributor_id=effective_dist_id,
        action_label="tạo hóa đơn đầu vào thủ công",
    )

    buyer_mst = (payload.buyer_tax_code or "").strip()
    if not buyer_mst:
        raise HTTPException(status_code=400, detail="Vui lòng chọn MST pháp nhân bên mua.")

    buyer_name = (payload.buyer_name or "").strip()
    if not buyer_name:
        comp = db.scalar(
            select(Company).where(
                Company.tax_code == buyer_mst,
                Company.distributor_id == effective_dist_id,
            )
        )
        if comp:
            buyer_name = (comp.name or comp.short_name or "").strip()

    seller_mst = (payload.seller_tax_code or "").strip()
    seller_cccd = (payload.seller_cccd or "").strip()
    seller_name = (payload.seller_name or "").strip()
    seller_address = (payload.seller_address or "").strip() or None
    template = (payload.invoice_template or "1").strip() or "1"
    symbol = (payload.invoice_symbol or "").strip().upper()
    inv_number = (payload.invoice_number or "").strip()
    if not inv_number:
        inv_number = _generate_manual_purchase_invoice_number(db, effective_dist_id, inv_date)

    # Kiểm tra trùng nếu đã có hóa đơn cùng (NPP, MST mua, MST bán, Mẫu số, Ký hiệu, Số HĐ)
    dup = db.scalar(
        select(PurchaseInvoice).where(
            PurchaseInvoice.distributor_id == effective_dist_id,
            PurchaseInvoice.buyer_tax_code == buyer_mst,
            PurchaseInvoice.seller_tax_code == seller_mst,
            PurchaseInvoice.invoice_template == template,
            PurchaseInvoice.invoice_symbol == symbol,
            PurchaseInvoice.invoice_number == inv_number,
        )
    )
    if dup is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Hóa đơn đầu vào số {inv_number} (Ký hiệu {symbol or '—'}) của MST mua {buyer_mst} đã tồn tại.",
        )

    items, amt_before, tax_amt, total_amt, total_disc = _build_manual_purchase_items_and_totals(payload.lines)
    now = datetime.utcnow()
    inv = PurchaseInvoice(
        distributor_id=effective_dist_id,
        tax_credential_id=None,
        external_id=None,
        invoice_template=template,
        invoice_symbol=symbol,
        invoice_number=inv_number,
        invoice_date=inv_dt,
        seller_tax_code=seller_mst,
        seller_name=seller_name,
        seller_address=seller_address,
        buyer_tax_code=buyer_mst,
        buyer_name=buyer_name or None,
        invoice_category="CO_MA",
        ttxly="5",
        is_mtt=False,
        amount_before_tax=amt_before,
        tax_amount=tax_amt,
        total_amount=total_amt,
        currency="VND",
        xml_downloaded=False,
        raw_metadata={
            "source": "MANUAL",
            "tthai": "1",
            "seller_cccd": seller_cccd,
            "note": (payload.note or "").strip(),
            "ttcktmai": total_disc,
            "created_by": current_user.username,
            "created_at": now.isoformat(),
        },
        synced_at=now,
        items=items,
    )
    db.add(inv)
    db.commit()
    db.refresh(inv)
    return {
        "id": inv.id,
        "invoice_number": inv.invoice_number,
        "buyer_tax_code": inv.buyer_tax_code,
        "total_amount": float(inv.total_amount or 0),
        "item_count": len(items),
    }


@router.put("/purchase-invoices/manual/{invoice_id}")
def update_manual_purchase_invoice(
    invoice_id: int,
    payload: ManualPurchaseInvoiceIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Chỉnh sửa hóa đơn đầu vào thủ công (chỉ áp dụng cho hóa đơn nguồn MANUAL)."""
    from app.core.auth import is_admin_or_accountant_user
    from app.services.accounting_period_service import ensure_period_not_locked

    if not is_admin_or_accountant_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Quản trị viên hoặc Kế toán mới được sửa hóa đơn đầu vào thủ công.",
        )

    inv = db.scalar(
        select(PurchaseInvoice)
        .options(selectinload(PurchaseInvoice.items))
        .where(PurchaseInvoice.id == invoice_id)
    )
    if not inv:
        raise HTTPException(status_code=404, detail="Không tìm thấy hóa đơn mua vào.")
    ensure_entity_in_distributor_scope(current_user, inv.distributor_id)

    meta = inv.raw_metadata if isinstance(inv.raw_metadata, dict) else {}
    if str(meta.get("source") or "").upper() != "MANUAL":
        raise HTTPException(
            status_code=400,
            detail="Chỉ được chỉnh sửa hóa đơn đầu vào tạo thủ công (không sửa hóa đơn đồng bộ từ CQT).",
        )

    ensure_period_not_locked(
        db,
        inv.invoice_date,
        distributor_id=inv.distributor_id,
        action_label="sửa hóa đơn đầu vào thủ công",
    )
    inv_date = payload.invoice_date or (inv.invoice_date.date() if inv.invoice_date else date.today())
    inv_dt = datetime.combine(inv_date, datetime.min.time())
    ensure_period_not_locked(
        db,
        inv_dt,
        distributor_id=inv.distributor_id,
        action_label="sửa hóa đơn đầu vào thủ công",
    )

    buyer_mst = (payload.buyer_tax_code or "").strip()
    if not buyer_mst:
        raise HTTPException(status_code=400, detail="Vui lòng chọn MST pháp nhân bên mua.")

    buyer_name = (payload.buyer_name or "").strip()
    if not buyer_name:
        comp = db.scalar(
            select(Company).where(
                Company.tax_code == buyer_mst,
                Company.distributor_id == inv.distributor_id,
            )
        )
        if comp:
            buyer_name = (comp.name or comp.short_name or "").strip()

    seller_mst = (payload.seller_tax_code or "").strip()
    seller_cccd = (payload.seller_cccd or "").strip()
    seller_name = (payload.seller_name or "").strip()
    seller_address = (payload.seller_address or "").strip() or None
    template = (payload.invoice_template or "1").strip() or "1"
    symbol = (payload.invoice_symbol or "").strip().upper()
    inv_number = (payload.invoice_number or "").strip() or inv.invoice_number

    dup = db.scalar(
        select(PurchaseInvoice).where(
            PurchaseInvoice.id != inv.id,
            PurchaseInvoice.distributor_id == inv.distributor_id,
            PurchaseInvoice.buyer_tax_code == buyer_mst,
            PurchaseInvoice.seller_tax_code == seller_mst,
            PurchaseInvoice.invoice_template == template,
            PurchaseInvoice.invoice_symbol == symbol,
            PurchaseInvoice.invoice_number == inv_number,
        )
    )
    if dup is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Hóa đơn đầu vào số {inv_number} (Ký hiệu {symbol or '—'}) của MST mua {buyer_mst} đã tồn tại.",
        )

    items, amt_before, tax_amt, total_amt, total_disc = _build_manual_purchase_items_and_totals(payload.lines)
    inv.buyer_tax_code = buyer_mst
    inv.buyer_name = buyer_name or None
    inv.seller_tax_code = seller_mst
    inv.seller_name = seller_name
    inv.seller_address = seller_address
    inv.invoice_template = template
    inv.invoice_symbol = symbol
    inv.invoice_number = inv_number
    inv.invoice_date = inv_dt
    inv.amount_before_tax = amt_before
    inv.tax_amount = tax_amt
    inv.total_amount = total_amt
    inv.raw_metadata = {
        **meta,
        "source": "MANUAL",
        "tthai": "1",
        "seller_cccd": seller_cccd,
        "note": (payload.note or "").strip(),
        "ttcktmai": total_disc,
        "updated_by": current_user.username,
        "updated_at": datetime.utcnow().isoformat(),
    }
    inv.items.clear()
    db.flush()
    inv.items.extend(items)
    db.commit()
    db.refresh(inv)
    return {
        "id": inv.id,
        "invoice_number": inv.invoice_number,
        "buyer_tax_code": inv.buyer_tax_code,
        "total_amount": float(inv.total_amount or 0),
        "item_count": len(items),
    }


@router.delete("/purchase-invoices/{invoice_id}")
def delete_purchase_invoice(
    invoice_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.core.auth import is_admin_or_accountant_user
    from app.services.accounting_period_service import ensure_period_not_locked
    if not is_admin_or_accountant_user(current_user):
        raise HTTPException(status_code=403, detail="Chỉ Quản trị viên hoặc Kế toán mới được xóa hóa đơn mua vào.")
    inv = db.get(PurchaseInvoice, invoice_id)
    if not inv:
        raise HTTPException(status_code=404, detail="Không tìm thấy hóa đơn mua vào.")
    ensure_period_not_locked(
        db,
        inv.invoice_date,
        distributor_id=inv.distributor_id,
        action_label="xóa hóa đơn mua vào",
    )
    db.delete(inv)
    db.commit()
    return {"deleted": True, "id": invoice_id}


class ManualInvoiceRequestLineIn(BaseModel):
    item_type: str = Field(default="NORMAL")  # NORMAL | PROMOTION | DISCOUNT | NOTE
    product_code: str = Field(default="", max_length=100)
    product_name: str = Field(..., min_length=1, max_length=500)
    unit_name: str = Field(default="", max_length=60)
    quantity: float = Field(default=0.0)
    unit_price: float = Field(default=0.0)
    discount_amount: float = Field(default=0.0)
    vat_rate: float = Field(default=8.0)


class ManualInvoiceRequestIn(BaseModel):
    distributor_id: int | None = None
    invoice_date: date | None = None
    company_id: int
    buyer_customer_code: str | None = Field(default="", max_length=60)
    buyer_name: str = Field(..., min_length=1, max_length=255)
    buyer_tax_code: str | None = Field(default="", max_length=40)
    buyer_cccd: str | None = Field(default="", max_length=40)
    buyer_address: str | None = Field(default="", max_length=500)
    buyer_email: str | None = Field(default="", max_length=160)
    payment_method: str = Field(default="TM/CK", max_length=40)
    is_retail_no_invoice: bool = False
    note: str | None = Field(default="", max_length=500)
    lines: list[ManualInvoiceRequestLineIn] = Field(min_length=1)


def _generate_manual_invoice_request_code(db: Session, distributor_id: int, inv_date: date) -> str:
    prefix = f"LXH-{inv_date.strftime('%y%m%d')}-"
    existing = db.scalars(
        select(ManualInvoiceRequest.request_code).where(
            ManualInvoiceRequest.distributor_id == distributor_id,
            ManualInvoiceRequest.request_code.like(f"{prefix}%"),
        )
    ).all()
    max_seq = 0
    for code in existing:
        tail = (code or "")[len(prefix):]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{prefix}{max_seq + 1:03d}"


def _build_manual_invoice_request_items(
    lines: list[ManualInvoiceRequestLineIn],
) -> tuple[list[ManualInvoiceRequestItem], float, float, float]:
    items: list[ManualInvoiceRequestItem] = []
    tot_before = 0.0
    tot_vat = 0.0
    for idx, line in enumerate(lines, start=1):
        itype = (line.item_type or "NORMAL").strip().upper()
        if itype not in ("NORMAL", "PROMOTION", "DISCOUNT", "NOTE"):
            itype = "NORMAL"
        qty = float(line.quantity or 0.0)
        price = float(line.unit_price or 0.0)
        disc = float(line.discount_amount or 0.0)
        if itype in ("PROMOTION", "NOTE"):
            amt_before = 0.0
        elif itype == "DISCOUNT":
            raw = round(qty * price - disc, 2) if (qty and price) else round(disc, 2)
            amt_before = -abs(raw)
        else:
            amt_before = round(qty * price - disc, 2)
        vat_r = float(line.vat_rate or 0.0)
        vat_pct = max(0.0, vat_r) if vat_r > 0 else 0.0
        vat_amt = round(amt_before * vat_pct / 100.0, 2)
        tot_amt = round(amt_before + vat_amt, 2)
        tot_before += amt_before
        tot_vat += vat_amt
        items.append(
            ManualInvoiceRequestItem(
                line_number=idx,
                item_type=itype,
                product_code=(line.product_code or "").strip().upper(),
                product_name=line.product_name.strip(),
                unit_name=(line.unit_name or "").strip(),
                quantity=qty,
                unit_price=round(price, 2),
                discount_amount=round(disc, 2),
                amount_before_tax=amt_before,
                vat_rate=vat_r,
                vat_amount=vat_amt,
                total_amount=tot_amt,
            )
        )
    tot_before = round(tot_before, 2)
    tot_vat = round(tot_vat, 2)
    return items, tot_before, tot_vat, round(tot_before + tot_vat, 2)


@router.post("/manual-invoice-requests", status_code=201)
def create_manual_invoice_request(
    payload: ManualInvoiceRequestIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Tạo mới Lệnh xuất hóa đơn thủ công (không đi qua đơn hàng DMS)."""
    from app.core.auth import is_admin_or_accountant_user
    from app.models.customer import Company

    if not is_admin_or_accountant_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Quản trị viên hoặc Kế toán mới được tạo lệnh xuất hóa đơn thủ công.",
        )

    effective_dist_id = _enforce_user_distributor_scope(current_user, payload.distributor_id)
    if effective_dist_id is None:
        effective_dist_id = payload.distributor_id or getattr(current_user, "distributor_id", None) or 1

    comp = db.get(Company, payload.company_id)
    if not comp or not (comp.tax_code or "").strip():
        raise HTTPException(status_code=400, detail="Công ty xuất hóa đơn không hợp lệ hoặc thiếu MST.")

    buyer_mst = (payload.buyer_tax_code or "").strip()
    buyer_cccd = (payload.buyer_cccd or "").strip()
    if buyer_mst and buyer_cccd:
        raise HTTPException(status_code=400, detail="Chỉ được nhập MST hoặc CCCD người mua, không nhập đồng thời cả hai.")

    inv_date = payload.invoice_date or date.today()
    req_code = _generate_manual_invoice_request_code(db, effective_dist_id, inv_date)
    items, amt_before, vat_amt, tot_amt = _build_manual_invoice_request_items(payload.lines)
    is_retail = bool(payload.is_retail_no_invoice or (not buyer_mst and not buyer_cccd))

    req = ManualInvoiceRequest(
        distributor_id=effective_dist_id,
        request_code=req_code,
        invoice_date=inv_date,
        company_id=comp.id,
        seller_tax_code=comp.tax_code.strip(),
        seller_company_name=(comp.name or comp.short_name or "").strip(),
        buyer_customer_code=(payload.buyer_customer_code or "").strip() or None,
        buyer_name=payload.buyer_name.strip(),
        buyer_tax_code=buyer_mst or None,
        buyer_cccd=buyer_cccd or None,
        buyer_address=(payload.buyer_address or "").strip() or None,
        buyer_email=(payload.buyer_email or "").strip() or None,
        payment_method=(payload.payment_method or "TM/CK").strip() or "TM/CK",
        is_retail_no_invoice=is_retail,
        amount_before_tax=amt_before,
        vat_amount=vat_amt,
        total_amount=tot_amt,
        status="PENDING",
        note=(payload.note or "").strip() or None,
        created_by=current_user.username,
        items=items,
    )
    db.add(req)
    db.commit()
    db.refresh(req)
    return {
        "id": req.id,
        "request_code": req.request_code,
        "group_key": f"MANUAL:{req.id}",
        "total_amount": float(req.total_amount or 0),
    }


@router.put("/manual-invoice-requests/{request_id}")
def update_manual_invoice_request(
    request_id: int,
    payload: ManualInvoiceRequestIn,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Chỉnh sửa Lệnh xuất hóa đơn thủ công khi đang ở trạng thái Chờ xuất."""
    from app.core.auth import is_admin_or_accountant_user
    from app.models.customer import Company

    if not is_admin_or_accountant_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Quản trị viên hoặc Kế toán mới được sửa lệnh xuất hóa đơn thủ công.",
        )

    req = db.scalar(
        select(ManualInvoiceRequest)
        .options(selectinload(ManualInvoiceRequest.items))
        .where(ManualInvoiceRequest.id == request_id)
    )
    if not req:
        raise HTTPException(status_code=404, detail="Không tìm thấy lệnh xuất hóa đơn thủ công.")
    ensure_entity_in_distributor_scope(current_user, req.distributor_id)
    if req.status == "EXPORTED":
        raise HTTPException(status_code=400, detail="Lệnh xuất hóa đơn này đã được xuất HĐĐT, không thể sửa.")

    comp = db.get(Company, payload.company_id)
    if not comp or not (comp.tax_code or "").strip():
        raise HTTPException(status_code=400, detail="Công ty xuất hóa đơn không hợp lệ hoặc thiếu MST.")

    buyer_mst = (payload.buyer_tax_code or "").strip()
    buyer_cccd = (payload.buyer_cccd or "").strip()
    if buyer_mst and buyer_cccd:
        raise HTTPException(status_code=400, detail="Chỉ được nhập MST hoặc CCCD người mua, không nhập đồng thời cả hai.")

    items, amt_before, vat_amt, tot_amt = _build_manual_invoice_request_items(payload.lines)
    req.invoice_date = payload.invoice_date or req.invoice_date
    req.company_id = comp.id
    req.seller_tax_code = comp.tax_code.strip()
    req.seller_company_name = (comp.name or comp.short_name or "").strip()
    req.buyer_customer_code = (payload.buyer_customer_code or "").strip() or None
    req.buyer_name = payload.buyer_name.strip()
    req.buyer_tax_code = buyer_mst or None
    req.buyer_cccd = buyer_cccd or None
    req.buyer_address = (payload.buyer_address or "").strip() or None
    req.buyer_email = (payload.buyer_email or "").strip() or None
    req.payment_method = (payload.payment_method or "TM/CK").strip() or "TM/CK"
    req.is_retail_no_invoice = bool(payload.is_retail_no_invoice or (not buyer_mst and not buyer_cccd))
    req.amount_before_tax = amt_before
    req.vat_amount = vat_amt
    req.total_amount = tot_amt
    req.note = (payload.note or "").strip() or None
    req.items.clear()
    db.flush()
    req.items.extend(items)
    db.commit()
    db.refresh(req)
    return {
        "id": req.id,
        "request_code": req.request_code,
        "group_key": f"MANUAL:{req.id}",
        "total_amount": float(req.total_amount or 0),
    }


@router.delete("/manual-invoice-requests/{request_id}")
def delete_manual_invoice_request(
    request_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Xóa Lệnh xuất hóa đơn thủ công khi chưa phát hành HĐĐT."""
    from app.core.auth import is_admin_or_accountant_user

    if not is_admin_or_accountant_user(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Quản trị viên hoặc Kế toán mới được xóa lệnh xuất hóa đơn thủ công.",
        )

    req = db.get(ManualInvoiceRequest, request_id)
    if not req:
        raise HTTPException(status_code=404, detail="Không tìm thấy lệnh xuất hóa đơn thủ công.")
    ensure_entity_in_distributor_scope(current_user, req.distributor_id)
    if req.status == "EXPORTED":
        raise HTTPException(status_code=400, detail="Lệnh xuất hóa đơn này đã phát hành HĐĐT, không thể xóa.")
    db.delete(req)
    db.commit()
    return {"deleted": True, "id": request_id}


class DmsConsolidationExportRequest(BaseModel):
    from_date: date
    to_date: date
    date_field: str = "order_created_date"  # order_created_date | delivery_date
    distributor_id: int | None = None
    company_id: int | None = None
    supplier_code: str | None = None
    default_vat_rate: float = 8.0
    exclude_invoiced: bool = True
    only_delivered: bool | None = None
    allow_missing_tax_as_retail: bool = False
    exclude_shortage_items: bool = False
    group_keys: list[str] = Field(min_length=1)
    provider: str = "VIETTEL"  # VIETTEL | MISA | VNPT | EASYINVOICE
    custom_note: str = ""
    split_by_company: bool = True


@router.get("/dms-consolidation")
def preview_dms_invoice_consolidation(
    from_date: date = Query(...),
    to_date: date = Query(...),
    date_field: str = Query(default="order_created_date"),
    distributor_id: int | None = Query(default=None),
    company_id: int | None = Query(default=None),
    supplier_code: str | None = Query(default=None),
    default_vat_rate: float = Query(default=8.0, ge=0, le=20),
    exclude_invoiced: bool = Query(default=True),
    only_delivered: bool | None = Query(default=None),
    allow_missing_tax_as_retail: bool = Query(default=False),
    exclude_shortage_items: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Tổng hợp đơn hàng DMS theo khoảng ngày, tự động gom các mã KH cùng MST/CCCD & cùng Công ty quản lý."""
    from app.services.invoice_consolidation import (
        SUPPORTED_PROVIDERS,
        consolidate_dms_orders_for_invoicing,
    )

    if from_date > to_date:
        raise HTTPException(status_code=400, detail="Từ ngày không được lớn hơn Đến ngày.")

    _ensure_default_distributors_seeded(db)
    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    data = consolidate_dms_orders_for_invoicing(
        db,
        from_date=from_date,
        to_date=to_date,
        date_field=date_field,
        distributor_id=effective_dist_id,
        company_id=company_id,
        supplier_code=supplier_code,
        default_vat_rate=default_vat_rate,
        exclude_invoiced=exclude_invoiced,
        only_delivered=only_delivered,
        allow_missing_tax_as_retail=allow_missing_tax_as_retail,
        exclude_shortage_items=exclude_shortage_items,
    )
    data["supported_providers"] = list(SUPPORTED_PROVIDERS.values())
    return data


@router.post("/dms-consolidation/export")
def export_dms_consolidated_invoices(
    payload: DmsConsolidationExportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Xuất file theo mẫu từng nhà cung cấp HĐĐT từ các nhóm hóa đơn DMS đã tổng hợp (chỉ cho phép nhóm hợp lệ)."""
    from app.services.invoice_consolidation import (
        consolidate_dms_orders_for_invoicing,
        export_consolidated_groups,
    )

    if payload.from_date > payload.to_date:
        raise HTTPException(status_code=400, detail="Từ ngày không được lớn hơn Đến ngày.")

    _ensure_default_distributors_seeded(db)
    effective_dist_id = _enforce_user_distributor_scope(current_user, payload.distributor_id)

    data = consolidate_dms_orders_for_invoicing(
        db,
        from_date=payload.from_date,
        to_date=payload.to_date,
        date_field=payload.date_field,
        distributor_id=effective_dist_id,
        company_id=payload.company_id,
        supplier_code=payload.supplier_code,
        default_vat_rate=payload.default_vat_rate,
        exclude_invoiced=payload.exclude_invoiced,
        only_delivered=payload.only_delivered,
        allow_missing_tax_as_retail=payload.allow_missing_tax_as_retail,
    )
    wanted_keys = set(payload.group_keys)
    selected_groups = [g for g in data["groups"] if g["group_key"] in wanted_keys]
    if not selected_groups:
        raise HTTPException(
            status_code=400,
            detail="Không tìm thấy nhóm hóa đơn hợp lệ khớp với lựa chọn.",
        )

    try:
        buf, filename, media_type = export_consolidated_groups(
            selected_groups,
            provider=payload.provider,
            custom_note=payload.custom_note,
            split_by_company=payload.split_by_company,
        )
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return Response(
        content=buf.getvalue(),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


# Cache tạm cho các file Excel vừa xuất theo lô (giới hạn 40 lô gần nhất trong RAM)
from collections import OrderedDict as _OrderedDict
import uuid as _uuid

_EXPORT_BATCH_FILE_CACHE: "_OrderedDict[str, tuple[bytes, str, str, int | None]]" = _OrderedDict()
_EXPORT_BATCH_CACHE_MAX = 40


def _store_export_batch_file(
    batch_id: str,
    content: bytes,
    filename: str,
    media_type: str,
    distributor_id: int | None,
) -> None:
    clean_id = batch_id.strip().upper()
    _EXPORT_BATCH_FILE_CACHE[clean_id] = (content, filename, media_type, distributor_id)
    _EXPORT_BATCH_FILE_CACHE.move_to_end(clean_id)
    while len(_EXPORT_BATCH_FILE_CACHE) > _EXPORT_BATCH_CACHE_MAX:
        _EXPORT_BATCH_FILE_CACHE.popitem(last=False)
    # Lưu bền vững vào ObjectStorage để sống sót qua restart hoặc đa worker
    try:
        from app.core.storage import object_storage

        object_storage.put_bytes(
            f"exports/einvoice/{clean_id}.bin", content, content_type=media_type
        )
        object_storage.put_json(
            f"exports/einvoice/{clean_id}.meta.json",
            {
                "filename": filename,
                "media_type": media_type,
                "distributor_id": distributor_id,
            },
        )
    except Exception:
        pass


class RestoreCancelledInvoicesRequest(BaseModel):
    invoice_ids: list[int] = Field(default_factory=list)
    distributor_id: int | None = None


@router.post("/dms-consolidation/export-batch")
def export_dms_consolidated_invoices_batch(
    payload: DmsConsolidationExportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Xuất Excel hàng loạt theo tồn kho thuế (Two-Phase Allocation):
    - Nhóm đủ tồn kho thuế -> xuất vào file Excel và lưu IssuedInvoice (status=ISSUED, provider_status=EXCEL_EXPORTED).
    - Nhóm thiếu tồn kho thuế -> không đưa vào file, lưu IssuedInvoice (status=CANCELLED, provider_status=CANCELLED_TAX_STOCK).
    """
    from app.services.invoice_consolidation import (
        allocate_groups_by_tax_stock,
        consolidate_dms_orders_for_invoicing,
        export_consolidated_groups,
    )

    if payload.from_date > payload.to_date:
        raise HTTPException(status_code=400, detail="Từ ngày không được lớn hơn Đến ngày.")

    _ensure_default_distributors_seeded(db)
    effective_dist_id = _enforce_user_distributor_scope(current_user, payload.distributor_id)

    # Xác định distributor_id ghi sổ (NOT NULL trên issued_invoices)
    write_dist_id = effective_dist_id
    if write_dist_id is None:
        first_dist = db.scalar(select(Distributor.id).order_by(Distributor.id.asc()))
        if first_dist is None:
            raise HTTPException(status_code=400, detail="Chưa có Nhà phân phối nào trong hệ thống.")
        write_dist_id = int(first_dist)

    data = consolidate_dms_orders_for_invoicing(
        db,
        from_date=payload.from_date,
        to_date=payload.to_date,
        date_field=payload.date_field,
        distributor_id=effective_dist_id,
        company_id=payload.company_id,
        supplier_code=payload.supplier_code,
        default_vat_rate=payload.default_vat_rate,
        exclude_invoiced=False,
        only_delivered=payload.only_delivered,
        allow_missing_tax_as_retail=payload.allow_missing_tax_as_retail,
        exclude_shortage_items=payload.exclude_shortage_items,
    )

    wanted_keys = set(payload.group_keys)
    # Chỉ xử lý các nhóm được chọn, hợp lệ và CHƯA xuất hóa đơn trước đó
    candidate_groups = [
        g
        for g in data["groups"]
        if g["group_key"] in wanted_keys
        and g.get("is_valid")
        and g.get("export_status") != "EXPORTED"
    ]
    if not candidate_groups:
        raise HTTPException(
            status_code=400,
            detail="Không có nhóm hóa đơn hợp lệ (chưa xuất) nào khớp với lựa chọn.",
        )

    eligible_groups, shortage_groups = allocate_groups_by_tax_stock(
        db,
        candidate_groups,
        distributor_id=effective_dist_id,
        exclude_shortage_items=payload.exclude_shortage_items,
    )

    batch_id = _uuid.uuid4().hex[:16].upper()
    now_utc = datetime.utcnow()
    prov_code = (payload.provider or "VIETTEL").strip().upper()

    # Dọn các bản ghi CANCELLED_TAX_STOCK cũ của cùng tập đơn hàng trong lô này (tránh trùng log)
    all_batch_orders: set[str] = set()
    for g in eligible_groups:
        all_batch_orders.update(str(x).strip() for x in (g.get("order_numbers") or []) if x)
    for g, _ in shortage_groups:
        all_batch_orders.update(str(x).strip() for x in (g.get("order_numbers") or []) if x)

    if all_batch_orders:
        old_cancelled_stmt = select(IssuedInvoice).where(
            IssuedInvoice.status == "CANCELLED",
            IssuedInvoice.provider_status == "CANCELLED_TAX_STOCK",
            IssuedInvoice.distributor_id == write_dist_id,
        )
        for old_inv in db.scalars(old_cancelled_stmt).all():
            old_ords = {str(x).strip() for x in (old_inv.source_order_numbers or []) if x}
            if old_ords and old_ords.intersection(all_batch_orders):
                db.delete(old_inv)
        db.flush()

    exported_group_keys: list[str] = []
    exported_total_payment = 0.0
    cancelled_summary: list[dict[str, Any]] = []
    cancelled_total_payment = 0.0

    # 1. Tạo file Excel trước nếu có nhóm đủ tồn kho thuế (nếu lỗi template thì rollback sạch)
    filename: str | None = None
    has_file = False
    if eligible_groups:
        try:
            buf, filename, media_type = export_consolidated_groups(
                eligible_groups,
                provider=prov_code,
                custom_note=payload.custom_note,
                split_by_company=payload.split_by_company,
            )
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _store_export_batch_file(
            batch_id=batch_id,
            content=buf.getvalue(),
            filename=filename,
            media_type=media_type,
            distributor_id=effective_dist_id,
        )
        has_file = True

    # 2. Ghi nhận IssuedInvoice cho các nhóm XUẤT EXCEL THÀNH CÔNG
    excluded_items_total = 0
    retail_m_exported_count = 0
    for idx, grp in enumerate(eligible_groups, start=1):
        ord_nums = list(grp.get("order_numbers") or [])
        cust_codes = list(grp.get("customer_codes") or [])
        suppliers = list(grp.get("suppliers") or [])
        is_retail_m = bool(grp.get("use_retail_m_template"))
        if is_retail_m:
            retail_m_exported_count += 1
        excluded_items_total += int(grp.get("excluded_item_count") or 0)
        tpl_code = str(grp.get("retail_m_template_code") or "1/001") if is_retail_m else "1/001"
        series_code = str(grp.get("retail_m_series") or "1C26M") if is_retail_m else "EXCEL"
        base_note = payload.custom_note.strip() or f"Xuất Excel mẫu {prov_code} (Lô {batch_id})"
        if is_retail_m:
            base_note = f"[Mẫu M - Bán lẻ] {base_note}"
        if int(grp.get("excluded_item_count") or 0) > 0:
            base_note = f"{base_note} | Đã loại {int(grp['excluded_item_count'])} dòng SP thiếu TT/tồn thuế"
        inv_rec = IssuedInvoice(
            distributor_id=write_dist_id,
            invoice_config_id=grp.get("retail_m_config_id") if is_retail_m else None,
            provider=prov_code,
            invoice_template_code=tpl_code,
            invoice_series=series_code,
            invoice_number=f"XL-{batch_id[:6]}-{idx:03d}",
            transaction_id=batch_id,
            status="ISSUED",
            provider_status="EXCEL_EXPORTED",
            seller_company_id=grp.get("company_id"),
            seller_tax_code=grp.get("company_tax_code") or None,
            invoice_type="ORIGINAL",
            supplier_code=suppliers[0] if suppliers else None,
            source_order_numbers=ord_nums,
            buyer_code=cust_codes[0] if cust_codes else None,
            buyer_name=str(grp.get("buyer_name") or "Khách lẻ")[:255],
            buyer_legal_name=str(grp.get("buyer_name") or "")[:255] or None,
            buyer_tax_code=(grp.get("buyer_tax_code") or grp.get("buyer_citizen_id") or None),
            buyer_address=(str(grp.get("buyer_address") or "")[:255] or None),
            buyer_email=(str(grp.get("buyer_email") or "")[:120] or None),
            payment_method="CK" if grp.get("require_bank_transfer") else "TM/CK",
            subtotal_before_tax=round(float(grp.get("subtotal_before_tax") or 0.0), 2),
            discount_amount=0.0,
            vat_rate=float(payload.default_vat_rate),
            vat_amount=round(float(grp.get("vat_amount") or 0.0), 2),
            total_payment=round(float(grp.get("total_payment") or 0.0), 2),
            note=base_note,
            issued_by=getattr(current_user, "username", None),
            issued_at=now_utc,
        )
        db.add(inv_rec)
        db.flush()

        for line_idx, it in enumerate(grp.get("items") or [], start=1):
            db.add(
                IssuedInvoiceItem(
                    invoice_id=inv_rec.id,
                    line_number=line_idx,
                    item_type="PROMOTION" if it.get("is_promo") else "NORMAL",
                    product_code=str(it.get("product_code") or "")[:80],
                    product_name=str(it.get("product_name") or "Hàng hóa")[:255],
                    unit_name=str(it.get("unit_name") or "Đơn vị")[:50],
                    quantity=float(it.get("quantity") or 0.0),
                    unit_price=round(float(it.get("unit_price") or 0.0), 2),
                    discount_rate=0.0,
                    discount_amount=round(float(it.get("discount_amount") or 0.0), 2),
                    amount_before_tax=round(float(it.get("amount_before_tax") or 0.0), 2),
                    vat_rate=float(it.get("vat_rate") or 0.0),
                    vat_amount=round(float(it.get("vat_amount") or 0.0), 2),
                    total_amount=round(float(it.get("total_amount") or 0.0), 2),
                    source_order_number=ord_nums[0] if ord_nums else None,
                    source_sku=str(it.get("source_product_code") or "")[:80] or None,
                    source_quantity=float(it.get("source_quantity") or it.get("quantity") or 0.0),
                    source_unit=str(it.get("source_unit") or it.get("unit_name") or "")[:50] or None,
                    conversion_ratio=str(it.get("conversion_ratio") or "")[:30] or None,
                )
            )
        if grp.get("manual_request_id"):
            mreq_obj = db.get(ManualInvoiceRequest, int(grp["manual_request_id"]))
            if mreq_obj is not None:
                mreq_obj.status = "EXPORTED"
                mreq_obj.issued_invoice_id = inv_rec.id
        exported_group_keys.append(str(grp["group_key"]))
        exported_total_payment += float(grp.get("total_payment") or 0.0)

    # 3. Ghi nhận trạng thái ĐÃ HỦY (Thiếu tồn kho thuế) cho các nhóm không đủ tồn
    for grp, reasons in shortage_groups:
        ord_nums = list(grp.get("order_numbers") or [])
        cust_codes = list(grp.get("customer_codes") or [])
        suppliers = list(grp.get("suppliers") or [])
        reason_text = "; ".join(reasons)
        cancel_rec = IssuedInvoice(
            distributor_id=write_dist_id,
            provider=prov_code,
            invoice_template_code="1/001",
            invoice_series="EXCEL",
            invoice_number=None,
            transaction_id=batch_id,
            status="CANCELLED",
            provider_status="CANCELLED_TAX_STOCK",
            provider_error=reason_text,
            seller_company_id=grp.get("company_id"),
            seller_tax_code=grp.get("company_tax_code") or None,
            invoice_type="ORIGINAL",
            supplier_code=suppliers[0] if suppliers else None,
            source_order_numbers=ord_nums,
            buyer_code=cust_codes[0] if cust_codes else None,
            buyer_name=str(grp.get("buyer_name") or "Khách lẻ")[:255],
            buyer_legal_name=str(grp.get("buyer_name") or "")[:255] or None,
            buyer_tax_code=(grp.get("buyer_tax_code") or grp.get("buyer_citizen_id") or None),
            buyer_address=(str(grp.get("buyer_address") or "")[:255] or None),
            payment_method="CK" if grp.get("require_bank_transfer") else "TM/CK",
            subtotal_before_tax=round(float(grp.get("subtotal_before_tax") or 0.0), 2),
            discount_amount=0.0,
            vat_rate=float(payload.default_vat_rate),
            vat_amount=round(float(grp.get("vat_amount") or 0.0), 2),
            total_payment=round(float(grp.get("total_payment") or 0.0), 2),
            note=f"Hủy xuất Excel do thiếu tồn kho thuế (Lô {batch_id})",
            issued_by=getattr(current_user, "username", None),
            issued_at=now_utc,
        )
        db.add(cancel_rec)
        cancelled_total_payment += float(grp.get("total_payment") or 0.0)
        cancelled_summary.append(
            {
                "group_key": str(grp["group_key"]),
                "buyer_name": str(grp.get("buyer_name") or ""),
                "company_code": str(grp.get("company_code") or ""),
                "total_payment": round(float(grp.get("total_payment") or 0.0), 2),
                "reasons": reasons,
            }
        )

    db.commit()

    return {
        "batch_id": batch_id,
        "has_file": has_file,
        "filename": filename,
        "provider": prov_code,
        "exported_count": len(eligible_groups),
        "cancelled_count": len(shortage_groups),
        "excluded_items_total": excluded_items_total,
        "retail_m_exported_count": retail_m_exported_count,
        "exported_total_payment": round(exported_total_payment, 2),
        "cancelled_total_payment": round(cancelled_total_payment, 2),
        "exported_group_keys": exported_group_keys,
        "cancelled_groups": cancelled_summary,
    }


@router.get("/dms-consolidation/export-batch/{batch_id}/download")
def download_dms_export_batch_file(
    batch_id: str,
    current_user: User = Depends(get_current_user),
):
    """Tải file Excel vừa tạo từ lô xuất export-batch (hỗ trợ cả RAM cache và ObjectStorage bền vững)."""
    clean_id = batch_id.strip().upper()
    entry = _EXPORT_BATCH_FILE_CACHE.get(clean_id)
    if entry is None:
        from app.core.storage import object_storage

        raw_bytes = object_storage.get_bytes(f"exports/einvoice/{clean_id}.bin")
        meta = object_storage.get_json(f"exports/einvoice/{clean_id}.meta.json")
        if raw_bytes is not None and meta is not None:
            entry = (
                raw_bytes,
                str(meta.get("filename") or f"{clean_id}.xlsx"),
                str(meta.get("media_type") or "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                meta.get("distributor_id"),
            )
    if entry is None:
        raise HTTPException(
            status_code=404,
            detail="File xuất Excel đã hết hạn hoặc không tồn tại. Vui lòng thực hiện xuất lại nếu cần.",
        )
    content, filename, media_type, dist_id = entry
    if dist_id is not None:
        ensure_entity_in_distributor_scope(current_user, dist_id)
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


@router.post("/dms-consolidation/restore-cancelled")
def restore_cancelled_tax_stock_invoices(
    payload: RestoreCancelledInvoicesRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Khôi phục các nhóm hóa đơn bị Đã hủy (Thiếu tồn thuế) về trạng thái Chờ xuất để xuất bù khi đã có tồn kho thuế."""
    effective_dist_id = _enforce_user_distributor_scope(current_user, payload.distributor_id)
    ids = [int(i) for i in payload.invoice_ids if i]
    if not ids:
        raise HTTPException(status_code=400, detail="Chưa chọn hóa đơn cần khôi phục.")

    stmt = select(IssuedInvoice).where(
        IssuedInvoice.id.in_(ids),
        IssuedInvoice.status == "CANCELLED",
        IssuedInvoice.provider_status == "CANCELLED_TAX_STOCK",
    )
    if effective_dist_id is not None:
        stmt = stmt.where(IssuedInvoice.distributor_id == effective_dist_id)

    records = db.scalars(stmt).all()
    if not records:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy bản ghi Đã hủy (Thiếu tồn thuế) hợp lệ để khôi phục.",
        )

    from app.services.accounting_period_service import ensure_period_not_locked

    restored_count = len(records)
    for rec in records:
        ensure_period_not_locked(
            db,
            rec.issued_at or rec.created_at,
            distributor_id=rec.distributor_id,
            action_label="khôi phục hóa đơn đã hủy",
        )
        db.delete(rec)
    db.commit()

    return {
        "restored_count": restored_count,
        "message": f"Đã khôi phục {restored_count} nhóm hóa đơn về trạng thái Chờ xuất.",
    }


class GdtSoldInvoiceSyncRequest(BaseModel):
    distributor_id: int | None = None
    tax_credential_id: int
    from_date: date
    to_date: date
    bearer_token: str | None = None


@router.post("/gdt-sold-invoices/sync")
def sync_gdt_sold_invoices_endpoint(
    payload: GdtSoldInvoiceSyncRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Đồng bộ Hóa đơn BÁN RA từ Cổng Tổng cục Thuế & tự động đối chiếu với lô nháp/Excel Viettel."""
    from app.services.gdt_sales_invoice_service import sync_gdt_sold_invoices

    if payload.from_date > payload.to_date:
        raise HTTPException(status_code=400, detail="Từ ngày không được lớn hơn Đến ngày.")

    effective_dist_id = resolve_distributor_scope(
        current_user,
        payload.distributor_id,
        require_for_write=True,
    )
    cred = db.get(TaxAuthorityCredential, payload.tax_credential_id)
    if not cred or cred.distributor_id != effective_dist_id:
        raise HTTPException(status_code=404, detail="Không tìm thấy tài khoản CQT thuộc Nhà phân phối này.")

    token = (payload.bearer_token or "").strip() or (cred.bearer_token or "").strip()
    if not token:
        raise HTTPException(
            status_code=400,
            detail="Tài khoản CQT chưa có Bearer Token hợp lệ. Vui lòng đăng nhập CQT trước khi đồng bộ.",
        )

    try:
        result = sync_gdt_sold_invoices(
            db,
            distributor_id=effective_dist_id,
            tax_credential_id=cred.id,
            from_date=payload.from_date,
            to_date=payload.to_date,
            bearer_token=token,
        )
    except PermissionError:
        raise HTTPException(
            status_code=401,
            detail="CQT_TOKEN_EXPIRED: Phiên đăng nhập Cổng Thuế đã hết hạn. Vui lòng đăng nhập lại.",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"success": True, **result}


@router.get("/gdt-sold-invoices/reconciliation-report")
def get_gdt_sold_reconciliation_report(
    distributor_id: int | None = None,
    seller_tax_code: str | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Báo cáo đối chiếu 3 chiều: Lô đã xuất Excel (DRAFT) <-> Hóa đơn bán ra thực tế trên Cổng CQT."""
    from app.services.gdt_sales_invoice_service import get_sales_reconciliation_report

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    return get_sales_reconciliation_report(
        db,
        distributor_id=effective_dist_id,
        seller_tax_code=seller_tax_code,
        from_date=from_date,
        to_date=to_date,
    )


class MonthlySnapshotRebuildRequest(BaseModel):
    distributor_id: int | None = None
    year_month: str  # YYYY-MM
    company_tax_code: str | None = None
    include_draft: bool = True


@router.post("/tax-inventory/monthly-snapshots/rebuild")
def rebuild_monthly_tax_snapshots_endpoint(
    payload: MonthlySnapshotRebuildRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Tính lại & lưu Snapshot Tồn kho Thuế chốt tháng (TK 156 / TK 632) vào PostgreSQL."""
    from app.services.tax_inventory_service import rebuild_monthly_tax_inventory_snapshots

    effective_dist_id = _enforce_user_distributor_scope(current_user, payload.distributor_id)
    try:
        res = rebuild_monthly_tax_inventory_snapshots(
            db,
            distributor_id=effective_dist_id,
            year_month=payload.year_month,
            company_tax_code=payload.company_tax_code,
            include_draft=payload.include_draft,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, **res}


@router.get("/tax-inventory/monthly-snapshots")
def list_monthly_tax_snapshots_endpoint(
    year_month: str,
    distributor_id: int | None = None,
    company_tax_code: str | None = None,
    search: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Đọc nhanh bảng Snapshot Tồn kho Thuế theo tháng (O(1) SQL)."""
    from app.services.tax_inventory_service import list_monthly_tax_inventory_snapshots

    effective_dist_id = _enforce_user_distributor_scope(current_user, distributor_id)
    try:
        return list_monthly_tax_inventory_snapshots(
            db,
            distributor_id=effective_dist_id,
            year_month=year_month,
            company_tax_code=company_tax_code,
            search=search,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ==============================================================================
# KIOTVIET INTERACTIVE LOGIN (Tài khoản + Mật khẩu + OTP / Dán Token hoặc cURL)
# ==============================================================================

_KIOTVIET_OTP_SESSIONS: dict[str, dict[str, Any]] = {}


def _cleanup_expired_kiotviet_sessions() -> None:
    now_ts = datetime.utcnow().timestamp()
    expired = [k for k, v in _KIOTVIET_OTP_SESSIONS.items() if now_ts - float(v.get("created_at", 0)) > 600]
    for k in expired:
        _KIOTVIET_OTP_SESSIONS.pop(k, None)


def _decode_kiotviet_jwt_meta(token: str) -> dict[str, Any]:
    import base64 as _b64

    clean = (token or "").strip()
    if clean.lower().startswith("bearer "):
        clean = clean[7:].strip()
    parts = clean.split(".")
    if len(parts) < 2:
        return {"token": clean}
    payload_b64 = parts[1] + ("=" * (-len(parts[1]) % 4))
    try:
        decoded = json.loads(_b64.urlsafe_b64decode(payload_b64).decode("utf-8"))
        if not isinstance(decoded, dict):
            return {"token": clean}
        exp_ts = decoded.get("exp")
        expires_at = datetime.utcfromtimestamp(int(exp_ts)).isoformat() + "Z" if exp_ts else None
        days_left = max(0, int((int(exp_ts) - datetime.utcnow().timestamp()) // 86400)) if exp_ts else None
        return {
            "token": clean,
            "retailer": str(decoded.get("kvrcode") or "").strip().lower() or None,
            "username": str(decoded.get("preferred_username") or "").strip() or None,
            "branch_id": int(decoded["kvbid"]) if decoded.get("kvbid") not in (None, "") else None,
            "group_id": str(decoded["kvrgid"]).strip() if decoded.get("kvrgid") not in (None, "") else None,
            "expires_at": expires_at,
            "days_left": days_left,
        }
    except Exception:
        return {"token": clean}


class KiotVietLoginStartRequest(BaseModel):
    retailer: str = ""
    username: str
    password: str


class KiotVietVerifyOtpRequest(BaseModel):
    session_id: str
    otp_code: str
    channel: str = "phone"


class KiotVietParseTokenRequest(BaseModel):
    raw_input: str
    retailer: str = ""


@router.post("/kiotviet/login-start")
def kiotviet_login_start(
    payload: KiotVietLoginStartRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Bước 1 đăng nhập KiotViet: gửi tài khoản/mật khẩu, trả về Bearer token ngay hoặc yêu cầu OTP."""
    import uuid as _uuid

    _cleanup_expired_kiotviet_sessions()
    raw_user = (payload.username or "").strip()
    retailer = (payload.retailer or "").strip().lower()
    clean_user = raw_user
    if "/" in raw_user:
        parts = raw_user.split("/", 1)
        if not retailer:
            retailer = parts[0].strip().lower()
        clean_user = parts[1].strip()
    if not retailer:
        raise HTTPException(status_code=400, detail="Vui lòng nhập Tên gian hàng KiotViet (VD: npploithien01).")
    if not clean_user or not payload.password:
        raise HTTPException(status_code=400, detail="Vui lòng nhập đầy đủ Tên đăng nhập và Mật khẩu KiotViet.")

    headers = {
        "Retailer": retailer,
        "Origin": f"https://{retailer}.kiotviet.vn",
        "Referer": f"https://{retailer}.kiotviet.vn/",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Content-Type": "application/json",
    }
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            resp = client.post(
                "https://api-man1.kiotviet.vn/api/account/login",
                json={"model": {"UserName": clean_user, "Password": payload.password, "RememberMe": True}},
                headers=headers,
            )
            if resp.status_code != 200:
                raise HTTPException(status_code=400, detail=f"KiotViet trả HTTP {resp.status_code}: {resp.text[:250]}")
            data = resp.json() if resp.content else {}
            if not isinstance(data, dict):
                raise HTTPException(status_code=400, detail="Phản hồi đăng nhập từ KiotViet không hợp lệ.")
            model = data.get("model") if isinstance(data.get("model"), dict) else {}
            if model.get("ShowCaptcha") or data.get("ShowCaptcha"):
                raise HTTPException(
                    status_code=400,
                    detail="KiotViet đang yêu cầu Captcha. Vui lòng đăng nhập trên trình duyệt rồi dùng tab 'Dán Token / cURL'.",
                )
            if data.get("error"):
                raise HTTPException(status_code=400, detail=f"KiotViet từ chối đăng nhập: {data.get('error')}")

            token = ""
            for key in ("Token", "token", "AccessToken", "accessToken", "BearerToken", "bearerToken"):
                if data.get(key):
                    token = str(data[key]).strip()
                    break
            if token:
                meta = _decode_kiotviet_jwt_meta(token)
                return {
                    "status": "AUTHENTICATED",
                    "token": meta["token"],
                    "retailer": meta.get("retailer") or retailer,
                    "username": f"{meta.get('retailer') or retailer}/{meta.get('username') or clean_user}",
                    "branch_id": meta.get("branch_id") or data.get("currentBranch"),
                    "expires_at": meta.get("expires_at"),
                    "days_left": meta.get("days_left"),
                    "message": "Đăng nhập KiotViet thành công và đã lấy Bearer token.",
                }

            if (
                data.get("isOTPVerifcationRequired") is True
                or data.get("isForce2FAFlow") is True
                or model.get("isOTPVerifcationRequired") is True
            ):
                session_id = _uuid.uuid4().hex
                two_fa_methods = [
                    {"channel": str(m.get("channel") or "phone"), "masked": str(m.get("masked") or "")}
                    for m in (data.get("twoFaMethods") or [])
                    if isinstance(m, dict)
                ]
                _KIOTVIET_OTP_SESSIONS[session_id] = {
                    "created_at": datetime.utcnow().timestamp(),
                    "retailer": retailer,
                    "username": clean_user,
                    "cookies": dict(client.cookies),
                    "headers": headers,
                    "current_branch": data.get("currentBranch"),
                }
                masked_desc = ", ".join(
                    f"{m['channel']} ({m['masked']})" if m["masked"] else m["channel"]
                    for m in two_fa_methods
                )
                return {
                    "status": "OTP_REQUIRED",
                    "session_id": session_id,
                    "retailer": retailer,
                    "two_fa_methods": two_fa_methods,
                    "message": (
                        f"KiotViet yêu cầu xác thực OTP ({masked_desc or '2FA'}). "
                        "Nhập mã OTP hoặc chuyển sang tab 'Dán Token / cURL' từ trình duyệt đã đăng nhập."
                    ),
                }

            raise HTTPException(
                status_code=400,
                detail="KiotViet không trả về Bearer token. Vui lòng kiểm tra lại tài khoản/mật khẩu hoặc dùng tab 'Dán Token / cURL'.",
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Không thể kết nối máy chủ KiotViet: {exc}") from exc


@router.post("/kiotviet/login-verify-otp")
def kiotviet_login_verify_otp(
    payload: KiotVietVerifyOtpRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Bước 2 đăng nhập KiotViet: xác thực mã OTP để lấy Bearer token."""
    _cleanup_expired_kiotviet_sessions()
    sess = _KIOTVIET_OTP_SESSIONS.get(payload.session_id)
    if not sess:
        raise HTTPException(status_code=400, detail="Phiên OTP đã hết hạn. Vui lòng bấm Đăng nhập lại.")
    otp_code = (payload.otp_code or "").strip()
    if not otp_code:
        raise HTTPException(status_code=400, detail="Vui lòng nhập mã OTP.")

    retailer = sess["retailer"]
    clean_user = sess["username"]
    headers = dict(sess["headers"])
    cookies = dict(sess["cookies"])

    verify_candidates = [
        ("https://api-man1.kiotviet.vn/api/account/verify-otp", {"otp": otp_code, "code": otp_code, "channel": payload.channel}),
        ("https://api-man1.kiotviet.vn/api/account/verifyotp", {"Otp": otp_code, "Code": otp_code, "Channel": payload.channel}),
        ("https://api-man1.kiotviet.vn/api/account/login", {"model": {"UserName": clean_user, "Otp": otp_code, "OtpCode": otp_code, "RememberMe": True}}),
    ]
    last_err = ""
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True, cookies=cookies) as client:
            for endpoint, body in verify_candidates:
                resp = client.post(endpoint, json=body, headers=headers)
                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code}"
                    continue
                data = resp.json() if resp.content else {}
                if not isinstance(data, dict):
                    continue
                token = ""
                for key in ("Token", "token", "AccessToken", "accessToken", "BearerToken", "bearerToken"):
                    if data.get(key):
                        token = str(data[key]).strip()
                        break
                if token:
                    _KIOTVIET_OTP_SESSIONS.pop(payload.session_id, None)
                    meta = _decode_kiotviet_jwt_meta(token)
                    return {
                        "status": "AUTHENTICATED",
                        "token": meta["token"],
                        "retailer": meta.get("retailer") or retailer,
                        "username": f"{meta.get('retailer') or retailer}/{meta.get('username') or clean_user}",
                        "branch_id": meta.get("branch_id") or sess.get("current_branch"),
                        "expires_at": meta.get("expires_at"),
                        "days_left": meta.get("days_left"),
                        "message": "Xác thực OTP thành công và đã lấy Bearer token KiotViet.",
                    }
                if data.get("error") or data.get("message"):
                    last_err = str(data.get("error") or data.get("message"))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi khi xác thực OTP KiotViet: {exc}") from exc

    raise HTTPException(
        status_code=400,
        detail=(
            f"Không thể xác thực OTP tự động ({last_err or 'KiotViet yêu cầu xác thực trên web'}). "
            "Bạn hãy dùng tab 'Dán Token / cURL' từ trình duyệt đã đăng nhập KiotViet."
        ),
    )


@router.post("/kiotviet/parse-token")
def kiotviet_parse_and_verify_token(
    payload: KiotVietParseTokenRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Trích xuất Bearer JWT từ chuỗi Token thô hoặc cURL (DevTools), giải mã gian hàng & kiểm tra trực tiếp."""
    import re as _re
    from app.services.supplier_connectors import parse_curl_command

    raw = (payload.raw_input or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Vui lòng dán Bearer token hoặc lệnh cURL từ trình duyệt KiotViet.")

    match = _re.search(r"(eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)", raw)
    if not match:
        raise HTTPException(
            status_code=400,
            detail="Không tìm thấy chuỗi Bearer JWT (bắt đầu bằng 'eyJ...') trong nội dung bạn dán.",
        )
    token = match.group(1)
    meta = _decode_kiotviet_jwt_meta(token)

    parsed_headers: dict[str, str] = {}
    if "curl" in raw.lower() or "-H" in raw:
        try:
            curl_info = parse_curl_command(raw)
            parsed_headers = {k.lower(): str(v).strip() for k, v in (curl_info.get("headers") or {}).items()}
        except Exception:
            parsed_headers = {}

    retailer = (
        meta.get("retailer")
        or parsed_headers.get("retailer")
        or parsed_headers.get("x-retailer-code")
        or (payload.retailer or "").strip().lower()
    )
    if not retailer:
        raise HTTPException(status_code=400, detail="Không xác định được tên gian hàng (kvrcode) từ token.")
    retailer = retailer.strip().lower()

    branch_id = meta.get("branch_id")
    if parsed_headers.get("branchid"):
        try:
            branch_id = int(parsed_headers["branchid"])
        except ValueError:
            pass
    group_id = parsed_headers.get("x-group-id") or meta.get("group_id")
    fingerprint_key = parsed_headers.get("fingerprintkey") or None

    headers = {
        "Accept": "application/json",
        "Retailer": retailer,
        "X-RETAILER-CODE": retailer,
        "Origin": f"https://{retailer}.kiotviet.vn",
        "Referer": f"https://{retailer}.kiotviet.vn/",
        "Authorization": f"Bearer {token}",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
    }
    if branch_id is not None:
        headers["BranchId"] = str(branch_id)
    if group_id:
        headers["X-GROUP-ID"] = str(group_id)

    branches: list[dict[str, Any]] = []
    branch_name: str | None = None
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            resp = client.get(
                "https://api-man1.kiotviet.vn/api/invoices",
                params={"format": "json", "$top": "1"},
                headers=headers,
            )
            if resp.status_code in (401, 403):
                raise HTTPException(status_code=400, detail="Bearer token KiotViet đã hết hạn hoặc không hợp lệ (HTTP 401/403).")
            if resp.status_code != 200:
                raise HTTPException(status_code=400, detail=f"KiotViet trả HTTP {resp.status_code} khi kiểm tra token.")
            try:
                br_resp = client.get(
                    "https://api-man1.kiotviet.vn/api/branchs",
                    params={"format": "json"},
                    headers=headers,
                )
                if br_resp.status_code == 200:
                    br_payload = br_resp.json()
                    br_items = br_payload.get("Data") if isinstance(br_payload, dict) else br_payload
                    if isinstance(br_items, list):
                        for item in br_items:
                            if isinstance(item, dict) and item.get("Id") is not None:
                                bid = int(item["Id"])
                                bname = str(item.get("Name") or f"Chi nhánh {bid}").strip()
                                branches.append({"id": bid, "name": bname})
                                if branch_id is not None and bid == branch_id:
                                    branch_name = bname
            except Exception:
                pass
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Không thể kết nối KiotViet để kiểm tra token: {exc}") from exc

    user_part = meta.get("username") or ""
    full_username = f"{retailer}/{user_part}" if user_part else retailer
    days_left = meta.get("days_left")
    days_str = f" (còn khoảng {days_left} ngày)" if days_left is not None else ""
    branch_str = (
        f" · Chi nhánh: {branch_name} ({branch_id})"
        if branch_name and branch_id is not None
        else (f" · Chi nhánh: {branch_id}" if branch_id is not None else "")
    )
    return {
        "status": "AUTHENTICATED",
        "token": token,
        "retailer": retailer,
        "username": full_username,
        "branch_id": branch_id,
        "branch_ids": [branch_id] if branch_id is not None else [],
        "branch_name": branch_name,
        "branches": branches,
        "group_id": group_id,
        "fingerprint_key": fingerprint_key,
        "expires_at": meta.get("expires_at"),
        "days_left": days_left,
        "message": f"Token hợp lệ! Gian hàng: {retailer}{branch_str}{days_str}.",
    }


# ==============================================================================
# INTRUSTDSS E-INVOICE DIRECT API ENDPOINTS (TEMPLATES, SYNC STATUS, WEBHOOK)
# ==============================================================================


class IntrustSyncStatusRequest(BaseModel):
    distributor_id: int | None = None
    invoice_ids: list[int] = Field(default_factory=list)
    other_ids: list[str] = Field(default_factory=list)
    xml_type: int | None = None


class IntrustWebhookResultPayload(BaseModel):
    id: str
    other_id: str
    status: str
    link_pdf_file: str | None = None
    tax_authority_code: str | None = None
    error_content_invoice: str | None = None


@router.post("/configs/{config_id}/intrust/templates")
def fetch_intrust_templates(
    config_id: int,
    taxcode: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Kiểm tra kết nối IntrustDSS (/v1/login) và lấy danh sách mẫu hóa đơn (/v1/getTemplate)."""
    cfg = db.get(DistributorInvoiceConfig, config_id)
    if cfg is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy cấu hình hóa đơn điện tử.")

    if not is_super_admin_user(current_user) and current_user.distributor_id != cfg.distributor_id:
        raise HTTPException(status_code=403, detail="Bạn không có quyền truy cập cấu hình của NPP này.")

    dist = db.get(Distributor, cfg.distributor_id)
    taxcode = (taxcode or "").strip() or (dist.tax_code if dist else "") or ""
    password = decrypt_supplier_secret(cfg.encrypted_secret) or ""

    try:
        client = IntrustEInvoiceClient(
            taxcode=taxcode,
            username=(cfg.username or "").strip(),
            password=password,
            base_url=cfg.api_url,
        )
        templates = client.get_templates()
    except IntrustEInvoiceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "status": "success",
        "config_id": cfg.id,
        "taxcode": taxcode,
        "count": len(templates),
        "templates": templates,
    }


@router.post("/issued/intrust/sync-status")
def sync_intrust_invoice_statuses(
    payload: IntrustSyncStatusRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Đồng bộ trạng thái CQT, số hóa đơn, mã tra cứu và link PDF từ IntrustDSS (/v1/getInvoiceByOtherIds)."""
    stmt = select(IssuedInvoice).where(
        func.upper(IssuedInvoice.provider) == "INTRUST",
        IssuedInvoice.other_id.is_not(None),
        or_(
            IssuedInvoice.provider_status.is_(None),
            IssuedInvoice.provider_status.notin_(("DMS_REVIEW_PENDING", "DMS_PUBLISH_REJECTED")),
        ),
    )

    if not is_super_admin_user(current_user) and current_user.distributor_id is not None:
        stmt = stmt.where(IssuedInvoice.distributor_id == current_user.distributor_id)
    elif payload.distributor_id is not None:
        stmt = stmt.where(IssuedInvoice.distributor_id == payload.distributor_id)

    if payload.invoice_ids:
        stmt = stmt.where(IssuedInvoice.id.in_(payload.invoice_ids))
    if payload.other_ids:
        stmt = stmt.where(IssuedInvoice.other_id.in_(payload.other_ids))

    invoices = db.scalars(stmt.order_by(IssuedInvoice.id.desc()).limit(100)).all()
    if not invoices:
        return {"status": "success", "synced_count": 0, "invoices": []}

    # Nhóm theo invoice_config_id để dùng đúng tài khoản/URL
    by_config: dict[int | None, list[IssuedInvoice]] = defaultdict(list)
    for inv in invoices:
        by_config[inv.invoice_config_id].append(inv)

    updated_items: list[dict[str, Any]] = []
    for cfg_id, inv_group in by_config.items():
        cfg = db.get(DistributorInvoiceConfig, cfg_id) if cfg_id else None
        if cfg is None:
            continue
        dist = db.get(Distributor, cfg.distributor_id)
        taxcode = (inv_group[0].seller_tax_code or (dist.tax_code if dist else "") or "").strip()
        password = decrypt_supplier_secret(cfg.encrypted_secret) or ""
        other_ids = [inv.other_id for inv in inv_group if inv.other_id]

        try:
            client = IntrustEInvoiceClient(
                taxcode=taxcode,
                username=(cfg.username or "").strip(),
                password=password,
                base_url=cfg.api_url,
            )
            remote_list = client.get_invoices_by_other_ids(other_ids, xml_type=payload.xml_type)
        except IntrustEInvoiceError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        remote_by_other_id = {str(r.get("other_id") or "").strip(): r for r in remote_list if r.get("other_id")}
        for inv in inv_group:
            remote = remote_by_other_id.get(str(inv.other_id or "").strip())
            if not remote:
                if (inv.provider_status or "").upper() == "DMS_ISSUING":
                    inv.provider_status = "DMS_ISSUE_UNCERTAIN"
                    inv.provider_error = (
                        "Intrust chưa trả về hóa đơn theo mã đối soát. "
                        "Cần kiểm tra trên cổng Intrust trước khi gửi lại."
                    )
                    db.add(inv)
                    updated_items.append(
                        {
                            "id": inv.id,
                            "other_id": inv.other_id,
                            "provider_status": inv.provider_status,
                            "status": inv.status,
                            "message": inv.provider_error,
                        }
                    )
                continue

            if remote.get("id"):
                inv.external_invoice_id = str(remote["id"])
            if remote.get("invoice_number"):
                inv.invoice_number = str(remote["invoice_number"])
            if remote.get("verify_code"):
                inv.verify_code = str(remote["verify_code"])
            if remote.get("link_pdf_file"):
                inv.link_pdf_file = str(remote["link_pdf_file"])
            if remote.get("tax_authority_code"):
                inv.tax_authority_code = str(remote["tax_authority_code"])
            if remote.get("status"):
                inv.provider_status = str(remote["status"])
                inv.status = map_intrust_status_to_internal(inv.provider_status, default_status=inv.status)
                if inv.status in ("CANCELLED", "REPLACED"):
                    from app.services.einvoice_gateway import release_invoice_order_links
                    release_invoice_order_links(db, inv.id)
            inv.provider_error = str(remote.get("error_content_invoice") or "") or None
            db.add(inv)
            updated_items.append(
                {
                    "id": inv.id,
                    "other_id": inv.other_id,
                    "invoice_number": inv.invoice_number,
                    "status": inv.status,
                    "provider_status": inv.provider_status,
                    "tax_authority_code": inv.tax_authority_code,
                    "verify_code": inv.verify_code,
                    "link_pdf_file": inv.link_pdf_file,
                    "provider_error": inv.provider_error,
                }
            )

    db.commit()
    return {
        "status": "success",
        "synced_count": len(updated_items),
        "invoices": updated_items,
    }


@router.post("/webhooks/intrust/result")
def receive_intrust_webhook_result(
    payload: IntrustWebhookResultPayload,
    db: Session = Depends(get_db),
    authorization: str | None = Header(default=None, alias="Authorization"),
):
    """Webhook nhận kết quả phản hồi của Tổng cục Thuế từ IntrustDSS (POST /getResult)."""
    import base64
    import os
    import secrets

    expected_user = (os.getenv("INTRUST_WEBHOOK_USERNAME") or "").strip()
    expected_pass = (os.getenv("INTRUST_WEBHOOK_PASSWORD") or "").strip()
    if expected_user and expected_pass:
        auth_ok = False
        if authorization and authorization.startswith("Basic "):
            try:
                decoded = base64.b64decode(authorization[6:].strip()).decode("utf-8")
                u, _, p = decoded.partition(":")
                auth_ok = secrets.compare_digest(u, expected_user) and secrets.compare_digest(p, expected_pass)
            except Exception:
                auth_ok = False
        if not auth_ok:
            raise HTTPException(status_code=401, detail="Unauthorized webhook credentials.")

    inv = db.scalar(
        select(IssuedInvoice).where(
            or_(
                IssuedInvoice.other_id == payload.other_id,
                IssuedInvoice.external_invoice_id == payload.id,
            )
        )
    )
    if inv is None:
        return {
            "status": "error",
            "code": "IWE109",
            "message": f"Không tìm thấy hóa đơn với other_id={payload.other_id}",
        }

    inv.external_invoice_id = payload.id or inv.external_invoice_id
    inv.provider_status = payload.status
    inv.status = map_intrust_status_to_internal(payload.status, default_status=inv.status)
    if payload.link_pdf_file:
        inv.link_pdf_file = payload.link_pdf_file
    if payload.tax_authority_code:
        inv.tax_authority_code = payload.tax_authority_code
    inv.provider_error = payload.error_content_invoice or None
    db.add(inv)
    db.commit()

    return {
        "status": "success",
        "code": "IWS001",
        "message": "Cập nhật kết quả hóa đơn thành công.",
    }


class DmsConsolidationIntrustIssueRequest(BaseModel):
    from_date: date
    to_date: date
    date_field: str = "order_date"
    distributor_id: int | None = None
    company_id: int | None = None
    supplier_code: str | None = None
    default_vat_rate: float = 8.0
    exclude_invoiced: bool = True
    only_delivered: bool | None = None
    allow_missing_tax_as_retail: bool = False
    exclude_shortage_items: bool = False
    group_keys: list[str] = Field(min_length=1)
    invoice_config_id: int | None = None
    publish_immediately: bool = False
    internal_review_only: bool = False
    custom_note: str = ""


class PublishIntrustReviewDraftRequest(BaseModel):
    confirm_not_issued: bool = False


def _resolve_default_intrust_config(
    db: Session,
    distributor_id: int | None,
) -> DistributorInvoiceConfig | None:
    """Chọn cấu hình IntrustDSS mặc định cho hóa đơn thường (tránh chọn nhầm mẫu bán lẻ Mẫu M khi đã có mẫu thường)."""
    import re

    cfg_stmt = select(DistributorInvoiceConfig).where(
        func.upper(DistributorInvoiceConfig.provider) == "INTRUST",
        DistributorInvoiceConfig.status == "active",
    )
    if distributor_id is not None:
        cfg_stmt = cfg_stmt.where(DistributorInvoiceConfig.distributor_id == distributor_id)
    candidates = list(
        db.scalars(
            cfg_stmt.order_by(DistributorInvoiceConfig.is_default.desc(), DistributorInvoiceConfig.id.desc())
        ).all()
    )
    if not candidates:
        return None

    retail_m_series_re = re.compile(r"^[1-6]?[CK]\d{2}M", re.IGNORECASE)

    def _is_retail_m_cfg(c: DistributorInvoiceConfig) -> bool:
        layout = c.form_layout_config if isinstance(c.form_layout_config, dict) else {}
        if layout.get("is_retail_m_template") is True:
            return True
        ser = (c.invoice_series or "").strip()
        if ser and retail_m_series_re.match(ser):
            return True
        name_u = (c.config_name or "").strip().upper()
        return "MẪU M" in name_u or "MAU M" in name_u

    non_retail = [c for c in candidates if not _is_retail_m_cfg(c)]
    return non_retail[0] if non_retail else candidates[0]


def _build_intrust_preview_lines_from_group_items(
    grp_items: list[dict[str, Any]],
    default_vat_rate: float = 8.0,
) -> list[Any]:
    """Chuyển danh sách item của nhóm gom DMS thành PreviewInvoiceLine chuẩn IntrustDSS.

    - Nhận diện đúng hàng khuyến mại qua `is_promo` / `is_promotion` / `item_type` (`item_nature=2`).
    - Giữ nguyên các dòng `DISCOUNT` (`item_nature=3`) và `NOTE` (`item_nature=4`).
    - Nếu các dòng hàng hóa thường có `discount_amount > 0` (chiết khấu thương mại), tách phần chiết khấu
      thành dòng `DISCOUNT` (`item_nature=3`) theo từng mức thuế suất VAT (khớp bảng hiển thị UI & mẫu IntrustDSS).
    """
    from app.services.einvoice_gateway import PreviewInvoiceLine

    preview_lines: list[PreviewInvoiceLine] = []
    discount_by_vat: dict[float, float] = {}
    discount_promo_names: dict[float, list[str]] = {}
    gross_vat_by_vat: dict[float, float] = {}
    net_before_by_vat: dict[float, float] = {}

    for it in grp_items:
        raw_type = str(it.get("item_type") or it.get("item_nature") or "").strip().upper()
        if raw_type in {"DISCOUNT", "NOTE", "PROMOTION"}:
            item_type = raw_type
        elif bool(it.get("is_promo") or it.get("is_promotion")):
            item_type = "PROMOTION"
        else:
            item_type = "NORMAL"

        qty = float(it.get("quantity") or 0.0)
        vat_rate = float(it.get("vat_rate") if it.get("vat_rate") is not None else default_vat_rate)
        disc_amt = round(float(it.get("discount_amount") or 0.0), 2)
        net_amt = round(float(it.get("amount_before_tax") or 0.0), 2)

        if item_type == "NORMAL" and disc_amt > 0:
            gross_amt = round(net_amt + disc_amt, 2)
            gross_unit_price = round(gross_amt / qty, 4) if qty > 0 else float(it.get("unit_price") or 0.0)
            gross_vat = round(gross_amt * vat_rate / 100.0, 2) if vat_rate > 0 else 0.0
            gross_total = round(gross_amt + gross_vat, 2)

            discount_by_vat[vat_rate] = round(discount_by_vat.get(vat_rate, 0.0) + disc_amt, 2)
            p_name = str(it.get("promotion_name") or "").strip()
            if p_name:
                names = discount_promo_names.setdefault(vat_rate, [])
                if p_name not in names:
                    names.append(p_name)

            line_unit_price = gross_unit_price
            line_amt_before = gross_amt
            line_vat_amt = gross_vat
            line_total_amt = gross_total
        else:
            line_unit_price = float(it.get("unit_price") or 0.0)
            line_amt_before = net_amt
            line_vat_amt = round(float(it.get("vat_amount") or 0.0), 2)
            line_total_amt = round(float(it.get("total_amount") or (line_amt_before + line_vat_amt)), 2)

        if item_type not in {"DISCOUNT", "NOTE"}:
            gross_vat_by_vat[vat_rate] = round(gross_vat_by_vat.get(vat_rate, 0.0) + line_vat_amt, 2)
            net_before_by_vat[vat_rate] = round(net_before_by_vat.get(vat_rate, 0.0) + net_amt, 2)

        preview_lines.append(
            PreviewInvoiceLine(
                line_number=len(preview_lines) + 1,
                item_type=item_type,
                product_code=str(it.get("product_code") or it.get("invoice_product_code") or ""),
                product_name=str(it.get("product_name") or it.get("invoice_product_name") or "Hàng hóa"),
                unit_name=str(it.get("unit_name") or "Đơn vị"),
                quantity=qty,
                unit_price=line_unit_price,
                discount_rate=0.0,
                discount_amount=0.0,
                amount_before_tax=line_amt_before,
                vat_rate=vat_rate,
                vat_amount=line_vat_amt,
                total_amount=line_total_amt,
            )
        )

    for vat_rate, disc_before in sorted(discount_by_vat.items()):
        if round(disc_before, 2) <= 0:
            continue
        disc_before_r = round(disc_before, 2)
        naive_disc_vat = round(disc_before_r * vat_rate / 100.0, 2) if vat_rate > 0 else 0.0
        # Cân chỉnh sai số làm tròn VAT nhỏ (±0.01..0.10đ) giữa tổng các dòng và tổng thuế thuần theo mức VAT
        target_net_vat = round(net_before_by_vat.get(vat_rate, 0.0) * vat_rate / 100.0, 2) if vat_rate > 0 else 0.0
        adjusted_disc_vat = round(gross_vat_by_vat.get(vat_rate, 0.0) - target_net_vat, 2)
        if vat_rate > 0 and adjusted_disc_vat >= 0 and abs(adjusted_disc_vat - naive_disc_vat) <= 0.10:
            disc_vat = adjusted_disc_vat
        else:
            disc_vat = naive_disc_vat
        disc_total = round(disc_before_r + disc_vat, 2)
        promo_hint = "; ".join(discount_promo_names.get(vat_rate, []))
        disc_name = f"Chiết khấu thương mại ({promo_hint})"[:1000] if promo_hint else "Chiết khấu thương mại"
        preview_lines.append(
            PreviewInvoiceLine(
                line_number=len(preview_lines) + 1,
                item_type="DISCOUNT",
                product_code="CK",
                product_name=disc_name,
                unit_name="",
                quantity=0.0,
                unit_price=0.0,
                discount_rate=0.0,
                discount_amount=0.0,
                amount_before_tax=disc_before_r,
                vat_rate=vat_rate,
                vat_amount=disc_vat,
                total_amount=disc_total,
            )
        )

    return preview_lines


@router.post("/dms-consolidation/intrust-issue")
def issue_consolidated_groups_via_intrust(
    payload: DmsConsolidationIntrustIssueRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """Tạo nháp duyệt nội bộ hoặc phát hành trực tiếp hóa đơn DMS qua IntrustDSS."""
    idem_key = idempotency_key if isinstance(idempotency_key, str) else None
    is_replay, cached_resp, idem_hash = check_idempotency(
        db,
        idem_key,
        "POST:/einvoice/dms-consolidation/intrust-issue",
        payload.model_dump(mode="json"),
        user_id=getattr(current_user, "id", None),
    )
    if is_replay and cached_resp is not None:
        return cached_resp
    if payload.publish_immediately:
        require_sod_permission(
            current_user,
            "einvoice:issue",
            fallback_resource_write="einvoice:write",
            action_label="phát hành trực tiếp hóa đơn điện tử IntrustDSS",
        )
    elif payload.internal_review_only:
        require_sod_permission(
            current_user,
            "einvoice:draft",
            fallback_resource_write="einvoice:write",
            action_label="tạo nháp duyệt hóa đơn điện tử",
        )
    if payload.publish_immediately and payload.internal_review_only:
        raise HTTPException(
            status_code=400,
            detail="Không thể vừa tạo nháp duyệt nội bộ vừa phát hành ngay.",
        )
    from app.services.einvoice_gateway import (
        IntrustEInvoiceProvider,
        PreviewInvoiceDocument,
        PreviewInvoiceLine,
        number_to_vietnamese_words,
    )
    from app.services.invoice_consolidation import (
        allocate_groups_by_tax_stock,
        consolidate_dms_orders_for_invoicing,
        resolve_retail_m_invoice_config,
    )

    if payload.from_date > payload.to_date:
        raise HTTPException(status_code=400, detail="Từ ngày không được lớn hơn Đến ngày.")

    _ensure_default_distributors_seeded(db)
    effective_dist_id = _enforce_user_distributor_scope(current_user, payload.distributor_id)

    cfg: DistributorInvoiceConfig | None = None
    explicit_config_selected = bool(payload.invoice_config_id)
    if payload.invoice_config_id:
        cfg = db.get(DistributorInvoiceConfig, payload.invoice_config_id)
    else:
        cfg = _resolve_default_intrust_config(db, effective_dist_id)

    if cfg is None or (cfg.provider or "").upper() != "INTRUST":
        raise HTTPException(
            status_code=400,
            detail="Chưa có cấu hình cổng IntrustDSS (INTRUST) cho Nhà phân phối này. Vui lòng tạo trong Cấu hình NPP -> Cấu hình HĐĐT.",
        )
    ensure_entity_in_distributor_scope(current_user, cfg.distributor_id)
    from app.services.accounting_period_service import ensure_period_not_locked

    ensure_period_not_locked(
        db,
        payload.to_date,
        distributor_id=cfg.distributor_id,
        action_label="phát hành hóa đơn điện tử IntrustDSS",
    )

    dist = db.get(Distributor, cfg.distributor_id)
    if dist is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy Nhà phân phối của cấu hình IntrustDSS.")

    data = consolidate_dms_orders_for_invoicing(
        db,
        from_date=payload.from_date,
        to_date=payload.to_date,
        date_field=payload.date_field,
        distributor_id=effective_dist_id or dist.id,
        company_id=payload.company_id,
        supplier_code=payload.supplier_code,
        default_vat_rate=payload.default_vat_rate,
        exclude_invoiced=payload.exclude_invoiced,
        only_delivered=payload.only_delivered,
        allow_missing_tax_as_retail=payload.allow_missing_tax_as_retail,
        exclude_shortage_items=payload.exclude_shortage_items,
    )
    wanted_keys = set(payload.group_keys)
    selected_groups = [g for g in data["groups"] if g["group_key"] in wanted_keys and g.get("is_valid")]
    if not selected_groups:
        raise HTTPException(
            status_code=400,
            detail="Không tìm thấy nhóm hóa đơn hợp lệ khớp với lựa chọn.",
        )

    retail_m_intrust_cfg = resolve_retail_m_invoice_config(db, dist.id, provider="INTRUST")

    provider_impl = IntrustEInvoiceProvider()
    results: list[dict[str, Any]] = []
    issued_count = 0
    failed_count = 0

    if payload.exclude_shortage_items:
        selected_groups, skipped_shortage = allocate_groups_by_tax_stock(
            db,
            selected_groups,
            distributor_id=effective_dist_id or dist.id,
            exclude_shortage_items=True,
        )
        for skipped_grp, reasons in skipped_shortage:
            failed_count += 1
            results.append(
                {
                    "group_key": skipped_grp.get("group_key"),
                    "buyer_name": skipped_grp.get("buyer_name"),
                    "success": False,
                    "error": "; ".join(reasons),
                }
            )

    for grp in selected_groups:
        grp_items = grp.get("items") or []
        effective_cfg = (
            retail_m_intrust_cfg
            if (not explicit_config_selected and grp.get("use_retail_m_template") and retail_m_intrust_cfg is not None)
            else cfg
        )
        preview_lines = _build_intrust_preview_lines_from_group_items(
            grp_items,
            default_vat_rate=payload.default_vat_rate,
        )

        seller_tax = str(grp.get("company_tax_code") or dist.tax_code or "").strip()
        payment_method = "CK" if grp.get("require_bank_transfer") else (effective_cfg.default_payment_method or "TM/CK")
        total_payment = float(grp.get("total_payment") or 0.0)
        order_nums = [str(o) for o in (grp.get("order_numbers") or [])]
        doc_note = payload.custom_note.strip()
        if grp.get("use_retail_m_template"):
            doc_note = f"[Mẫu M - Bán lẻ] {doc_note}".strip()
        if int(grp.get("excluded_item_count") or 0) > 0:
            doc_note = f"{doc_note} | Đã loại {int(grp['excluded_item_count'])} dòng SP thiếu TT/tồn thuế".strip(" |")

        doc = PreviewInvoiceDocument(
            distributor_id=dist.id,
            distributor_code=dist.code,
            distributor_name=dist.name,
            seller_company_id=grp.get("company_id"),
            seller_tax_code=seller_tax,
            seller_address=dist.address or "",
            seller_phone=dist.phone or "",
            seller_bank_account=effective_cfg.seller_bank_account or "",
            seller_bank_name=effective_cfg.seller_bank_name or "",
            invoice_config_id=effective_cfg.id,
            provider="INTRUST",
            invoice_template_code=effective_cfg.invoice_template_code,
            invoice_series=effective_cfg.invoice_series,
            supplier_code=",".join(grp.get("suppliers") or []) or "DMS",
            source_order_numbers=order_nums,
            buyer_code=",".join(grp.get("customer_codes") or [])[:80],
            buyer_name=str(grp.get("buyer_name") or "Khách lẻ"),
            buyer_legal_name=str(grp.get("buyer_name") or ""),
            buyer_tax_code=str(grp.get("buyer_tax_code") or ""),
            buyer_cccd=str(grp.get("buyer_citizen_id") or ""),
            buyer_phone=str(grp.get("buyer_phone") or ""),
            buyer_address=str(grp.get("buyer_address") or "Việt Nam"),
            buyer_email=str(grp.get("buyer_email") or ""),
            use_retail_m_template=bool(grp.get("use_retail_m_template")),
            payment_method=payment_method,
            subtotal_before_tax=float(grp.get("subtotal_before_tax") or 0.0),
            discount_amount=0.0,
            vat_rate=payload.default_vat_rate,
            vat_amount=float(grp.get("vat_amount") or 0.0),
            total_payment=total_payment,
            amount_in_words=number_to_vietnamese_words(total_payment),
            note=doc_note,
            items=preview_lines,
        )

        from app.services.einvoice_gateway import (
            DuplicateInvoiceOrderError,
            ensure_orders_not_already_invoiced,
            register_invoice_order_links,
        )
        try:
            ensure_orders_not_already_invoiced(db, dist.id, order_nums)
            if payload.internal_review_only:
                issue_res = provider_impl.create_internal_review_draft(
                    doc=doc,
                    config=effective_cfg,
                )
            else:
                issue_res = provider_impl.issue_invoice(
                    doc=doc,
                    config=effective_cfg,
                    publish_immediately=payload.publish_immediately,
                )
            inv = IssuedInvoice(
                distributor_id=dist.id,
                invoice_config_id=effective_cfg.id,
                seller_company_id=doc.seller_company_id,
                seller_tax_code=seller_tax,
                provider="INTRUST",
                invoice_template_code=issue_res.get("invoice_template_code") or effective_cfg.invoice_template_code,
                invoice_series=issue_res.get("invoice_series") or effective_cfg.invoice_series,
                invoice_number=issue_res.get("invoice_number"),
                tax_authority_code=issue_res.get("tax_authority_code"),
                transaction_id=issue_res.get("transaction_id"),
                other_id=issue_res.get("other_id"),
                external_invoice_id=issue_res.get("external_invoice_id"),
                verify_code=issue_res.get("verify_code"),
                link_pdf_file=issue_res.get("link_pdf_file"),
                provider_status=issue_res.get("provider_status"),
                provider_error=issue_res.get("provider_error"),
                status=issue_res.get("status", "ISSUED" if payload.publish_immediately else "DRAFT"),
                supplier_code=doc.supplier_code[:50],
                source_order_numbers=order_nums,
                buyer_code=doc.buyer_code,
                buyer_name=doc.buyer_name,
                buyer_legal_name=doc.buyer_legal_name,
                buyer_tax_code=doc.buyer_tax_code,
                buyer_address=doc.buyer_address,
                buyer_email=doc.buyer_email,
                payment_method=doc.payment_method,
                subtotal_before_tax=doc.subtotal_before_tax,
                discount_amount=0,
                vat_rate=doc.vat_rate,
                vat_amount=doc.vat_amount,
                total_payment=doc.total_payment,
                amount_in_words=doc.amount_in_words,
                note=doc.note,
                provider_payload=issue_res.get("provider_payload", {}),
                provider_response=issue_res,
                issued_by=current_user.username if current_user else "admin",
                issued_at=datetime.utcnow() if payload.publish_immediately else None,
            )
            db.add(inv)
            db.flush()
            register_invoice_order_links(db, dist.id, inv.id, order_nums)
            for line in preview_lines:
                db.add(
                    IssuedInvoiceItem(
                        invoice_id=inv.id,
                        line_number=line.line_number,
                        item_type=line.item_type,
                        product_code=line.product_code,
                        product_name=line.product_name,
                        unit_name=line.unit_name,
                        quantity=line.quantity,
                        unit_price=line.unit_price,
                        discount_rate=0,
                        discount_amount=0,
                        amount_before_tax=line.amount_before_tax,
                        vat_rate=line.vat_rate,
                        vat_amount=line.vat_amount,
                        total_amount=line.total_amount,
                    )
                )
            if grp.get("manual_request_id"):
                mreq_obj = db.get(ManualInvoiceRequest, int(grp["manual_request_id"]))
                if mreq_obj is not None:
                    mreq_obj.status = "EXPORTED"
                    mreq_obj.issued_invoice_id = inv.id
            db.commit()
            issued_count += 1
            results.append(
                {
                    "group_key": grp["group_key"],
                    "buyer_name": doc.buyer_name,
                    "success": True,
                    "invoice_id": inv.id,
                    "invoice_number": inv.invoice_number,
                    "provider_status": inv.provider_status,
                    "link_pdf_file": inv.link_pdf_file,
                }
            )
        except DuplicateInvoiceOrderError as exc:
            db.rollback()
            results.append(
                {
                    "group_key": grp["group_key"],
                    "buyer_name": doc.buyer_name,
                    "success": False,
                    "error": str(exc),
                }
            )
        except IntrustEInvoiceError as exc:
            db.rollback()
            failed_count += 1
            results.append(
                {
                    "group_key": grp["group_key"],
                    "buyer_name": doc.buyer_name,
                    "success": False,
                    "error": str(exc),
                }
            )

    response_payload = {
        "status": "success" if failed_count == 0 else "partial",
        "publish_immediately": payload.publish_immediately,
        "issued_count": issued_count,
        "failed_count": failed_count,
        "results": results,
    }
    store_idempotency(
        db,
        idem_key,
        "POST:/einvoice/dms-consolidation/intrust-issue",
        idem_hash,
        response_payload,
        status_code=200,
        user_id=getattr(current_user, "id", None),
    )
    return response_payload


@router.post("/issued/{invoice_id}/publish-intrust-review-draft")
def publish_intrust_review_draft(
    invoice_id: int,
    payload: PublishIntrustReviewDraftRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Phát hành payload đã duyệt nội bộ, không tái tạo hóa đơn hoặc mã other_id."""
    from app.services.accounting_period_service import ensure_period_not_locked
    from app.services.einvoice_gateway import (
        DuplicateInvoiceOrderError,
        IntrustEInvoiceProvider,
        ensure_orders_not_already_invoiced,
    )

    require_sod_permission(
        current_user,
        "einvoice:issue",
        fallback_resource_write="einvoice:write",
        action_label="phát hành nháp hóa đơn Intrust đã duyệt",
    )
    inv = db.scalar(
        select(IssuedInvoice).where(IssuedInvoice.id == invoice_id).with_for_update()
    )
    if inv is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy bản nháp hóa đơn.")
    ensure_entity_in_distributor_scope(current_user, inv.distributor_id)

    provider_state = (inv.provider_status or "").strip().upper()
    if (inv.provider or "").strip().upper() != "INTRUST" or inv.status != "DRAFT":
        raise HTTPException(status_code=400, detail="Chỉ phát hành được nháp Intrust đang chờ duyệt.")
    if provider_state == "DMS_ISSUING":
        raise HTTPException(
            status_code=409,
            detail="Yêu cầu phát hành đang được xử lý/đối soát. Không gửi lại; hãy đồng bộ trạng thái Intrust.",
        )
    if provider_state not in {"DMS_REVIEW_PENDING", "DMS_ISSUE_UNCERTAIN"}:
        raise HTTPException(
            status_code=400,
            detail="Nháp này không ở trạng thái chờ duyệt nội bộ hoặc chờ xác nhận phát hành.",
        )

    cfg = db.get(DistributorInvoiceConfig, inv.invoice_config_id) if inv.invoice_config_id else None
    if cfg is None or (cfg.provider or "").strip().upper() != "INTRUST":
        raise HTTPException(status_code=400, detail="Không tìm thấy cấu hình Intrust của bản nháp.")
    ensure_entity_in_distributor_scope(current_user, cfg.distributor_id)
    if cfg.distributor_id != inv.distributor_id:
        raise HTTPException(status_code=400, detail="Cấu hình Intrust không thuộc Nhà phân phối của nháp.")

    saved_payload = inv.provider_payload if isinstance(inv.provider_payload, dict) else {}
    invoice_payload = saved_payload.get("invoice")
    other_id = str(inv.other_id or "").strip()
    if (
        not isinstance(invoice_payload, dict)
        or not other_id
        or str(invoice_payload.get("other_id") or "").strip() != other_id
    ):
        raise HTTPException(status_code=400, detail="Payload nháp không hợp lệ hoặc mã đối soát không khớp.")

    dist = db.get(Distributor, inv.distributor_id)
    seller_tax = (inv.seller_tax_code or (dist.tax_code if dist else "") or "").strip()
    password = decrypt_supplier_secret(cfg.encrypted_secret) or ""
    client = IntrustEInvoiceClient(
        taxcode=seller_tax,
        username=(cfg.username or "").strip(),
        password=password,
        base_url=cfg.api_url,
    )

    if provider_state == "DMS_ISSUE_UNCERTAIN":
        try:
            remote = client.get_invoices_by_other_ids([other_id])
        except IntrustEInvoiceError as exc:
            raise HTTPException(status_code=502, detail=f"Không đối soát được nháp với Intrust: {exc}") from exc
        if remote:
            found = remote[0]
            inv.external_invoice_id = str(found.get("id") or "") or inv.external_invoice_id
            inv.invoice_number = str(found.get("invoice_number") or "") or inv.invoice_number
            inv.invoice_series = str(found.get("invoice_series") or inv.invoice_series)
            inv.tax_authority_code = str(found.get("tax_authority_code") or "") or inv.tax_authority_code
            inv.verify_code = str(found.get("verify_code") or "") or inv.verify_code
            inv.link_pdf_file = str(found.get("link_pdf_file") or "") or inv.link_pdf_file
            inv.provider_status = str(found.get("status") or inv.provider_status)
            inv.status = map_intrust_status_to_internal(inv.provider_status, default_status=inv.status)
            inv.provider_error = str(found.get("error_content_invoice") or "") or None
            if inv.status in {"ISSUED", "SIGNED"} and inv.issued_at is None:
                inv.issued_at = datetime.utcnow()
            db.add(inv)
            db.commit()
            return {
                "status": "reconciled",
                "invoice_id": inv.id,
                "invoice_status": inv.status,
                "provider_status": inv.provider_status,
                "invoice_number": inv.invoice_number,
                "tax_authority_code": inv.tax_authority_code,
                "message": "Đã tìm thấy hóa đơn theo mã đối soát; không gửi phát hành lần nữa.",
            }
        if not payload.confirm_not_issued:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Intrust chưa trả kết quả cho mã này. Hãy kiểm tra trên cổng Intrust; "
                    "chỉ xác nhận gửi lại nếu chắc chắn hóa đơn chưa được tạo/phát hành."
                ),
            )

    ensure_period_not_locked(
        db,
        (inv.created_at or datetime.utcnow()).date(),
        distributor_id=inv.distributor_id,
        action_label="phát hành nháp hóa đơn Intrust",
    )
    try:
        ensure_orders_not_already_invoiced(
            db,
            inv.distributor_id,
            list(inv.source_order_numbers or []),
            exclude_invoice_id=inv.id,
        )
    except DuplicateInvoiceOrderError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    inv.provider_status = "DMS_ISSUING"
    inv.provider_error = None
    inv.provider_response = {"workflow_state": "DMS_ISSUING", "other_id": other_id}
    db.add(inv)
    db.commit()

    provider_impl = IntrustEInvoiceProvider()
    try:
        issue_res = provider_impl.publish_saved_payload(saved_payload, cfg, seller_tax)
    except IntrustEInvoiceError as exc:
        inv = db.get(IssuedInvoice, invoice_id)
        if inv is not None:
            inv.provider_status = "DMS_PUBLISH_REJECTED" if exc.code else "DMS_ISSUE_UNCERTAIN"
            inv.provider_error = str(exc)
            inv.provider_response = {
                "workflow_state": inv.provider_status,
                "error": str(exc),
                "code": exc.code,
                "raw_response": exc.raw_response,
            }
            db.add(inv)
            db.commit()
        raise HTTPException(
            status_code=502,
            detail=(
                f"Intrust từ chối phát hành: {exc}. Hãy sửa dữ liệu bằng cách hủy nháp và tạo lại."
                if exc.code
                else (
                    f"Chưa xác định được Intrust đã nhận yêu cầu hay chưa: {exc}. "
                    "Hãy đồng bộ/đối soát mã hóa đơn trước khi thử lại."
                )
            ),
        ) from exc

    inv = db.get(IssuedInvoice, invoice_id)
    if inv is None:
        raise HTTPException(status_code=500, detail="Không tìm thấy bản ghi nháp sau khi Intrust phản hồi.")
    inv.external_invoice_id = issue_res.get("external_invoice_id") or inv.external_invoice_id
    inv.invoice_number = issue_res.get("invoice_number") or inv.invoice_number
    inv.invoice_series = issue_res.get("invoice_series") or inv.invoice_series
    inv.invoice_template_code = issue_res.get("invoice_template_code") or inv.invoice_template_code
    inv.tax_authority_code = issue_res.get("tax_authority_code") or inv.tax_authority_code
    inv.verify_code = issue_res.get("verify_code") or inv.verify_code
    inv.link_pdf_file = issue_res.get("link_pdf_file") or inv.link_pdf_file
    inv.transaction_id = issue_res.get("transaction_id") or inv.transaction_id
    inv.provider_status = issue_res.get("provider_status")
    inv.provider_error = issue_res.get("provider_error")
    inv.status = issue_res.get("status") or "ISSUED"
    inv.provider_response = issue_res.get("raw_response") or {}
    if inv.status in {"ISSUED", "SIGNED"}:
        inv.issued_at = datetime.utcnow()
    db.add(inv)
    db.commit()
    return {
        "status": "success",
        "invoice_id": inv.id,
        "invoice_status": inv.status,
        "provider_status": inv.provider_status,
        "invoice_number": inv.invoice_number,
        "tax_authority_code": inv.tax_authority_code,
        "message": "Đã gửi phát hành đúng bản nháp đã duyệt sang Intrust.",
    }


@router.post("/issued/{invoice_id}/intrust-preview")
def preview_saved_intrust_invoice(
    invoice_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Xem PDF từ đúng payload nháp đã lưu, không tạo hoặc phát hành hóa đơn."""
    inv = db.get(IssuedInvoice, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy hóa đơn cần xem trước.")
    ensure_entity_in_distributor_scope(current_user, inv.distributor_id)
    if (inv.provider or "").strip().upper() != "INTRUST":
        raise HTTPException(status_code=400, detail="Chỉ hỗ trợ xem trước hóa đơn Intrust.")
    cfg = db.get(DistributorInvoiceConfig, inv.invoice_config_id) if inv.invoice_config_id else None
    if cfg is None or (cfg.provider or "").strip().upper() != "INTRUST":
        raise HTTPException(status_code=400, detail="Không tìm thấy cấu hình Intrust của hóa đơn.")
    saved_payload = inv.provider_payload if isinstance(inv.provider_payload, dict) else {}
    if not isinstance(saved_payload.get("invoice"), dict):
        raise HTTPException(status_code=400, detail="Hóa đơn chưa có payload để xem trước.")
    dist = db.get(Distributor, inv.distributor_id)
    seller_tax = (inv.seller_tax_code or (dist.tax_code if dist else "") or "").strip()
    client = IntrustEInvoiceClient(
        taxcode=seller_tax,
        username=(cfg.username or "").strip(),
        password=decrypt_supplier_secret(cfg.encrypted_secret) or "",
        base_url=cfg.api_url,
    )
    try:
        preview = client.preview_invoice(saved_payload)
    except IntrustEInvoiceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "status": "success",
        "file_name": preview["file_name"],
        "file_content": preview["file_content"],
        "invoice_series": inv.invoice_series,
        "buyer_name": inv.buyer_name,
    }


class IntrustBusinessInfoLookupRequest(BaseModel):
    tax_code: str = Field(min_length=1, max_length=50)
    distributor_id: int | None = None
    invoice_config_id: int | None = None
    seller_tax_code: str | None = None


@router.post("/intrust/business-info")
def lookup_intrust_business_info(
    payload: IntrustBusinessInfoLookupRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Tra cứu thông tin người nộp thuế theo MST qua IntrustDSS (/integrate/partner/customers/business-info)."""
    _ensure_default_distributors_seeded(db)
    effective_dist_id = _enforce_user_distributor_scope(current_user, payload.distributor_id)

    cfg: DistributorInvoiceConfig | None = None
    explicit_config_selected = bool(payload.invoice_config_id)
    if payload.invoice_config_id:
        cfg = db.get(DistributorInvoiceConfig, payload.invoice_config_id)
    else:
        cfg = _resolve_default_intrust_config(db, effective_dist_id)

    if cfg is None or (cfg.provider or "").upper() != "INTRUST":
        raise HTTPException(
            status_code=400,
            detail="Chưa có cấu hình cổng IntrustDSS (INTRUST) cho Nhà phân phối này.",
        )
    ensure_entity_in_distributor_scope(current_user, cfg.distributor_id)

    dist = db.get(Distributor, cfg.distributor_id)
    seller_tax = (payload.seller_tax_code or "").strip() or (dist.tax_code if dist else "") or ""
    password = decrypt_supplier_secret(cfg.encrypted_secret) or ""

    try:
        client = IntrustEInvoiceClient(
            taxcode=seller_tax,
            username=(cfg.username or "").strip(),
            password=password,
            base_url=cfg.api_url,
        )
        info = client.lookup_business_info(payload.tax_code)
    except IntrustEInvoiceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "status": "success",
        "config_id": cfg.id,
        "seller_tax_code": seller_tax,
        **info,
    }


@router.post("/intrust/preview")
def preview_einvoice_pdf_via_intrust(
    payload: InvoicePreviewRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Xem trước bản PDF hóa đơn thật từ cổng IntrustDSS (/integrate/partner/invoices/preview) từ màn hình Phát hành HĐĐT."""
    from app.services.einvoice_gateway import IntrustEInvoiceProvider

    dist, cfg = _resolve_distributor_and_invoice_config(db, payload.distributor_id, payload.invoice_config_id)
    ensure_entity_in_distributor_scope(current_user, dist.id)
    if (cfg.provider or "").upper() != "INTRUST":
        raise HTTPException(status_code=400, detail="Cấu hình đã chọn không phải cổng IntrustDSS (INTRUST).")

    docs = InvoiceFormEngine.build_invoice_previews(
        db=db,
        distributor=dist,
        config=cfg,
        order_numbers=payload.order_numbers,
        buyer_override=payload.buyer_override,
    )
    if not docs:
        raise HTTPException(status_code=404, detail="Không tìm thấy dòng sản phẩm nào cho các đơn hàng đã chọn.")

    provider_impl = IntrustEInvoiceProvider()
    try:
        res = provider_impl.preview_invoice(doc=docs[0], config=cfg)
    except IntrustEInvoiceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {"status": "success", **res}


@router.post("/dms-consolidation/intrust-preview")
def preview_consolidated_group_via_intrust(
    payload: DmsConsolidationIntrustIssueRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Xem trước bản PDF hóa đơn thật từ cổng IntrustDSS (/integrate/partner/invoices/preview) cho nhóm đã chọn ở Tab 1 Tổng hợp DMS."""
    from app.services.einvoice_gateway import (
        IntrustEInvoiceProvider,
        PreviewInvoiceDocument,
        PreviewInvoiceLine,
        number_to_vietnamese_words,
    )
    from app.services.invoice_consolidation import (
        consolidate_dms_orders_for_invoicing,
        resolve_retail_m_invoice_config,
    )

    if payload.from_date > payload.to_date:
        raise HTTPException(status_code=400, detail="Từ ngày không được lớn hơn Đến ngày.")

    _ensure_default_distributors_seeded(db)
    effective_dist_id = _enforce_user_distributor_scope(current_user, payload.distributor_id)

    cfg: DistributorInvoiceConfig | None = None
    explicit_config_selected = bool(payload.invoice_config_id)
    if payload.invoice_config_id:
        cfg = db.get(DistributorInvoiceConfig, payload.invoice_config_id)
    else:
        cfg = _resolve_default_intrust_config(db, effective_dist_id)

    if cfg is None or (cfg.provider or "").upper() != "INTRUST":
        raise HTTPException(
            status_code=400,
            detail="Chưa có cấu hình cổng IntrustDSS (INTRUST) cho Nhà phân phối này.",
        )
    ensure_entity_in_distributor_scope(current_user, cfg.distributor_id)

    dist = db.get(Distributor, cfg.distributor_id)
    if dist is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy Nhà phân phối của cấu hình IntrustDSS.")

    data = consolidate_dms_orders_for_invoicing(
        db,
        from_date=payload.from_date,
        to_date=payload.to_date,
        date_field=payload.date_field,
        distributor_id=effective_dist_id or dist.id,
        company_id=payload.company_id,
        supplier_code=payload.supplier_code,
        default_vat_rate=payload.default_vat_rate,
        exclude_invoiced=payload.exclude_invoiced,
        only_delivered=payload.only_delivered,
        allow_missing_tax_as_retail=payload.allow_missing_tax_as_retail,
        exclude_shortage_items=payload.exclude_shortage_items,
    )
    wanted_keys = set(payload.group_keys)
    selected_groups = [g for g in data["groups"] if g["group_key"] in wanted_keys and g.get("is_valid")]
    if not selected_groups:
        raise HTTPException(status_code=400, detail="Không tìm thấy nhóm hóa đơn hợp lệ khớp với lựa chọn.")

    grp = selected_groups[0]
    retail_m_intrust_cfg = resolve_retail_m_invoice_config(db, dist.id, provider="INTRUST")
    effective_cfg = (
        retail_m_intrust_cfg
        if (not explicit_config_selected and grp.get("use_retail_m_template") and retail_m_intrust_cfg is not None)
        else cfg
    )

    grp_items = grp.get("items") or []
    preview_lines = _build_intrust_preview_lines_from_group_items(
        grp_items,
        default_vat_rate=payload.default_vat_rate,
    )

    seller_tax = str(grp.get("company_tax_code") or dist.tax_code or "").strip()
    payment_method = "CK" if grp.get("require_bank_transfer") else (effective_cfg.default_payment_method or "TM/CK")
    total_payment = float(grp.get("total_payment") or 0.0)
    order_nums = [str(o) for o in (grp.get("order_numbers") or [])]
    doc_note = payload.custom_note.strip()
    if grp.get("use_retail_m_template"):
        doc_note = f"[Mẫu M - Bán lẻ] {doc_note}".strip()

    doc = PreviewInvoiceDocument(
        distributor_id=dist.id,
        distributor_code=dist.code,
        distributor_name=dist.name,
        seller_company_id=grp.get("company_id"),
        seller_tax_code=seller_tax,
        seller_address=dist.address or "",
        seller_phone=dist.phone or "",
        seller_bank_account=effective_cfg.seller_bank_account or "",
        seller_bank_name=effective_cfg.seller_bank_name or "",
        invoice_config_id=effective_cfg.id,
        provider="INTRUST",
        invoice_template_code=effective_cfg.invoice_template_code,
        invoice_series=effective_cfg.invoice_series,
        supplier_code=",".join(grp.get("suppliers") or []) or "DMS",
        source_order_numbers=order_nums,
        buyer_code=",".join(grp.get("customer_codes") or [])[:80],
        buyer_name=str(grp.get("buyer_name") or "Khách lẻ"),
        buyer_legal_name=str(grp.get("buyer_name") or ""),
        buyer_tax_code=str(grp.get("buyer_tax_code") or ""),
        buyer_cccd=str(grp.get("buyer_citizen_id") or ""),
        buyer_phone=str(grp.get("buyer_phone") or ""),
        buyer_address=str(grp.get("buyer_address") or "Việt Nam"),
        buyer_email=str(grp.get("buyer_email") or ""),
        use_retail_m_template=bool(grp.get("use_retail_m_template")),
        payment_method=payment_method,
        subtotal_before_tax=float(grp.get("subtotal_before_tax") or 0.0),
        discount_amount=0.0,
        vat_rate=payload.default_vat_rate,
        vat_amount=float(grp.get("vat_amount") or 0.0),
        total_payment=total_payment,
        amount_in_words=number_to_vietnamese_words(total_payment),
        note=doc_note,
        items=preview_lines,
    )

    provider_impl = IntrustEInvoiceProvider()
    try:
        res = provider_impl.preview_invoice(doc=doc, config=effective_cfg)
    except IntrustEInvoiceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "status": "success",
        "group_key": grp["group_key"],
        **res,
    }


@router.get("/reconciliation/stale")
def list_stale_einvoices_for_reconciliation(
    distributor_id: int | None = Query(default=None),
    older_than_minutes: int = Query(default=10, ge=0, le=10080),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Liệt kê các hóa đơn điện tử đang treo / chưa cấp số quá ngưỡng thời gian."""
    from app.services.einvoice_reconciliation_service import (
        find_stale_pending_invoices,
        serialize_stale_invoice,
    )

    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    stale = find_stale_pending_invoices(
        db,
        distributor_id=effective_dist_id,
        older_than_minutes=older_than_minutes,
        limit=limit,
    )
    return {
        "count": len(stale),
        "older_than_minutes": older_than_minutes,
        "items": [serialize_stale_invoice(inv) for inv in stale],
    }


@router.post("/reconciliation/run")
def run_einvoice_reconciliation(
    distributor_id: int | None = Query(default=None),
    older_than_minutes: int = Query(default=10, ge=0, le=10080),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Chạy đối soát tự động trạng thái các hóa đơn điện tử đang treo với cổng IntrustDSS."""
    from app.services.einvoice_reconciliation_service import reconcile_intrust_pending_invoices

    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return reconcile_intrust_pending_invoices(
        db,
        distributor_id=effective_dist_id,
        older_than_minutes=older_than_minutes,
        limit=limit,
    )

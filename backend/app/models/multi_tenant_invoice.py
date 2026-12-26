from datetime import date, datetime
from typing import Any, List
from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, JSON, Numeric, String, Text, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class Distributor(Base):
    """Nhà phân phối (Tenant) trong mô hình Multi-Tenant."""

    __tablename__ = "distributors"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    tax_code: Mapped[str | None] = mapped_column(String(30), index=True)
    phone: Mapped[str | None] = mapped_column(String(30))
    email: Mapped[str | None] = mapped_column(String(120))
    address: Mapped[str | None] = mapped_column(String(255))
    representative_name: Mapped[str | None] = mapped_column(String(120))
    company_allocation_mode: Mapped[str] = mapped_column(
        String(30), default="BY_CUSTOMER"
    )  # BY_CUSTOMER | BY_PRODUCT | HYBRID_CUSTOMER_FIRST | HYBRID_PRODUCT_FIRST
    invoice_source_mode: Mapped[str] = mapped_column(
        String(30), default="DMS_ORDER"
    )  # DMS_ORDER (theo đơn DMS & tồn kho thuế) | ACTUAL_DELIVERY (theo lượng giao hàng thực tế DO/PXK)
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    supplier_configs: Mapped[List["DistributorSupplierConfig"]] = relationship(
        back_populates="distributor", cascade="all, delete-orphan"
    )
    invoice_configs: Mapped[List["DistributorInvoiceConfig"]] = relationship(
        back_populates="distributor", cascade="all, delete-orphan"
    )
    issued_invoices: Mapped[List["IssuedInvoice"]] = relationship(
        back_populates="distributor", cascade="all, delete-orphan"
    )
    tax_credentials: Mapped[List["TaxAuthorityCredential"]] = relationship(
        back_populates="distributor", cascade="all, delete-orphan"
    )
    purchase_invoices: Mapped[List["PurchaseInvoice"]] = relationship(
        back_populates="distributor", cascade="all, delete-orphan"
    )


class DistributorSupplierConfig(Base):
    """Cấu hình nguồn lấy dữ liệu đơn hàng của từng Nhà cung cấp (NCC) cho mỗi Nhà phân phối (NPP)."""

    __tablename__ = "distributor_supplier_configs"
    __table_args__ = (
        UniqueConstraint("distributor_id", "supplier_code", name="uq_dist_supplier_code"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int] = mapped_column(ForeignKey("distributors.id", ondelete="CASCADE"), index=True)
    supplier_code: Mapped[str] = mapped_column(String(50), index=True)  # VINAMILK, MASAN, UNILEVER, NESTLE...
    supplier_name: Mapped[str] = mapped_column(String(200))
    connector_type: Mapped[str] = mapped_column(
        String(40), default="REST_API"
    )  # PORTAL_PLAYWRIGHT | REST_API | EXCEL_DYNAMIC | WEBHOOK
    api_endpoint_url: Mapped[str | None] = mapped_column(String(500))
    auth_type: Mapped[str] = mapped_column(String(30), default="BEARER_TOKEN")  # COOKIE | BEARER_TOKEN | BASIC_AUTH | API_KEY | NONE
    username: Mapped[str | None] = mapped_column(String(120))
    encrypted_secret: Mapped[str | None] = mapped_column(Text)  # Password / API Key / Bearer Token
    session_cookie: Mapped[str | None] = mapped_column(Text)
    # Bản đồ ánh xạ trường dữ liệu động từ nguồn NCC -> Canonical Order Model
    field_mapping: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Các tham số request mặc định (headers, query params, root_data_path...)
    request_config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="active")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    distributor: Mapped["Distributor"] = relationship(back_populates="supplier_configs")


class DistributorInvoiceConfig(Base):
    """Cấu hình cổng Hóa đơn điện tử & Form xuất hóa đơn riêng theo từng Nhà phân phối."""

    __tablename__ = "distributor_invoice_configs"

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int] = mapped_column(ForeignKey("distributors.id", ondelete="CASCADE"), index=True)
    config_name: Mapped[str] = mapped_column(String(160), default="Cấu hình mặc định")
    provider: Mapped[str] = mapped_column(
        String(40), default="MISA"
    )  # MISA | VIETTEL | VNPT | EASYINVOICE | BKAV
    api_url: Mapped[str | None] = mapped_column(String(500))
    app_id: Mapped[str | None] = mapped_column(String(120))
    username: Mapped[str | None] = mapped_column(String(120))
    encrypted_secret: Mapped[str | None] = mapped_column(Text)
    invoice_template_code: Mapped[str] = mapped_column(String(40), default="1/001")  # Mẫu số HĐ (VD: 1/001)
    invoice_series: Mapped[str] = mapped_column(String(40), default="1C26TDD")  # Ký hiệu HĐ (VD: 1C26TDD)
    default_vat_rate: Mapped[float] = mapped_column(Float, default=8.0)  # 0, 5, 8, 10 (%)
    combine_orders: Mapped[bool] = mapped_column(Boolean, default=False)  # Gộp nhiều đơn cùng KH thành 1 HĐ
    promo_handling: Mapped[str] = mapped_column(
        String(30), default="ZERO_PRICE"
    )  # ZERO_PRICE | DISCOUNT_LINE | NOTE_ONLY | EXCLUDE
    discount_display: Mapped[str] = mapped_column(
        String(30), default="BY_LINE"
    )  # BY_LINE | TOTAL_BOTTOM
    product_code_source: Mapped[str] = mapped_column(
        String(30), default="SUPPLIER_SKU"
    )  # SUPPLIER_SKU | DISTRIBUTOR_SKU
    invoice_qty_source: Mapped[str] = mapped_column(
        String(20), default="DELIVERED"
    )  # ORDERED | DELIVERED
    default_payment_method: Mapped[str] = mapped_column(String(30), default="TM/CK")
    seller_bank_account: Mapped[str | None] = mapped_column(String(60))
    seller_bank_name: Mapped[str | None] = mapped_column(String(160))
    # Cấu hình giao diện/form hiển thị riêng của NPP (logo, tiêu đề, ghi chú chân trang, làm tròn...)
    form_layout_config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    auto_sign: Mapped[bool] = mapped_column(Boolean, default=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    distributor: Mapped["Distributor"] = relationship(back_populates="invoice_configs")


class IssuedInvoice(Base):
    """Hóa đơn điện tử đã tạo nháp hoặc đã phát hành từ đơn hàng chuẩn hóa."""

    __tablename__ = "issued_invoices"

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int] = mapped_column(ForeignKey("distributors.id", ondelete="CASCADE"), index=True)
    invoice_config_id: Mapped[int | None] = mapped_column(
        ForeignKey("distributor_invoice_configs.id", ondelete="SET NULL"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(40))  # MISA | VIETTEL | VNPT | EASYINVOICE
    invoice_template_code: Mapped[str] = mapped_column(String(40))
    invoice_series: Mapped[str] = mapped_column(String(40))
    invoice_number: Mapped[str | None] = mapped_column(String(40), index=True)
    tax_authority_code: Mapped[str | None] = mapped_column(String(100))
    transaction_id: Mapped[str | None] = mapped_column(String(120))
    other_id: Mapped[str | None] = mapped_column(String(50), index=True, nullable=True)
    external_invoice_id: Mapped[str | None] = mapped_column(String(100), index=True, nullable=True)
    verify_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    link_pdf_file: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_status: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    provider_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(25), default="DRAFT", index=True
    )  # DRAFT | ISSUED | SIGNED | CANCELLED | ADJUSTED | REPLACED
    seller_company_id: Mapped[int | None] = mapped_column(
        ForeignKey("companies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    seller_tax_code: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    invoice_type: Mapped[str] = mapped_column(
        String(20), default="ORIGINAL", index=True
    )  # ORIGINAL | ADJUSTMENT | REPLACEMENT
    parent_invoice_id: Mapped[int | None] = mapped_column(
        ForeignKey("issued_invoices.id", ondelete="SET NULL"), nullable=True, index=True
    )
    adjustment_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    return_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    supplier_code: Mapped[str | None] = mapped_column(String(50), index=True)
    source_order_numbers: Mapped[list[str]] = mapped_column(JSON, default=list)
    buyer_code: Mapped[str | None] = mapped_column(String(80), index=True)
    buyer_name: Mapped[str] = mapped_column(String(255))
    buyer_legal_name: Mapped[str | None] = mapped_column(String(255))
    buyer_tax_code: Mapped[str | None] = mapped_column(String(40))
    buyer_address: Mapped[str | None] = mapped_column(String(255))
    buyer_email: Mapped[str | None] = mapped_column(String(120))
    payment_method: Mapped[str] = mapped_column(String(30), default="TM/CK")
    subtotal_before_tax: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    discount_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    vat_rate: Mapped[float] = mapped_column(Float, default=8.0)
    vat_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    total_payment: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    amount_in_words: Mapped[str | None] = mapped_column(String(500))
    note: Mapped[str | None] = mapped_column(Text)
    provider_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    provider_response: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    issued_by: Mapped[str | None] = mapped_column(String(120))
    issued_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    distributor: Mapped["Distributor"] = relationship(back_populates="issued_invoices")
    items: Mapped[List["IssuedInvoiceItem"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan"
    )


class IssuedInvoiceItem(Base):
    """Dòng hàng hóa chi tiết trên Hóa đơn điện tử."""

    __tablename__ = "issued_invoice_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("issued_invoices.id", ondelete="CASCADE"), index=True)
    line_number: Mapped[int] = mapped_column(Integer, default=1)
    item_type: Mapped[str] = mapped_column(
        String(25), default="NORMAL"
    )  # NORMAL | PROMOTION | DISCOUNT | NOTE
    product_code: Mapped[str] = mapped_column(String(80))
    product_name: Mapped[str] = mapped_column(String(255))
    unit_name: Mapped[str] = mapped_column(String(50), default="Hộp")
    quantity: Mapped[float] = mapped_column(Float, default=0)
    unit_price: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    discount_rate: Mapped[float] = mapped_column(Float, default=0)
    discount_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    amount_before_tax: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    vat_rate: Mapped[float] = mapped_column(Float, default=8.0)
    vat_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    total_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    source_order_number: Mapped[str | None] = mapped_column(String(120))
    source_sku: Mapped[str | None] = mapped_column(String(80))
    source_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_unit: Mapped[str | None] = mapped_column(String(50))
    conversion_ratio: Mapped[str | None] = mapped_column(String(30))

    invoice: Mapped["IssuedInvoice"] = relationship(back_populates="items")


class IssuedInvoiceOrderLink(Base):
    """Bảng nối N-N giữa Hóa đơn điện tử và Số đơn hàng gốc — chống xuất trùng HĐĐT ở tầng DB."""

    __tablename__ = "issued_invoice_order_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int] = mapped_column(
        ForeignKey("distributors.id", ondelete="CASCADE"), nullable=False, index=True
    )
    invoice_id: Mapped[int] = mapped_column(
        ForeignKey("issued_invoices.id", ondelete="CASCADE"), nullable=False, index=True
    )
    order_number: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    invoice: Mapped["IssuedInvoice"] = relationship()


@event.listens_for(IssuedInvoice, "after_update")
def _auto_release_order_links_on_invoice_cancel(_mapper, connection, target: IssuedInvoice) -> None:
    """Tự động nhả liên kết chống trùng đơn hàng khi HĐĐT chuyển sang CANCELLED hoặc REPLACED."""
    if (target.status or "").strip().upper() in ("CANCELLED", "REPLACED"):
        connection.execute(
            IssuedInvoiceOrderLink.__table__.update()
            .where(
                IssuedInvoiceOrderLink.invoice_id == target.id,
                IssuedInvoiceOrderLink.is_active.is_(True),
            )
            .values(is_active=False)
        )


@event.listens_for(IssuedInvoice, "before_delete")
def _auto_delete_order_links_on_invoice_delete(_mapper, connection, target: IssuedInvoice) -> None:
    """Đảm bảo xóa sạch liên kết đơn hàng khi xóa HĐĐT (an toàn cả trên SQLite không bật FK cascade)."""
    connection.execute(
        IssuedInvoiceOrderLink.__table__.delete().where(
            IssuedInvoiceOrderLink.invoice_id == target.id
        )
    )


class TaxAuthorityCredential(Base):
    """Thông tin tài khoản & phiên Bearer Token kết nối Cổng Hóa đơn điện tử Tổng cục Thuế (hoadondientu.gdt.gov.vn) theo từng Nhà phân phối."""

    __tablename__ = "tax_authority_credentials"

    __table_args__ = (
        UniqueConstraint("distributor_id", "username", name="uq_tax_credential_distributor_username"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int] = mapped_column(
        ForeignKey("distributors.id", ondelete="CASCADE"), index=True
    )
    username: Mapped[str | None] = mapped_column(String(120))  # Mã số thuế đăng nhập CQT
    encrypted_password: Mapped[str | None] = mapped_column(Text)  # Mật khẩu CQT
    bearer_token: Mapped[str | None] = mapped_column(Text)  # Bearer <JWT>
    token_updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    distributor: Mapped["Distributor"] = relationship(back_populates="tax_credentials")
    purchase_invoices: Mapped[List["PurchaseInvoice"]] = relationship(
        back_populates="tax_credential", cascade="all, delete-orphan"
    )


class PurchaseInvoice(Base):
    """Hóa đơn điện tử mua vào (đầu vào) đồng bộ từ Cổng Tổng cục Thuế (hoadondientu.gdt.gov.vn)."""

    __tablename__ = "purchase_invoices"
    __table_args__ = (
        UniqueConstraint(
            "distributor_id",
            "tax_credential_id",
            "seller_tax_code",
            "invoice_template",
            "invoice_symbol",
            "invoice_number",
            name="uq_purchase_invoice_identity",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int] = mapped_column(ForeignKey("distributors.id", ondelete="CASCADE"), index=True)
    tax_credential_id: Mapped[int | None] = mapped_column(
        ForeignKey("tax_authority_credentials.id", ondelete="CASCADE"), index=True
    )
    external_id: Mapped[str | None] = mapped_column(String(120), index=True)
    invoice_template: Mapped[str] = mapped_column(String(40), default="1")  # khmshdon / KHMSHDon
    invoice_symbol: Mapped[str] = mapped_column(String(40), index=True)  # khhdon / KHHDon
    invoice_number: Mapped[str] = mapped_column(String(40), index=True)  # shdon / SHDon
    invoice_date: Mapped[datetime | None] = mapped_column(DateTime, index=True)  # tdlap / NLap
    seller_tax_code: Mapped[str] = mapped_column(String(40), index=True)  # nbmst / NBan/MST
    seller_name: Mapped[str] = mapped_column(String(255))  # nbten / NBan/Ten
    seller_address: Mapped[str | None] = mapped_column(String(500))  # nbdchi / NBan/DChi
    buyer_tax_code: Mapped[str | None] = mapped_column(String(40))  # nmmst / NMua/MST
    buyer_name: Mapped[str | None] = mapped_column(String(255))  # nmten / NMua/Ten
    invoice_category: Mapped[str] = mapped_column(
        String(30), default="CO_MA", index=True
    )  # CO_MA (ttxly=5) | KHONG_MA (ttxly=6) | MAY_TINH_TIEN (ttxly=8)
    ttxly: Mapped[str | None] = mapped_column(String(20))
    is_mtt: Mapped[bool] = mapped_column(Boolean, default=False)
    replaced_invoice_number: Mapped[str | None] = mapped_column(String(120))  # hdThayThe
    replaced_invoice_date: Mapped[str | None] = mapped_column(String(80))  # ngayThayThe
    amount_before_tax: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    tax_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    total_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    currency: Mapped[str] = mapped_column(String(15), default="VND")
    xml_downloaded: Mapped[bool] = mapped_column(Boolean, default=False)
    xml_content: Mapped[str | None] = mapped_column(Text)
    html_content: Mapped[str | None] = mapped_column(Text)
    raw_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    synced_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    distributor: Mapped["Distributor"] = relationship(back_populates="purchase_invoices")
    tax_credential: Mapped["TaxAuthorityCredential | None"] = relationship(
        back_populates="purchase_invoices"
    )
    items: Mapped[List["PurchaseInvoiceItem"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan"
    )


class PurchaseInvoiceItem(Base):
    """Dòng hàng hóa chi tiết bóc tách từ thẻ <HHDVu> trong XML Hóa đơn mua vào."""

    __tablename__ = "purchase_invoice_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    purchase_invoice_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_invoices.id", ondelete="CASCADE"), index=True
    )
    line_number: Mapped[int] = mapped_column(Integer, default=1)
    item_nature: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=1
    )  # TChat theo NĐ 123: 1=HHDV, 2=Khuyến mãi, 3=Chiết khấu TM, 4=Ghi chú/Diễn giải
    product_code: Mapped[str | None] = mapped_column(String(100), index=True)  # MHHDVu
    product_name: Mapped[str] = mapped_column(String(500))  # THHDVu
    unit_name: Mapped[str | None] = mapped_column(String(60))  # DVTinh
    quantity: Mapped[float] = mapped_column(Float, default=0)  # SLuong
    unit_price: Mapped[float] = mapped_column(Numeric(16, 2), default=0)  # DGia
    discount_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)  # STCKhau
    amount_before_tax: Mapped[float] = mapped_column(Numeric(16, 2), default=0)  # ThTien
    vat_rate: Mapped[str | None] = mapped_column(String(30))  # TSuat
    vat_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)

    invoice: Mapped["PurchaseInvoice"] = relationship(back_populates="items")


class TaxInventoryOpeningBalance(Base):
    """Số dư Tồn kho Thuế đầu kỳ (TK 156) theo từng cặp (MST pháp nhân, SKU đầu vào CQT)."""

    __tablename__ = "tax_inventory_opening_balances"
    __table_args__ = (
        UniqueConstraint(
            "distributor_id",
            "tax_code",
            "sku",
            "as_of_date",
            name="uq_tax_opening_balance_key",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int | None] = mapped_column(
        ForeignKey("distributors.id", ondelete="CASCADE"), nullable=True, index=True
    )
    tax_code: Mapped[str] = mapped_column(String(40), index=True)
    sku: Mapped[str] = mapped_column(String(100), index=True)
    product_name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    unit_name: Mapped[str | None] = mapped_column(String(60), nullable=True)
    as_of_date: Mapped[date] = mapped_column(Date, index=True)  # Ngày chốt số dư đầu kỳ (VD: 2026-01-01)
    opening_qty: Mapped[float] = mapped_column(Float, default=0.0)
    opening_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)  # Trị giá tồn đầu kỳ (TK 156)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class BackgroundJob(Base):
    """Lưu trạng thái tác vụ chạy ngầm trong PostgreSQL (an toàn khi restart container & đa worker)."""

    __tablename__ = "background_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    distributor_id: Mapped[int | None] = mapped_column(
        ForeignKey("distributors.id", ondelete="SET NULL"), nullable=True, index=True
    )
    job_type: Mapped[str] = mapped_column(String(60), index=True)
    title: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), default="PENDING", index=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    current_step: Mapped[int] = mapped_column(Integer, default=0)
    total_steps: Mapped[int] = mapped_column(Integer, default=100)
    message: Mapped[str] = mapped_column(Text, default="")
    items_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    logs_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    result_summary_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, index=True)


class TaxInventoryMonthlySnapshot(Base):
    """Bảng tổng hợp Tồn kho Thuế chốt theo từng Tháng (YYYY-MM) để truy vấn tức thì & giảm tải RAM."""

    __tablename__ = "tax_inventory_monthly_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "distributor_id",
            "tax_code",
            "sku",
            "year_month",
            name="uq_tax_inv_monthly_snapshot_key",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int | None] = mapped_column(
        ForeignKey("distributors.id", ondelete="CASCADE"), nullable=True, index=True
    )
    tax_code: Mapped[str] = mapped_column(String(40), index=True)
    company_name: Mapped[str] = mapped_column(String(255), default="")
    sku: Mapped[str] = mapped_column(String(100), index=True)
    product_name: Mapped[str] = mapped_column(String(500), default="")
    unit_name: Mapped[str] = mapped_column(String(60), default="")
    year_month: Mapped[str] = mapped_column(String(7), index=True)  # YYYY-MM
    opening_qty: Mapped[float] = mapped_column(Float, default=0.0)
    opening_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    input_qty: Mapped[float] = mapped_column(Float, default=0.0)
    input_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    output_qty: Mapped[float] = mapped_column(Float, default=0.0)
    output_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    promo_in_qty: Mapped[float] = mapped_column(Float, default=0.0)
    promo_out_qty: Mapped[float] = mapped_column(Float, default=0.0)
    avg_unit_cost: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    cogs_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    closing_qty: Mapped[float] = mapped_column(Float, default=0.0)
    closing_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    computed_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class ManualInvoiceRequest(Base):
    """Lệnh xuất hóa đơn điện tử thủ công (không đi qua đơn hàng DMS)."""

    __tablename__ = "manual_invoice_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    distributor_id: Mapped[int] = mapped_column(
        ForeignKey("distributors.id", ondelete="CASCADE"), index=True
    )
    request_code: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    invoice_date: Mapped[date] = mapped_column(Date, index=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="RESTRICT"), index=True
    )
    seller_tax_code: Mapped[str] = mapped_column(String(40), index=True)
    seller_company_name: Mapped[str] = mapped_column(String(255), default="")
    buyer_customer_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    buyer_name: Mapped[str] = mapped_column(String(255))
    buyer_tax_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    buyer_cccd: Mapped[str | None] = mapped_column(String(40), nullable=True)
    buyer_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    buyer_email: Mapped[str | None] = mapped_column(String(160), nullable=True)
    payment_method: Mapped[str] = mapped_column(String(40), default="TM/CK")
    is_retail_no_invoice: Mapped[bool] = mapped_column(Boolean, default=False)
    amount_before_tax: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    vat_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    total_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    status: Mapped[str] = mapped_column(
        String(30), default="PENDING", index=True
    )  # PENDING | EXPORTED | CANCELLED
    issued_invoice_id: Mapped[int | None] = mapped_column(
        ForeignKey("issued_invoices.id", ondelete="SET NULL"), nullable=True, index=True
    )
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    items: Mapped[List["ManualInvoiceRequestItem"]] = relationship(
        back_populates="request",
        cascade="all, delete-orphan",
        order_by="ManualInvoiceRequestItem.line_number.asc()",
    )


class ManualInvoiceRequestItem(Base):
    """Dòng hàng hóa chi tiết của Lệnh xuất hóa đơn thủ công."""

    __tablename__ = "manual_invoice_request_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(
        ForeignKey("manual_invoice_requests.id", ondelete="CASCADE"), index=True
    )
    line_number: Mapped[int] = mapped_column(Integer, default=1)
    item_type: Mapped[str] = mapped_column(
        String(20), default="NORMAL"
    )  # NORMAL | PROMOTION | DISCOUNT | NOTE
    product_code: Mapped[str] = mapped_column(String(100), default="")
    product_name: Mapped[str] = mapped_column(String(500))
    unit_name: Mapped[str] = mapped_column(String(60), default="")
    quantity: Mapped[float] = mapped_column(Float, default=0.0)
    unit_price: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    discount_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    amount_before_tax: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    vat_rate: Mapped[float] = mapped_column(Float, default=8.0)
    vat_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)
    total_amount: Mapped[float] = mapped_column(Numeric(16, 2), default=0)

    request: Mapped["ManualInvoiceRequest"] = relationship(back_populates="items")

from abc import ABC, abstractmethod
from collections import defaultdict
from datetime import datetime
import hashlib
from typing import Any
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.core.money import calc_vat_vnd, round_vnd, to_money
from app.models.customer import Customer
from app.models.multi_tenant_invoice import (
    Distributor,
    DistributorInvoiceConfig,
    IssuedInvoice,
    IssuedInvoiceItem,
    IssuedInvoiceOrderLink,
)
from app.models.product import DistributorProduct
from app.models.vinamilk import VinamilkOrderSnapshot
from app.services.intrust_einvoice_client import (
    IntrustEInvoiceClient,
    IntrustEInvoiceError,
    map_intrust_status_to_internal,
)
from app.services.supplier_secrets import decrypt_supplier_secret
from app.services.vinamilk_customer_code import normalize_vinamilk_customer_code


_DIGITS = ["không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín"]


def _read_three_digits(n: int, show_zero_hundred: bool) -> str:
    hundred = n // 100
    ten = (n % 100) // 10
    unit = n % 10
    parts: list[str] = []

    if hundred > 0 or show_zero_hundred:
        parts.append(f"{_DIGITS[hundred]} trăm")

    if ten > 1:
        parts.append(f"{_DIGITS[ten]} mươi")
        if unit == 1:
            parts.append("mốt")
        elif unit == 4:
            parts.append("tư")
        elif unit == 5:
            parts.append("lăm")
        elif unit > 0:
            parts.append(_DIGITS[unit])
    elif ten == 1:
        parts.append("mười")
        if unit == 5:
            parts.append("lăm")
        elif unit > 0:
            parts.append(_DIGITS[unit])
    elif ten == 0 and unit > 0:
        if hundred > 0 or show_zero_hundred:
            parts.append("lẻ")
        parts.append(_DIGITS[unit])

    return " ".join(parts)


def number_to_vietnamese_words(amount: float) -> str:
    """Chuyển số tiền sang chữ Tiếng Việt chuẩn kế toán hóa đơn."""
    n = int(round(max(0.0, amount)))
    if n == 0:
        return "Không đồng chẵn"

    units = ["", "nghìn", "triệu", "tỷ", "nghìn tỷ", "triệu tỷ"]
    groups: list[int] = []
    temp = n
    while temp > 0:
        groups.append(temp % 1000)
        temp //= 1000

    words: list[str] = []
    for i in range(len(groups) - 1, -1, -1):
        grp = groups[i]
        if grp > 0:
            show_zero = i < len(groups) - 1
            grp_text = _read_three_digits(grp, show_zero)
            unit_label = units[i] if i < len(units) else ""
            words.append(f"{grp_text} {unit_label}".strip())

    result = " ".join(words).strip()
    if not result:
        return "Không đồng chẵn"
    return result[0].upper() + result[1:] + " đồng chẵn."


class PreviewInvoiceLine(BaseModel):
    line_number: int
    item_type: str = "NORMAL"  # NORMAL | PROMOTION | DISCOUNT | NOTE
    product_code: str
    product_name: str
    unit_name: str = "Hộp"
    quantity: float = 0.0
    unit_price: float = 0.0
    discount_rate: float = 0.0
    discount_amount: float = 0.0
    amount_before_tax: float = 0.0
    vat_rate: float = 8.0
    vat_amount: float = 0.0
    total_amount: float = 0.0
    source_order_number: str | None = None
    source_sku: str | None = None
    source_quantity: float | None = None
    source_unit: str | None = None
    conversion_ratio: str | None = None


class PreviewInvoiceDocument(BaseModel):
    distributor_id: int
    distributor_code: str
    distributor_name: str
    seller_company_id: int | None = None
    seller_tax_code: str
    seller_address: str
    seller_phone: str
    seller_bank_account: str
    seller_bank_name: str
    invoice_config_id: int
    provider: str
    invoice_template_code: str
    invoice_series: str
    supplier_code: str
    source_order_numbers: list[str]
    buyer_code: str
    buyer_name: str
    buyer_legal_name: str
    buyer_tax_code: str
    buyer_cccd: str = ""
    buyer_phone: str = ""
    buyer_address: str
    buyer_email: str = ""
    use_retail_m_template: bool = False
    payment_method: str = "TM/CK"
    subtotal_before_tax: float = 0.0
    discount_amount: float = 0.0
    vat_rate: float = 8.0
    vat_amount: float = 0.0
    total_payment: float = 0.0
    vat_breakdown: list[dict[str, Any]] = Field(default_factory=list)
    amount_in_words: str = ""
    note: str = ""
    adjustment_type: int = 1  # 1: Gốc, 3: Thay thế, 5: Điều chỉnh, 11/13/15
    origin_id: str | None = None
    adjustment_reason_code: str | None = None
    destroy_reason: str | None = None
    doc_relate_symbol: str | None = None
    doc_relate_date: str | None = None
    form_layout_config: dict[str, Any] = Field(default_factory=dict)
    items: list[PreviewInvoiceLine] = Field(default_factory=list)
    provider_payload_preview: dict[str, Any] = Field(default_factory=dict)


class MockEInvoiceBlockedError(RuntimeError):
    """Chặn phát hành Hóa đơn điện tử giả lập khi chưa kết nối API chính thức của nhà mạng HĐĐT."""


class DuplicateInvoiceOrderError(ValueError):
    """Chặn xuất trùng Hóa đơn điện tử cho đơn hàng đã có hóa đơn hiệu lực."""


def ensure_orders_not_already_invoiced(
    db: Session,
    distributor_id: int,
    order_numbers: list[str] | None,
    exclude_invoice_id: int | None = None,
) -> None:
    """Kiểm tra trước khi gọi cổng HĐĐT: từ chối nếu bất kỳ số đơn nào đã có hóa đơn hiệu lực."""
    clean_orders = sorted({str(n).strip().upper() for n in (order_numbers or []) if str(n).strip()})
    if not clean_orders:
        return
    stmt = (
        select(
            IssuedInvoiceOrderLink.order_number,
            IssuedInvoice.id,
            IssuedInvoice.invoice_number,
            IssuedInvoice.status,
        )
        .join(IssuedInvoice, IssuedInvoice.id == IssuedInvoiceOrderLink.invoice_id)
        .where(
            IssuedInvoiceOrderLink.distributor_id == distributor_id,
            IssuedInvoiceOrderLink.is_active.is_(True),
            IssuedInvoiceOrderLink.order_number.in_(clean_orders),
            IssuedInvoice.status.notin_(("CANCELLED", "REPLACED")),
        )
    )
    if exclude_invoice_id is not None:
        stmt = stmt.where(IssuedInvoice.id != exclude_invoice_id)
    conflicts = db.execute(stmt).all()
    if conflicts:
        details = ", ".join(
            f"{ord_num} (HĐ #{inv_num or inv_id} - {st})"
            for ord_num, inv_id, inv_num, st in conflicts[:10]
        )
        raise DuplicateInvoiceOrderError(
            f"Không thể xuất trùng hóa đơn. Các đơn hàng sau đã có Hóa đơn điện tử hiệu lực: {details}."
        )


def register_invoice_order_links(
    db: Session,
    distributor_id: int,
    invoice_id: int,
    order_numbers: list[str] | None,
) -> None:
    """Ghi nhận liên kết đơn hàng -> HĐĐT vào bảng issued_invoice_order_links (bảo vệ UNIQUE ở tầng DB)."""
    clean_orders = sorted({str(n).strip().upper() for n in (order_numbers or []) if str(n).strip()})
    if not clean_orders:
        return
    ensure_orders_not_already_invoiced(db, distributor_id, clean_orders)
    try:
        with db.begin_nested():
            for ord_num in clean_orders:
                db.add(
                    IssuedInvoiceOrderLink(
                        distributor_id=distributor_id,
                        invoice_id=invoice_id,
                        order_number=ord_num,
                        is_active=True,
                    )
                )
            db.flush()
    except IntegrityError as exc:
        raise DuplicateInvoiceOrderError(
            "Phát hiện xuất trùng hóa đơn đồng thời cho cùng đơn hàng. Vui lòng kiểm tra lại danh sách hóa đơn đã xuất."
        ) from exc


def release_invoice_order_links(db: Session, invoice_id: int) -> None:
    """Giải phóng liên kết đơn hàng khi hóa đơn bị hủy hoặc thay thế để cho phép xuất lại hợp lệ."""
    links = db.scalars(
        select(IssuedInvoiceOrderLink).where(
            IssuedInvoiceOrderLink.invoice_id == invoice_id,
            IssuedInvoiceOrderLink.is_active.is_(True),
        )
    ).all()
    for link in links:
        link.is_active = False


def build_vat_breakdown(items: list[PreviewInvoiceLine]) -> list[dict[str, Any]]:
    """Tổng hợp tiền hàng & tiền thuế theo từng mức thuế suất (chuẩn NĐ 123 <THTTLTSuat>)."""
    buckets: dict[float, dict[str, int]] = {}
    for line in items:
        if line.item_type == "NOTE":
            continue
        rate = float(line.vat_rate if line.vat_rate is not None else 0.0)
        entry = buckets.setdefault(rate, {"amount_before_tax": 0, "vat_amount": 0, "total_amount": 0})
        entry["amount_before_tax"] += round_vnd(line.amount_before_tax)
        entry["vat_amount"] += round_vnd(line.vat_amount)
        entry["total_amount"] += round_vnd(line.total_amount)
    return [
        {
            "vat_rate": rate,
            "amount_before_tax": vals["amount_before_tax"],
            "vat_amount": vals["vat_amount"],
            "total_amount": vals["total_amount"],
        }
        for rate, vals in sorted(buckets.items(), key=lambda kv: kv[0])
    ]


class BaseEInvoiceProvider(ABC):
    """Strategy Interface cho các Nhà cung cấp Hóa đơn điện tử (MISA, Viettel, VNPT, EasyInvoice...)."""

    provider_code: str = "GENERIC"

    @abstractmethod
    def build_provider_payload(
        self,
        doc: PreviewInvoiceDocument,
        config: DistributorInvoiceConfig,
    ) -> dict[str, Any]:
        """Xây dựng cấu trúc dữ liệu đặc thù theo chuẩn API của từng nhà mạng HĐĐT."""
        pass

    def issue_invoice(
        self,
        doc: PreviewInvoiceDocument,
        config: DistributorInvoiceConfig,
        publish_immediately: bool = True,
    ) -> dict[str, Any]:
        """Tạo nháp hoặc gửi yêu cầu ký số phát hành hóa đơn.

        An toàn pháp lý thuế:
        - Khi `publish_immediately=False`: luôn cho phép tạo bản NHÁP (DRAFT) không cấp số HĐ / mã CQT.
        - Khi `publish_immediately=True`: BỊ KHÓA mặc định nếu chưa có tích hợp API thật
          (chỉ cho phép mô phỏng khi cấu hình `ALLOW_MOCK_EINVOICE=true` ở môi trường sandbox/test).
        """
        payload = self.build_provider_payload(doc, config)
        seed = f"{doc.distributor_code}|{config.provider}|{config.invoice_series}|{','.join(doc.source_order_numbers)}|{datetime.utcnow().isoformat()}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest().upper()
        tx_id = f"{config.provider}-{digest[:12]}"

        if not publish_immediately:
            return {
                "success": True,
                "is_simulated": False,
                "provider": config.provider,
                "status": "DRAFT",
                "invoice_number": None,
                "invoice_series": config.invoice_series,
                "invoice_template_code": config.invoice_template_code,
                "tax_authority_code": None,
                "transaction_id": tx_id,
                "issued_at": None,
                "lookup_url": None,
                "provider_payload": payload,
            }

        if not settings.ALLOW_MOCK_EINVOICE:
            raise MockEInvoiceBlockedError(
                f"Phát hành trực tiếp qua {config.provider} đang bị khóa để đảm bảo an toàn pháp lý thuế "
                "(chưa kết nối API ký số chính thức). Vui lòng xuất file Excel mẫu để ký số trên cổng chính thức "
                "(Viettel/MISA), sau đó đồng bộ ngược Hóa đơn bán ra từ Cổng CQT để tự động đối chiếu."
            )

        inv_no = str(int(digest[:7], 16) % 9000000 + 1000000).zfill(8)
        tax_auth_code = f"M1-26-{digest[7:12]}-{digest[12:23]}"

        return {
            "success": True,
            "is_simulated": True,
            "provider": config.provider,
            "status": "ISSUED",
            "invoice_number": inv_no,
            "invoice_series": config.invoice_series,
            "invoice_template_code": config.invoice_template_code,
            "tax_authority_code": tax_auth_code,
            "transaction_id": tx_id,
            "issued_at": datetime.utcnow().isoformat(),
            "lookup_url": f"https://tracuuhoadon.{config.provider.lower()}.vn/search?code={tx_id}",
            "provider_payload": payload,
        }


class MisaMeInvoiceProvider(BaseEInvoiceProvider):
    provider_code = "MISA"

    def build_provider_payload(
        self,
        doc: PreviewInvoiceDocument,
        config: DistributorInvoiceConfig,
    ) -> dict[str, Any]:
        return {
            "Standard": "MISA_MEINVOICE_V2_ND123",
            "AppID": config.app_id or "MISA-APP-DEMO",
            "CompanyTaxCode": doc.seller_tax_code,
            "InvoiceData": [
                {
                    "RefID": f"MISA-{doc.distributor_code}-{'-'.join(doc.source_order_numbers)[:40]}",
                    "InvSeries": doc.invoice_series,
                    "InvTemplateNo": doc.invoice_template_code,
                    "InvDate": datetime.utcnow().strftime("%Y-%m-%d"),
                    "AccountObjectCode": doc.buyer_code,
                    "AccountObjectName": doc.buyer_legal_name or doc.buyer_name,
                    "BuyerName": doc.buyer_name,
                    "AccountObjectTaxCode": doc.buyer_tax_code,
                    "AccountObjectAddress": doc.buyer_address,
                    "PaymentMethodName": doc.payment_method,
                    "CurrencyCode": "VND",
                    "ExchangeRate": 1.0,
                    "TotalSaleAmountOC": round(doc.subtotal_before_tax + doc.discount_amount),
                    "TotalDiscountAmountOC": round(doc.discount_amount),
                    "TotalAmountWithoutVATOC": round(doc.subtotal_before_tax),
                    "TotalVATAmountOC": round(doc.vat_amount),
                    "TotalAmountOC": round(doc.total_payment),
                    "TotalAmountInWords": doc.amount_in_words,
                    "OriginalInvoiceDetail": [
                        {
                            "ItemType": 1 if item.item_type == "NORMAL" else (2 if item.item_type == "PROMOTION" else 3),
                            "SortOrder": item.line_number,
                            "ItemCode": item.product_code,
                            "ItemName": item.product_name,
                            "UnitName": item.unit_name,
                            "Quantity": item.quantity,
                            "UnitPrice": round(item.unit_price),
                            "DiscountRate": item.discount_rate,
                            "DiscountAmountOC": round(item.discount_amount),
                            "AmountOC": round(item.amount_before_tax),
                            "VATRateName": f"{int(item.vat_rate)}%",
                            "VATAmountOC": round(item.vat_amount),
                            "IsPromotion": item.item_type == "PROMOTION",
                        }
                        for item in doc.items
                    ],
                }
            ],
        }


class ViettelSInvoiceProvider(BaseEInvoiceProvider):
    provider_code = "VIETTEL"

    def build_provider_payload(
        self,
        doc: PreviewInvoiceDocument,
        config: DistributorInvoiceConfig,
    ) -> dict[str, Any]:
        return {
            "Standard": "VIETTEL_SINVOICE_V2_TT78",
            "generalInvoiceInfo": {
                "invoiceType": "1",
                "templateCode": doc.invoice_template_code,
                "invoiceSeries": doc.invoice_series,
                "currencyCode": "VND",
                "adjustmentType": "1",
                "paymentStatus": True,
                "paymentType": doc.payment_method,
                "paymentTypeName": doc.payment_method,
                "cusGetInvoiceRight": True,
            },
            "buyerInfo": {
                "buyerName": doc.buyer_name,
                "buyerLegalName": doc.buyer_legal_name or doc.buyer_name,
                "buyerTaxCode": doc.buyer_tax_code,
                "buyerAddressLine": doc.buyer_address,
                "buyerCode": doc.buyer_code,
            },
            "sellerInfo": {
                "sellerLegalName": doc.distributor_name,
                "sellerTaxCode": doc.seller_tax_code,
                "sellerAddressLine": doc.seller_address,
                "sellerPhoneNumber": doc.seller_phone,
                "sellerBankAccount": doc.seller_bank_account,
                "sellerBankName": doc.seller_bank_name,
            },
            "itemInfo": [
                {
                    "lineNumber": item.line_number,
                    "selection": 2 if item.item_type == "PROMOTION" else (3 if item.item_type == "DISCOUNT" else 1),
                    "itemCode": item.product_code,
                    "itemName": item.product_name,
                    "unitName": item.unit_name,
                    "quantity": item.quantity,
                    "unitPrice": round(item.unit_price),
                    "discount": item.discount_rate,
                    "itemDiscount": round(item.discount_amount),
                    "itemTotalAmountWithoutTax": round(item.amount_before_tax),
                    "taxPercentage": item.vat_rate,
                    "taxAmount": round(item.vat_amount),
                    "itemTotalAmountWithTax": round(item.total_amount),
                }
                for item in doc.items
            ],
            "summarizeInfo": {
                "sumOfTotalLineAmountWithoutTax": round(doc.subtotal_before_tax),
                "totalAmountWithoutTax": round(doc.subtotal_before_tax),
                "totalTaxAmount": round(doc.vat_amount),
                "totalAmountWithTax": round(doc.total_payment),
                "totalAmountWithTaxInWords": doc.amount_in_words,
                "discountAmount": round(doc.discount_amount),
            },
        }


class VnptInvoiceProvider(BaseEInvoiceProvider):
    provider_code = "VNPT"

    def build_provider_payload(
        self,
        doc: PreviewInvoiceDocument,
        config: DistributorInvoiceConfig,
    ) -> dict[str, Any]:
        return {
            "Standard": "VNPT_EINVOICE_XML_JSON_TT78",
            "Pattern": doc.invoice_template_code,
            "Serial": doc.invoice_series,
            "Inv": {
                "key": f"VNPT-{doc.distributor_code}-{'-'.join(doc.source_order_numbers)[:35]}",
                "Invoice": {
                    "CusCode": doc.buyer_code,
                    "CusName": doc.buyer_legal_name or doc.buyer_name,
                    "Buyer": doc.buyer_name,
                    "CusAddress": doc.buyer_address,
                    "CusTaxCode": doc.buyer_tax_code,
                    "PaymentMethod": doc.payment_method,
                    "Products": [
                        {
                            "Code": item.product_code,
                            "ProdName": item.product_name,
                            "ProdUnit": item.unit_name,
                            "ProdQuantity": item.quantity,
                            "ProdPrice": round(item.unit_price),
                            "DiscountAmount": round(item.discount_amount),
                            "Total": round(item.amount_before_tax),
                            "VATRate": item.vat_rate,
                            "VATAmount": round(item.vat_amount),
                            "Amount": round(item.total_amount),
                            "IsSum": 2 if item.item_type == "PROMOTION" else 0,
                        }
                        for item in doc.items
                    ],
                    "Total": round(doc.subtotal_before_tax),
                    "DiscountAmount": round(doc.discount_amount),
                    "VATRate": doc.vat_rate,
                    "VATAmount": round(doc.vat_amount),
                    "Amount": round(doc.total_payment),
                    "AmountInWords": doc.amount_in_words,
                },
            },
        }


class EasyInvoiceProvider(BaseEInvoiceProvider):
    provider_code = "EASYINVOICE"

    def build_provider_payload(
        self,
        doc: PreviewInvoiceDocument,
        config: DistributorInvoiceConfig,
    ) -> dict[str, Any]:
        return {
            "Standard": "EASYINVOICE_REST_API_TT78",
            "Pattern": doc.invoice_template_code,
            "Serial": doc.invoice_series,
            "Invoices": [
                {
                    "Ikey": f"EASY-{doc.distributor_code}-{'-'.join(doc.source_order_numbers)[:35]}",
                    "CustomerCode": doc.buyer_code,
                    "CustomerName": doc.buyer_legal_name or doc.buyer_name,
                    "Buyer": doc.buyer_name,
                    "CustomerTaxCode": doc.buyer_tax_code,
                    "CustomerAddress": doc.buyer_address,
                    "PaymentMethod": doc.payment_method,
                    "Products": [
                        {
                            "Feature": 2 if item.item_type == "PROMOTION" else (3 if item.item_type == "DISCOUNT" else 1),
                            "Code": item.product_code,
                            "ProdName": item.product_name,
                            "ProdUnit": item.unit_name,
                            "ProdQuantity": item.quantity,
                            "ProdPrice": round(item.unit_price),
                            "Discount": item.discount_rate,
                            "DiscountAmount": round(item.discount_amount),
                            "Total": round(item.amount_before_tax),
                            "VATRate": item.vat_rate,
                            "VATAmount": round(item.vat_amount),
                            "Amount": round(item.total_amount),
                        }
                        for item in doc.items
                    ],
                    "Total": round(doc.subtotal_before_tax),
                    "DiscountAmount": round(doc.discount_amount),
                    "VATRate": doc.vat_rate,
                    "VATAmount": round(doc.vat_amount),
                    "Amount": round(doc.total_payment),
                    "AmountInWords": doc.amount_in_words,
                }
            ],
        }


class IntrustEInvoiceProvider(BaseEInvoiceProvider):
    """Provider kết nối API trực tiếp IntrustDSS E-Invoice (/v1/exportInvoice & /v1/exportInvoiceDraft)."""

    provider_code = "INTRUST"

    @staticmethod
    def _map_payment_method(raw_method: str | None) -> tuple[str, str]:
        val = (raw_method or "TM/CK").strip().upper()
        if val in {"TM", "TIỀN MẶT", "TIEN MAT"}:
            return "TM", "Tiền mặt"
        if val in {"CK", "CHUYỂN KHOẢN", "CHUYEN KHOAN"}:
            return "CK", "Chuyển khoản"
        if val in {"TMCK", "TM/CK"}:
            return "TMCK", "TM/CK"
        clean = (raw_method or "TM/CK").strip()
        return clean[:50], clean[:300]

    @staticmethod
    def _map_item_nature(item_type: str | None) -> int:
        t = (item_type or "NORMAL").strip().upper()
        if t == "PROMOTION":
            return 2
        if t == "DISCOUNT":
            return 3
        if t == "NOTE":
            return 4
        return 1

    @staticmethod
    def _normalize_template_and_series(template_code: str | None, invoice_series: str | None) -> tuple[str, str]:
        """Chuẩn hóa cặp (template_code, invoice_series) theo chuẩn IntrustDSS (VD: '1' + 'C26TNT')."""
        import re

        tpl = (template_code or "").strip()
        ser = (invoice_series or "").strip()
        if not ser:
            return tpl, ser
        # Trường hợp user nhập gộp dạng '1C26TNT' hoặc '1C26MGB' vào invoice_series
        m = re.match(r"^([1-6])([CK]\d{2}[A-Z]{2,3})$", ser, re.IGNORECASE)
        if m:
            prefix_digit, short_series = m.group(1), m.group(2).upper()
            if not tpl or tpl == prefix_digit or tpl.startswith(f"{prefix_digit}/"):
                return prefix_digit, short_series
        # Trường hợp invoice_series đã là 'C26TMG' nhưng template_code vẫn là dạng cũ '1/001'
        if re.match(r"^[CK]\d{2}[A-Z]{2,3}$", ser, re.IGNORECASE):
            m_tpl = re.match(r"^([1-6])/.+$", tpl)
            if m_tpl:
                return m_tpl.group(1), ser.upper()
        return tpl, ser

    def build_provider_payload(
        self,
        doc: PreviewInvoiceDocument,
        config: DistributorInvoiceConfig,
    ) -> dict[str, Any]:
        seed = f"{doc.distributor_id}|{doc.invoice_series}|{','.join(doc.source_order_numbers)}|{datetime.utcnow().isoformat()}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest().upper()
        other_id = f"DMS-{doc.distributor_id}-{digest[:16]}"[:50]

        pm_code, pm_view = self._map_payment_method(doc.payment_method)
        raw_tax = (doc.buyer_tax_code or "").strip()
        raw_cccd = (doc.buyer_cccd or "").strip()
        # Nếu CCCD 12 số bị điền nhầm vào buyer_tax_code thì tự chuyển sang id_card
        if not raw_cccd and raw_tax.isdigit() and len(raw_tax) == 12:
            raw_cccd = raw_tax
            raw_tax = ""

        buyer_name_clean = (doc.buyer_name or doc.buyer_legal_name or "").strip()
        is_generic_retail = buyer_name_clean.lower() in {
            "",
            "khách lẻ",
            "khach le",
            "người tiêu dùng",
            "nguoi tieu dung",
            "người mua không lấy hóa đơn",
            "nguoi mua khong lay hoa don",
        }
        if raw_tax:
            customer_object_code = "DOANH_NGHIEP"
        elif doc.use_retail_m_template and not raw_cccd and is_generic_retail:
            customer_object_code = "NGUOI_TIEU_DUNG"
        else:
            customer_object_code = "CA_NHAN"

        tpl_code, inv_series = self._normalize_template_and_series(
            doc.invoice_template_code or config.invoice_template_code,
            doc.invoice_series or config.invoice_series,
        )

        # Gom tổng tiền hàng / tiền thuế / tiền sau thuế theo từng mức VAT
        # Chỉ gửi giá trị cho mức VAT có phát sinh; mức không phát sinh để None (đúng mẫu Postman IntrustDSS)
        vat_buckets: dict[str, dict[str, Any]] = {
            "0": {"prod": 0.0, "vat": 0.0, "after": 0.0, "used": False},
            "5": {"prod": 0.0, "vat": 0.0, "after": 0.0, "used": False},
            "8": {"prod": 0.0, "vat": 0.0, "after": 0.0, "used": False},
            "10": {"prod": 0.0, "vat": 0.0, "after": 0.0, "used": False},
            "x": {"prod": 0.0, "vat": 0.0, "after": 0.0, "used": False},
            "kkknt": {"prod": 0.0, "vat": 0.0, "after": 0.0, "used": False},
        }

        invoice_products: list[dict[str, Any]] = []
        has_priced_lines = False
        line_item_discounts_total = 0.0
        discount_lines_total = 0.0
        for idx, item in enumerate(doc.items, start=1):
            nature = self._map_item_nature(item.item_type)
            vat_int = int(round(item.vat_rate)) if item.vat_rate is not None else 8
            amount_before = round_vnd(item.amount_before_tax or 0.0)
            amount_vat = round_vnd(item.vat_amount or 0.0)
            raw_after = round_vnd(item.total_amount or (amount_before + amount_vat))
            expected_after = round_vnd(amount_before + amount_vat)
            amount_after = expected_after if abs(raw_after - expected_after) <= 0.02 else raw_after

            if nature == 3:
                # IntrustDSS: dòng chiết khấu thương mại (item_nature=3) truyền số dương trên dòng, trừ vào tổng bucket
                abs_before = abs(amount_before)
                abs_vat = abs(amount_vat)
                abs_after = abs(amount_after)
                discount_lines_total = round_vnd(discount_lines_total + abs_before)
            else:
                abs_before = amount_before
                abs_vat = amount_vat
                abs_after = amount_after

            if nature != 4:
                has_priced_lines = True
                bucket_key = None
                if vat_int == 0:
                    bucket_key = "0"
                elif vat_int == 5:
                    bucket_key = "5"
                elif vat_int == 8:
                    bucket_key = "8"
                elif vat_int == 10:
                    bucket_key = "10"
                elif vat_int == -1:
                    bucket_key = "x"
                elif vat_int == -2:
                    bucket_key = "kkknt"

                if bucket_key is not None:
                    vat_buckets[bucket_key]["used"] = True
                    if nature == 3:
                        vat_buckets[bucket_key]["prod"] = round_vnd(vat_buckets[bucket_key]["prod"] - abs_before)
                        vat_buckets[bucket_key]["vat"] = round_vnd(vat_buckets[bucket_key]["vat"] - abs_vat)
                        vat_buckets[bucket_key]["after"] = round_vnd(vat_buckets[bucket_key]["after"] - abs_after)
                    else:
                        vat_buckets[bucket_key]["prod"] = round_vnd(vat_buckets[bucket_key]["prod"] + amount_before)
                        vat_buckets[bucket_key]["vat"] = round_vnd(vat_buckets[bucket_key]["vat"] + amount_vat)
                        vat_buckets[bucket_key]["after"] = round_vnd(vat_buckets[bucket_key]["after"] + amount_after)

            disc_rate = float(item.discount_rate or 0.0)
            disc_amt = round_vnd(item.discount_amount or 0.0)
            if nature != 3 and disc_amt > 0:
                line_item_discounts_total = round_vnd(line_item_discounts_total + disc_amt)
            if nature == 3:
                line_dict: dict[str, Any] = {
                    "product_code": None,
                    "product_name": (item.product_name or "Chiết khấu")[:1000],
                    "unit_code": None,
                    "unit_name": None,
                    "quantity": None,
                    "price": None,
                    "vat": str(vat_int),
                    "discount": None,
                    "amount_discount": None,
                    "amount": abs_before,
                    "amount_vat": abs_vat,
                    "amount_after_vat": abs_after,
                    "view_order": item.line_number or idx,
                    "item_nature": 3,
                }
            else:
                prod_name = (item.product_name or "Hàng hóa").strip()
                if nature == 2 and "khuyến mại" not in prod_name.lower() and "khuyến mãi" not in prod_name.lower():
                    prod_name = f"{prod_name} (Hàng khuyến mại không thu tiền)"
                line_dict = {
                    "product_code": (item.product_code or "")[:100],
                    "product_name": prod_name[:1000],
                    "unit_code": (item.unit_name or "")[:50],
                    "unit_name": (item.unit_name or "")[:300],
                    "quantity": float(item.quantity or 0.0),
                    "price": round_vnd(item.unit_price or 0.0),
                    "vat": str(vat_int),
                    "discount": disc_rate if disc_rate else None,
                    "amount_discount": disc_amt if disc_amt else None,
                    "amount": amount_before,
                    "amount_vat": amount_vat,
                    "amount_after_vat": amount_after,
                    "view_order": item.line_number or idx,
                    "item_nature": nature,
                }
            invoice_products.append(line_dict)

        # Đồng bộ tổng hóa đơn khớp tuyệt đối với tổng các vat_buckets (chống lỗi IWE129 XSD do lệch làm tròn)
        if has_priced_lines:
            total_amount_before = round_vnd(sum(b["prod"] for b in vat_buckets.values() if b["used"]))
            total_amount_vat = round_vnd(sum(b["vat"] for b in vat_buckets.values() if b["used"]))
            total_amount_after = round_vnd(sum(b["after"] for b in vat_buckets.values() if b["used"]))
        else:
            total_amount_before = round_vnd(doc.subtotal_before_tax or 0.0)
            total_amount_vat = round_vnd(doc.vat_amount or 0.0)
            total_amount_after = round_vnd(doc.total_payment or 0.0)

        computed_total_discount = round_vnd(line_item_discounts_total + discount_lines_total)
        total_discount_amount = round_vnd(
            max(float(doc.discount_amount or 0.0), computed_total_discount),
        )

        def _bval(key: str, field: str) -> float | None:
            return vat_buckets[key][field] if vat_buckets[key]["used"] else None

        raw_addr = (doc.buyer_address or "").strip()
        buyer_addr = (raw_addr or ("Việt Nam" if customer_object_code == "DOANH_NGHIEP" else ""))[:400]

        adj_type = int(doc.adjustment_type or 1)
        invoice_obj: dict[str, Any] = {
            "other_id": other_id,
            "template_code": tpl_code,
            "invoice_series": inv_series,
            "origin_id": (doc.origin_id or "").strip() or None,
            "doc_relate_symbol": (doc.doc_relate_symbol or "").strip() or None,
            "doc_relate_date": (doc.doc_relate_date or "").strip() or None,
            "adjustment_type": adj_type,
            "customer_object_code": customer_object_code,
            "customer_name": (doc.buyer_legal_name or doc.buyer_name or "")[:500] if raw_tax else "",
            "buyer_tax_code": raw_tax[:50],
            "buyer_name": (buyer_name_clean or "Khách lẻ")[:500],
            "buyer_mobile": (doc.buyer_phone or "").strip()[:50],
            "buyer_email": (doc.buyer_email or ""),
            "buyer_address": buyer_addr,
            "payment_method_name": pm_code,
            "payment_method_view_name": pm_view,
            "note": (doc.note or "").strip()[:4000] or None,
            "amount": total_amount_before,
            "amount_discount": total_discount_amount,
            "amount_vat0": _bval("0", "vat"),
            "amount_vat5": _bval("5", "vat"),
            "amount_vat8": _bval("8", "vat"),
            "amount_vat10": _bval("10", "vat"),
            "amount_vatx": _bval("x", "vat"),
            "total_amount_product_vat0": _bval("0", "prod"),
            "total_amount_product_vat5": _bval("5", "prod"),
            "total_amount_product_vat8": _bval("8", "prod"),
            "total_amount_product_vat10": _bval("10", "prod"),
            "total_amount_product_vatx": _bval("x", "prod"),
            "total_amount_product_vat_kkknt": _bval("kkknt", "prod"),
            "amount_after_vat0": _bval("0", "after"),
            "amount_after_vat5": _bval("5", "after"),
            "amount_after_vat8": _bval("8", "after"),
            "amount_after_vat10": _bval("10", "after"),
            "amount_after_vatx": _bval("x", "after"),
            "amount_after_vat_kkknt": _bval("kkknt", "after"),
            "total_amount_vat": total_amount_vat,
            "amount_after_vat": total_amount_after,
            "total_payment": total_amount_after,
            "currency_code": "VND",
            "currency_rate": None,
            "the_order": ", ".join(doc.source_order_numbers)[:100] or None,
            "invoice_products": invoice_products,
        }
        if adj_type in {3, 5, 13, 15}:
            invoice_obj["destroy_reason"] = (doc.destroy_reason or doc.note or "").strip()[:1000] or None
            if doc.adjustment_reason_code is not None and str(doc.adjustment_reason_code).strip():
                invoice_obj["adjustment_reason_code"] = str(doc.adjustment_reason_code).strip()
        if raw_cccd:
            invoice_obj["id_card"] = raw_cccd[:12]
        return {"invoice": invoice_obj}

    def issue_invoice(
        self,
        doc: PreviewInvoiceDocument,
        config: DistributorInvoiceConfig,
        publish_immediately: bool = True,
    ) -> dict[str, Any]:
        payload = self.build_provider_payload(doc, config)

        password = decrypt_supplier_secret(config.encrypted_secret) or ""
        taxcode = (doc.seller_tax_code or "").strip()
        client = IntrustEInvoiceClient(
            taxcode=taxcode,
            username=(config.username or "").strip(),
            password=password,
            base_url=config.api_url,
        )

        raw_res = (
            client.export_invoice(payload)
            if publish_immediately
            else client.export_invoice_draft(payload)
        )
        return self._map_issue_response(
            raw_res,
            payload=payload,
            config=config,
            publish_immediately=publish_immediately,
        )

    def create_internal_review_draft(
        self,
        doc: PreviewInvoiceDocument,
        config: DistributorInvoiceConfig,
    ) -> dict[str, Any]:
        """Build and persist a DMS-only review draft without creating it at Intrust."""
        payload = self.build_provider_payload(doc, config)
        return {
            "success": True,
            "is_simulated": False,
            "provider": self.provider_code,
            "status": "DRAFT",
            "provider_status": "DMS_REVIEW_PENDING",
            "other_id": payload["invoice"]["other_id"],
            "external_invoice_id": None,
            "invoice_number": None,
            "invoice_series": str(payload["invoice"]["invoice_series"] or config.invoice_series),
            "invoice_template_code": str(
                payload["invoice"]["template_code"] or config.invoice_template_code
            ),
            "tax_authority_code": None,
            "verify_code": None,
            "link_pdf_file": None,
            "transaction_id": None,
            "issued_at": None,
            "provider_payload": payload,
            "raw_response": {"workflow_state": "DMS_REVIEW_PENDING"},
        }

    def publish_saved_payload(
        self,
        payload: dict[str, Any],
        config: DistributorInvoiceConfig,
        seller_tax_code: str,
    ) -> dict[str, Any]:
        """Publish a previously reviewed local draft using its original provider payload."""
        invoice_data = payload.get("invoice")
        if not isinstance(invoice_data, dict) or not str(invoice_data.get("other_id") or "").strip():
            raise IntrustEInvoiceError("Bản nháp nội bộ thiếu mã other_id hoặc dữ liệu hóa đơn.")
        password = decrypt_supplier_secret(config.encrypted_secret) or ""
        client = IntrustEInvoiceClient(
            taxcode=(seller_tax_code or "").strip(),
            username=(config.username or "").strip(),
            password=password,
            base_url=config.api_url,
        )
        raw_res = client.export_invoice(payload)
        return self._map_issue_response(
            raw_res,
            payload=payload,
            config=config,
            publish_immediately=True,
        )

    def _map_issue_response(
        self,
        raw_res: dict[str, Any],
        *,
        payload: dict[str, Any],
        config: DistributorInvoiceConfig,
        publish_immediately: bool,
    ) -> dict[str, Any]:
        other_id = str((payload.get("invoice") or {}).get("other_id") or "")
        data = raw_res.get("data") or {}
        provider_status = str(data.get("status") or ("DA_GUI_CQT" if publish_immediately else "GHI_TAM"))
        internal_status = map_intrust_status_to_internal(
            provider_status,
            default_status="ISSUED" if publish_immediately else "DRAFT",
        )

        return {
            "success": True,
            "is_simulated": False,
            "provider": self.provider_code,
            "status": internal_status,
            "provider_status": provider_status,
            "other_id": str(data.get("other_id") or other_id),
            "external_invoice_id": str(data.get("id") or "") or None,
            "invoice_number": str(data.get("invoice_number") or "") or None,
            "invoice_series": str(data.get("invoice_series") or config.invoice_series),
            "invoice_template_code": str(data.get("template_code") or config.invoice_template_code),
            "tax_authority_code": str(data.get("tax_authority_code") or "") or None,
            "verify_code": str(data.get("verify_code") or "") or None,
            "link_pdf_file": str(data.get("link_pdf_file") or "") or None,
            "transaction_id": str(data.get("id") or other_id),
            "issued_at": data.get("invoice_date") or (datetime.utcnow().isoformat() if publish_immediately else None),
            "lookup_url": data.get("link_pdf_file"),
            "provider_payload": payload,
            "raw_response": raw_res,
        }

    def preview_invoice(
        self,
        doc: PreviewInvoiceDocument,
        config: DistributorInvoiceConfig,
    ) -> dict[str, Any]:
        """Gọi POST /integrate/partner/invoices/preview lấy file PDF xem trước (base64) từ IntrustDSS."""
        payload = self.build_provider_payload(doc, config)
        password = decrypt_supplier_secret(config.encrypted_secret) or ""
        taxcode = (doc.seller_tax_code or "").strip()
        client = IntrustEInvoiceClient(
            taxcode=taxcode,
            username=(config.username or "").strip(),
            password=password,
            base_url=config.api_url,
        )
        res = client.preview_invoice(payload)
        return {
            "file_name": res["file_name"],
            "file_content": res["file_content"],
            "invoice_template_code": doc.invoice_template_code or config.invoice_template_code,
            "invoice_series": doc.invoice_series or config.invoice_series,
            "buyer_name": doc.buyer_name,
            "seller_tax_code": taxcode,
        }


PROVIDER_REGISTRY: dict[str, BaseEInvoiceProvider] = {
    "MISA": MisaMeInvoiceProvider(),
    "VIETTEL": ViettelSInvoiceProvider(),
    "VNPT": VnptInvoiceProvider(),
    "EASYINVOICE": EasyInvoiceProvider(),
    "BKAV": EasyInvoiceProvider(),
    "INTRUST": IntrustEInvoiceProvider(),
}


def get_einvoice_provider(provider_name: str) -> BaseEInvoiceProvider:
    return PROVIDER_REGISTRY.get(provider_name.upper().strip(), MisaMeInvoiceProvider())


def _safe_float(payload: dict[str, Any], keys: tuple[str, ...], default: float = 0.0) -> float:
    for k in keys:
        if k in payload and payload[k] is not None and str(payload[k]).strip() != "":
            try:
                return float(str(payload[k]).replace(",", "").strip())
            except ValueError:
                continue
    return default


def _safe_str(payload: dict[str, Any], keys: tuple[str, ...], default: str = "") -> str:
    for k in keys:
        if k in payload and payload[k] is not None and str(payload[k]).strip() != "":
            return str(payload[k]).strip()
    return default


def _allocate_order_discounts(rows: list[VinamilkOrderSnapshot]) -> dict[int, float]:
    discounts_by_order: dict[str, float] = {}
    gross_by_order: dict[str, list[tuple[int, float]]] = defaultdict(list)
    for row in rows:
        raw = row.raw_payload if isinstance(row.raw_payload, dict) else {}
        order_key = row.order_number or f"SNAPSHOT:{row.id}"
        discount = _safe_float(raw, ("Chiết khấu đơn hàng", "OrderDiscount"), 0.0)
        discounts_by_order[order_key] = max(discounts_by_order.get(order_key, 0.0), discount)

        quantity = _safe_float(raw, ("Số lượng", "quantity", "qty"), 0.0)
        if quantity <= 0:
            continue
        price = _safe_float(raw, ("Giá bán", "unitPrice", "price"), 0.0)
        value = _safe_float(raw, ("Giá trị", "totalValue", "subtotal"), quantity * price)
        gross = round(quantity * price) if price > 0 else round(value)
        if gross > 0:
            gross_by_order[order_key].append((row.id, gross))

    allocations: dict[int, float] = {}
    for order_key, discount in discounts_by_order.items():
        lines = gross_by_order.get(order_key, [])
        total_gross = sum(gross for _, gross in lines)
        if discount <= 0 or total_gross <= 0:
            continue
        existing_line_discount = sum(
            _safe_float(
                row.raw_payload if isinstance(row.raw_payload, dict) else {},
                ("Số tiền CK", "discountAmount", "totalDiscount"),
                0.0,
            )
            for row in rows
            if (row.order_number or f"SNAPSHOT:{row.id}") == order_key
        )
        remaining = max(0, round(discount - existing_line_discount))
        if remaining == 0:
            continue
        for index, (snapshot_id, gross) in enumerate(lines):
            share = remaining if index == len(lines) - 1 else round(remaining * gross / total_gross)
            allocations[snapshot_id] = share
            remaining -= share
    return allocations


class InvoiceFormEngine:
    """Động cơ xây dựng Form Hóa Đơn Điện Tử Động theo cấu hình riêng của từng Nhà phân phối."""

    @staticmethod
    def build_invoice_previews(
        db: Session,
        distributor: Distributor,
        config: DistributorInvoiceConfig,
        order_numbers: list[str],
        buyer_override: dict[str, Any] | None = None,
    ) -> list[PreviewInvoiceDocument]:
        clean_order_nums = [o.strip() for o in order_numbers if o and o.strip()]
        if not clean_order_nums:
            return []

        snapshots = db.scalars(
            select(VinamilkOrderSnapshot)
            .where(
                VinamilkOrderSnapshot.order_number.in_(clean_order_nums),
                VinamilkOrderSnapshot.product_code.is_not(None),
            )
            .order_by(VinamilkOrderSnapshot.order_number, VinamilkOrderSnapshot.id)
        ).all()

        if not snapshots:
            return []

        # Tra cứu thông tin khách hàng (MST, Địa chỉ, Tên pháp lý) — hỗ trợ khớp cả mã gốc lẫn 3 ký tự cuối Vinamilk
        cust_codes: set[str] = set()
        for s in snapshots:
            if s.customer_code:
                cust_codes.add(s.customer_code.strip())
                raw_sup = (
                    (s.raw_payload.get("Nguồn đồng bộ") or s.raw_payload.get("Nhà cung cấp"))
                    if isinstance(s.raw_payload, dict)
                    else "VINAMILK"
                )
                norm = normalize_vinamilk_customer_code(s.customer_code, str(raw_sup or "VINAMILK"))
                if norm:
                    cust_codes.add(norm)
        customers_by_code: dict[str, Customer] = {}
        if cust_codes:
            cust_rows = db.scalars(
                select(Customer)
                .options(
                    selectinload(Customer.addresses),
                    selectinload(Customer.store),
                    selectinload(Customer.company),
                )
                .where(Customer.code.in_(cust_codes))
            ).all()
            customers_by_code = {c.code.strip().upper(): c for c in cust_rows if c.code}

        # Tra cứu mã sản phẩm DMS (kèm Sản phẩm XHĐ) từ distributor_products
        prod_codes = {s.product_code.strip().upper() for s in snapshots if s.product_code}
        products_by_sku: dict[str, DistributorProduct] = {}
        if prod_codes:
            prod_rows = db.scalars(
                select(DistributorProduct)
                .options(selectinload(DistributorProduct.invoice_product))
                .where(func.upper(DistributorProduct.distributor_sku).in_(prod_codes))
                .order_by(DistributorProduct.id.asc())
            ).all()
            for p in prod_rows:
                if p.distributor_sku:
                    products_by_sku.setdefault(p.distributor_sku.strip().upper(), p)

        # Nếu cấu hình xuất HĐĐT theo thực giao (DELIVERED), tra cứu số lượng trả hàng đã nhập kho
        effective_qty_source = (getattr(config, "invoice_qty_source", None) or "DELIVERED").upper()
        returned_qty_by_order_sku: dict[tuple[str, str], float] = defaultdict(float)
        if effective_qty_source == "DELIVERED":
            from app.models.inventory import DeliveryRequestOrder
            from app.models.finance import DeliveryReturn, DeliveryReturnItem

            upper_order_nums = list({(s.order_number or "").strip().upper() for s in snapshots if s.order_number})
            if upper_order_nums:
                ret_rows = db.execute(
                    select(
                        DeliveryRequestOrder.order_number,
                        DistributorProduct.distributor_sku,
                        func.coalesce(
                            DeliveryReturnItem.actual_received_qty,
                            DeliveryReturnItem.quantity,
                        ),
                    )
                    .join(DeliveryReturn, DeliveryReturn.id == DeliveryReturnItem.delivery_return_id)
                    .join(DeliveryRequestOrder, DeliveryRequestOrder.id == DeliveryReturn.order_id)
                    .join(DistributorProduct, DistributorProduct.id == DeliveryReturnItem.product_id)
                    .where(
                        func.upper(DeliveryRequestOrder.order_number).in_(upper_order_nums),
                        DeliveryReturn.status.in_(("WAREHOUSE_RECEIVED", "APPROVED")),
                    )
                ).all()
                for ord_num, sku_code, ret_q in ret_rows:
                    if ord_num and sku_code and ret_q:
                        returned_qty_by_order_sku[(ord_num.strip().upper(), sku_code.strip().upper())] += float(ret_q)

        # Phân nhóm đơn hàng:
        # - Nếu config.combine_orders == True: Gộp các đơn hàng có cùng Mã khách hàng thành 1 Hóa đơn
        # - Nếu config.combine_orders == False: Mỗi đơn hàng sinh ra 1 Hóa đơn riêng biệt
        grouped_snapshots: dict[str, list[VinamilkOrderSnapshot]] = defaultdict(list)
        for snap in snapshots:
            if config.combine_orders:
                group_key = f"CUST:{snap.customer_code or 'DEFAULT'}"
            else:
                group_key = f"ORD:{snap.order_number}"
            grouped_snapshots[group_key].append(snap)

        documents: list[PreviewInvoiceDocument] = []
        provider_impl = get_einvoice_provider(config.provider)

        for _, group_rows in grouped_snapshots.items():
            first_row = group_rows[0]
            first_raw = first_row.raw_payload if isinstance(first_row.raw_payload, dict) else {}
            raw_cust_code = first_row.customer_code or _safe_str(first_raw, ("Mã KH", "customerCode"), "KH-LE")
            raw_sup = str(first_raw.get("Nguồn đồng bộ") or first_raw.get("Nhà cung cấp") or "VINAMILK")
            norm_cust_code = normalize_vinamilk_customer_code(raw_cust_code, raw_sup)
            cust_obj = (
                customers_by_code.get(raw_cust_code.strip().upper())
                or customers_by_code.get(norm_cust_code.strip().upper())
            )
            cust_code = cust_obj.code if cust_obj else norm_cust_code

            buyer_name = (
                (buyer_override or {}).get("buyer_name")
                or first_row.customer_name
                or (cust_obj.name if cust_obj else "")
                or _safe_str(first_raw, ("Tên KH", "customerName"), "Khách hàng lẻ")
            )
            buyer_legal_name = (
                (buyer_override or {}).get("buyer_legal_name")
                or (cust_obj.store.name if cust_obj and cust_obj.store else "")
                or buyer_name
            )
            buyer_tax_code = (
                (buyer_override or {}).get("buyer_tax_code")
                or (cust_obj.tax_code if cust_obj and cust_obj.tax_code else "")
                or _safe_str(first_raw, ("Mã số thuế", "taxCode", "mst_khach"), "")
            )
            default_addr = ""
            if cust_obj:
                if cust_obj.addresses:
                    default_addr = cust_obj.addresses[0].address
                elif cust_obj.store and cust_obj.store.address:
                    default_addr = cust_obj.store.address
            buyer_address = (
                (buyer_override or {}).get("buyer_address")
                or default_addr
                or _safe_str(first_raw, ("Địa chỉ", "customerAddress", "address"), "Việt Nam")
            )
            payment_method = (
                (buyer_override or {}).get("payment_method")
                or config.default_payment_method
                or "TM/CK"
            )
            supplier_code = _safe_str(first_raw, ("Nhà cung cấp", "supplierCode"), "VINAMILK")

            src_orders = list(dict.fromkeys(r.order_number for r in group_rows if r.order_number))

            items: list[PreviewInvoiceLine] = []
            line_no = 1
            total_sub_before_tax = 0.0
            total_discount = 0.0
            total_vat = 0.0
            discount_by_vat_rate: dict[float, float] = defaultdict(float)
            promo_notes: list[str] = []
            order_discount_allocations = _allocate_order_discounts(group_rows)

            for row in group_rows:
                raw = row.raw_payload if isinstance(row.raw_payload, dict) else {}
                raw_sku = row.product_code or _safe_str(raw, ("Mã sản phẩm", "productCode"), "SKU")
                raw_name = row.product_name or _safe_str(raw, ("Tên sản phẩm", "productName"), raw_sku)
                prod_obj = products_by_sku.get((raw_sku or "").strip().upper())

                # Chọn mã SKU hiển thị trên form hóa đơn theo cấu hình NPP
                if config.product_code_source == "DISTRIBUTOR_SKU" and prod_obj is not None:
                    display_code = prod_obj.npp_code or raw_sku
                    display_name = prod_obj.npp_name or raw_name
                else:
                    display_code = raw_sku
                    display_name = raw_name

                fallback_unit = "Hộp"
                if prod_obj is not None:
                    inv_p = getattr(prod_obj, "invoice_product", None)
                    if inv_p and getattr(inv_p, "unit_name", None):
                        fallback_unit = inv_p.unit_name
                    elif getattr(prod_obj, "unit", None):
                        fallback_unit = prod_obj.unit if isinstance(prod_obj.unit, str) else getattr(prod_obj.unit, "name", "Hộp")
                unit_name = _safe_str(
                    raw,
                    ("ĐVT", "unit", "uom"),
                    fallback_unit,
                )
                qty = _safe_float(raw, ("Số lượng", "quantity", "qty"), 0.0)
                if effective_qty_source == "DELIVERED" and row.order_number and raw_sku:
                    ret_key = (row.order_number.strip().upper(), raw_sku.strip().upper())
                    ret_deduct = returned_qty_by_order_sku.get(ret_key, 0.0)
                    if ret_deduct > 0:
                        applied_deduct = min(qty, ret_deduct)
                        qty = max(0.0, qty - applied_deduct)
                        returned_qty_by_order_sku[ret_key] = max(0.0, ret_deduct - applied_deduct)
                promo_qty = _safe_float(
                    raw, ("Số lượng KM", "promotionQuantity", "freeQuantity", "giftQuantity"), 0.0
                )
                price = _safe_float(raw, ("Giá bán", "unitPrice", "price"), 0.0)
                gross_val = _safe_float(raw, ("Giá trị", "totalValue", "subtotal"), qty * price)
                if price == 0 and qty > 0 and gross_val > 0:
                    price = round(gross_val / qty, 2)
                disc_amt = _safe_float(raw, ("Số tiền CK", "discountAmount", "totalDiscount"), 0.0)
                order_disc_amt = order_discount_allocations.get(row.id, 0.0)
                product_default_vat = (
                    float(prod_obj.vat_rate)
                    if (prod_obj is not None and getattr(prod_obj, "vat_rate", None) is not None)
                    else config.default_vat_rate
                )
                vat_rate = _safe_float(raw, ("Thuế suất", "vatRate"), product_default_vat)

                if qty > 0:
                    line_gross = round_vnd(to_money(qty) * to_money(price)) if price > 0 else round_vnd(gross_val)
                    line_discount = float(to_money(disc_amt) + to_money(order_disc_amt))
                    effective_disc = round_vnd(line_discount) if config.discount_display == "BY_LINE" else 0
                    amt_before_tax = max(0, line_gross - effective_disc)
                    disc_rate = float(to_money((effective_disc / line_gross) * 100)) if line_gross > 0 else 0.0
                    vat_amt = calc_vat_vnd(amt_before_tax, vat_rate)
                    line_total = amt_before_tax + vat_amt

                    source_sku = prod_obj.sku if prod_obj else raw_sku
                    items.append(
                        PreviewInvoiceLine(
                            line_number=line_no,
                            item_type="NORMAL",
                            product_code=display_code,
                            product_name=display_name,
                            unit_name=unit_name,
                            quantity=qty,
                            unit_price=price,
                            discount_rate=disc_rate,
                            discount_amount=effective_disc,
                            amount_before_tax=amt_before_tax,
                            vat_rate=vat_rate,
                            vat_amount=vat_amt,
                            total_amount=line_total,
                            source_order_number=row.order_number,
                            source_sku=source_sku,
                            source_quantity=qty,
                            source_unit=unit_name,
                        )
                    )
                    line_no += 1
                    total_sub_before_tax += amt_before_tax
                    total_discount += line_discount
                    if config.discount_display == "TOTAL_BOTTOM" and line_discount > 0:
                        discount_by_vat_rate[vat_rate] += line_discount
                    total_vat += vat_amt

                # Xử lý hàng khuyến mãi theo quy tắc riêng của NPP
                if promo_qty > 0:
                    source_sku = prod_obj.sku if prod_obj else raw_sku
                    if config.promo_handling == "ZERO_PRICE":
                        items.append(
                            PreviewInvoiceLine(
                                line_number=line_no,
                                item_type="PROMOTION",
                                product_code=display_code,
                                product_name=f"{display_name} (Hàng khuyến mãi không thu tiền)",
                                unit_name=unit_name,
                                quantity=promo_qty,
                                unit_price=0.0,
                                discount_rate=0.0,
                                discount_amount=0.0,
                                amount_before_tax=0.0,
                                vat_rate=vat_rate,
                                vat_amount=0.0,
                                total_amount=0.0,
                                source_order_number=row.order_number,
                                source_sku=source_sku,
                                source_quantity=promo_qty,
                                source_unit=unit_name,
                            )
                        )
                        line_no += 1
                    elif config.promo_handling == "DISCOUNT_LINE" and price > 0:
                        promo_val = round_vnd(to_money(promo_qty) * to_money(price))
                        items.append(
                            PreviewInvoiceLine(
                                line_number=line_no,
                                item_type="PROMOTION",
                                product_code=display_code,
                                product_name=f"{display_name} (Hàng tặng kèm chiết khấu 100%)",
                                unit_name=unit_name,
                                quantity=promo_qty,
                                unit_price=price,
                                discount_rate=100.0,
                                discount_amount=promo_val,
                                amount_before_tax=0.0,
                                vat_rate=vat_rate,
                                vat_amount=0.0,
                                total_amount=0.0,
                                source_order_number=row.order_number,
                                source_sku=source_sku,
                                source_quantity=promo_qty,
                                source_unit=unit_name,
                            )
                        )
                        line_no += 1
                    elif config.promo_handling == "NOTE_ONLY":
                        promo_notes.append(f"{display_name}: {promo_qty:g} {unit_name}")

            # Nếu NPP chọn hiển thị chiết khấu tổng ở cuối hóa đơn (TOTAL_BOTTOM)
            if config.discount_display == "TOTAL_BOTTOM" and total_discount > 0:
                if discount_by_vat_rate:
                    vat_reduction = sum(
                        calc_vat_vnd(d_amt, rate)
                        for rate, d_amt in discount_by_vat_rate.items()
                    )
                else:
                    vat_reduction = calc_vat_vnd(total_discount, config.default_vat_rate)
                disc_vnd = round_vnd(total_discount)
                total_sub_before_tax = max(0, round_vnd(total_sub_before_tax) - disc_vnd)
                total_vat = max(0, round_vnd(total_vat) - vat_reduction)
                items.append(
                    PreviewInvoiceLine(
                        line_number=line_no,
                        item_type="DISCOUNT",
                        product_code="CK-TM",
                        product_name="Chiết khấu thương mại theo đơn hàng",
                        unit_name="Lần",
                        quantity=1,
                        unit_price=-disc_vnd,
                        discount_rate=0.0,
                        discount_amount=disc_vnd,
                        amount_before_tax=-disc_vnd,
                        vat_rate=config.default_vat_rate,
                        vat_amount=-vat_reduction,
                        total_amount=-(disc_vnd + vat_reduction),
                        source_order_number=",".join(src_orders),
                    )
                )

            sub_vnd = round_vnd(total_sub_before_tax)
            vat_vnd = round_vnd(total_vat)
            total_payment = sub_vnd + vat_vnd
            note_parts = [f"Xuất theo đơn hàng DMS: {', '.join(src_orders)}"]
            if promo_notes:
                note_parts.append(f"Hàng KM kèm theo: {'; '.join(promo_notes)}")
            layout_cfg = config.form_layout_config or {}
            if layout_cfg.get("footer_note"):
                note_parts.append(str(layout_cfg["footer_note"]))

            seller_comp = cust_obj.company if (cust_obj and cust_obj.company) else None
            resolved_seller_mst = (
                (seller_comp.tax_code.strip() if (seller_comp and seller_comp.tax_code) else "")
                or (distributor.tax_code or "0100109106")
            )
            doc = PreviewInvoiceDocument(
                distributor_id=distributor.id,
                distributor_code=distributor.code,
                distributor_name=distributor.name,
                seller_company_id=seller_comp.id if seller_comp else None,
                seller_tax_code=resolved_seller_mst,
                seller_address=distributor.address or "Việt Nam",
                seller_phone=distributor.phone or "",
                seller_bank_account=config.seller_bank_account or "",
                seller_bank_name=config.seller_bank_name or "",
                invoice_config_id=config.id,
                provider=config.provider,
                invoice_template_code=config.invoice_template_code,
                invoice_series=config.invoice_series,
                supplier_code=supplier_code,
                source_order_numbers=src_orders,
                buyer_code=cust_code,
                buyer_name=buyer_name,
                buyer_legal_name=buyer_legal_name,
                buyer_tax_code=buyer_tax_code,
                buyer_address=buyer_address,
                payment_method=payment_method,
                subtotal_before_tax=sub_vnd,
                discount_amount=round_vnd(total_discount),
                vat_rate=config.default_vat_rate,
                vat_amount=vat_vnd,
                total_payment=total_payment,
                vat_breakdown=build_vat_breakdown(items),
                amount_in_words=number_to_vietnamese_words(total_payment),
                note=" | ".join(note_parts),
                form_layout_config=layout_cfg,
                items=items,
            )
            doc.provider_payload_preview = provider_impl.build_provider_payload(doc, config)
            documents.append(doc)

        return documents

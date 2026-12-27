from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
import hashlib
from io import BytesIO
import json
import time
import unicodedata
from typing import Any
import httpx
from openpyxl import load_workbook
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.multi_tenant_invoice import DistributorSupplierConfig
from app.models.vinamilk import VinamilkOrderSnapshot
from app.services.vinamilk_customer_code import normalize_vinamilk_customer_code
from app.services.supplier_secrets import decrypt_supplier_secret, encrypt_supplier_secret


class CanonicalOrderItem(BaseModel):
    """Dòng sản phẩm chuẩn hóa (Canonical Order Item) độc lập với Nhà cung cấp."""

    product_code: str
    product_name: str
    unit: str = "Hộp"
    quantity: float = 0.0
    promo_quantity: float = 0.0
    unit_price: float = 0.0
    discount_amount: float = 0.0
    vat_rate: float = 8.0
    line_total: float = 0.0
    promotion_code: str | None = None
    promotion_name: str | None = None


class CanonicalOrder(BaseModel):
    """Mô hình Đơn hàng chuẩn hóa duy nhất (Canonical Order Model - CDM)."""

    supplier_code: str
    supplier_name: str | None = None
    distributor_code: str | None = None
    order_number: str
    order_date: date
    delivery_date: date | None = None
    customer_code: str
    customer_name: str
    customer_tax_code: str | None = None
    customer_address: str | None = None
    staff_code: str | None = None
    staff_name: str | None = None
    status: str = "Đã duyệt"
    order_discount: float = 0.0
    items: list[CanonicalOrderItem] = Field(default_factory=list)


# Các mẫu ánh xạ trường dữ liệu mặc định (Presets) của các Nhà cung cấp lớn
SUPPLIER_FIELD_MAPPING_PRESETS: dict[str, dict[str, Any]] = {
    "VINAMILK": {
        "supplier_name": "Vinamilk (DMS One)",
        "connector_type": "PORTAL_PLAYWRIGHT",
        "api_endpoint_url": "https://vinamilk.dmsone.vn/sale-product/search-sale/search",
        "auth_type": "COOKIE",
        "field_mapping": {
            "order_number": "Số đơn hàng",
            "order_date": "Ngày đơn hàng",
            "delivery_date": "Ngày giao hàng",
            "supplier_name": "Nhà cung cấp",
            "customer_code": "Mã KH",
            "customer_name": "Tên KH",
            "customer_tax_code": "Mã số thuế",
            "customer_address": "Địa chỉ",
            "product_code": "Mã sản phẩm",
            "product_name": "Tên sản phẩm",
            "unit": "ĐVT",
            "quantity": "Số lượng",
            "promo_quantity": "Số lượng KM",
            "unit_price": "Giá bán",
            "discount_amount": "Số tiền CK",
            "vat_rate": "Thuế suất",
            "line_total": "Thành tiền",
            "staff_code": "Mã NVBH",
            "staff_name": "Tên NVBH",
        },
    },
    "MASAN": {
        "supplier_name": "Masan Consumer (Masan DMS)",
        "connector_type": "REST_API",
        "api_endpoint_url": "https://dms-api.masangroup.com/v2/distributor/orders",
        "auth_type": "BEARER_TOKEN",
        "field_mapping": {
            "order_number": "so_don_hang",
            "order_date": "ngay_dat",
            "delivery_date": "ngay_giao",
            "customer_code": "ma_khach_hang",
            "customer_name": "ten_khach_hang",
            "customer_tax_code": "mst_khach",
            "customer_address": "dia_chi_giao",
            "product_code": "ma_sku",
            "product_name": "ten_hang_hoa",
            "unit": "don_vi_tinh",
            "quantity": "so_luong_ban",
            "promo_quantity": "so_luong_tang",
            "unit_price": "don_gia_chua_vat",
            "discount_amount": "chiet_khau_dong",
            "vat_rate": "thue_gtgt",
            "line_total": "tong_tien_dong",
            "staff_code": "ma_nvbh",
            "staff_name": "ten_nvbh",
        },
    },
    "UNILEVER": {
        "supplier_name": "Unilever Việt Nam (U-Shop / DMS)",
        "connector_type": "REST_API",
        "api_endpoint_url": "https://partner.unilever.com.vn/api/orders/export",
        "auth_type": "API_KEY",
        "field_mapping": {
            "order_number": "orderNo",
            "order_date": "orderDate",
            "delivery_date": "deliveryDate",
            "customer_code": "outletCode",
            "customer_name": "outletName",
            "customer_tax_code": "buyerTaxCode",
            "customer_address": "outletAddress",
            "product_code": "materialCode",
            "product_name": "materialDescription",
            "unit": "uom",
            "quantity": "billedQty",
            "promo_quantity": "freeGoodsQty",
            "unit_price": "basePrice",
            "discount_amount": "tradeDiscount",
            "vat_rate": "vatPercent",
            "line_total": "netAmount",
            "staff_code": "salesRepId",
            "staff_name": "salesRepName",
        },
    },
    "NESTLE": {
        "supplier_name": "Nestlé Việt Nam (DMS Portal)",
        "connector_type": "EXCEL_DYNAMIC",
        "api_endpoint_url": "https://dms.nestle.com.vn/export/sales-orders",
        "auth_type": "BASIC_AUTH",
        "field_mapping": {
            "order_number": "DocNumber",
            "order_date": "DocDate",
            "delivery_date": "ShipDate",
            "customer_code": "CustID",
            "customer_name": "CustName",
            "customer_tax_code": "TaxRegNo",
            "customer_address": "ShipToAddress",
            "product_code": "ItemCode",
            "product_name": "ItemName",
            "unit": "Unit",
            "quantity": "OrderQty",
            "promo_quantity": "BonusQty",
            "unit_price": "UnitPrice",
            "discount_amount": "DiscAmt",
            "vat_rate": "TaxRate",
            "line_total": "TotalLineAmt",
            "staff_code": "SalerCode",
            "staff_name": "SalerName",
        },
    },
    "KIOTVIET": {
        "supplier_name": "KiotViet (Web API / Hóa đơn bán hàng)",
        "connector_type": "REST_API",
        "api_endpoint_url": "https://api-man1.kiotviet.vn/api/invoices?format=json&$top=15",
        "auth_type": "COOKIE",
        "field_mapping": {
            "order_number": "Code",
            "order_date": "PurchaseDate",
            "delivery_date": "CreatedDate",
            "customer_code": "CustomerCode",
            "customer_name": "CustomerName",
            "customer_tax_code": "CustomerTaxCode",
            "customer_address": "CustomerAddress",
            "product_code": "ProductCode",
            "product_name": "ProductName",
            "unit": "Unit",
            "quantity": "Quantity",
            "promo_quantity": "bonusQuantity",
            "unit_price": "Price",
            "discount_amount": "Discount",
            "vat_rate": "Tax",
            "line_total": "SubTotal",
            "staff_code": "SoldById",
            "staff_name": "SoldByGivenName",
        },
    },
    "NAZZY": {
        "supplier_name": "DMS Nazzy (NPP Mai Gold)",
        "connector_type": "REST_API",
        "api_endpoint_url": "http://dms21.nazzy.vn/handler/BillsHandler.ashx",
        "auth_type": "COOKIE",
        "field_mapping": {
            "order_number": "Code",
            "order_date": "BillsDate",
            "delivery_date": "CreateDate",
            "supplier_name": "GroupName",
            "customer_code": "CustomerCode",
            "customer_name": "CustomerName",
            "customer_tax_code": "CustomerTaxCode",
            "customer_address": "Address",
            "product_code": "ProductCode",
            "product_name": "ProductName",
            "unit": "UnitName",
            "quantity": "Amount",
            "promo_quantity": "promo_quantity",
            "unit_price": "PriceNow",
            "discount_amount": "Discount",
            "order_discount": "OrderDiscount",
            "vat_rate": "TaxPercent",
            "line_total": "TotalPrice",
            "staff_code": "SaleEmployeeCode",
            "staff_name": "SaleEmployeeName",
            "promotion_code": "PromotionCode",
            "promotion_name": "PromotionName",
        },
    },
    "GAUDO": {
        "supplier_name": "Gấu Đỏ (AsiaFoods DMS)",
        "connector_type": "REST_API",
        "api_endpoint_url": "https://sales.asiafoods.vn/sale-product/search-sale/search",
        "auth_type": "COOKIE",
        "field_mapping": {
            "order_number": "orderNumber",
            "order_date": "orderDate",
            "delivery_date": "deliveryDate",
            "supplier_name": "supplierName",
            "customer_code": "customerCode",
            "customer_name": "customerName",
            "customer_tax_code": "customerTaxCode",
            "customer_address": "address",
            "product_code": "productCode",
            "product_name": "productName",
            "unit": "unit",
            "quantity": "quantity",
            "promo_quantity": "promo_quantity",
            "unit_price": "unitPrice",
            "discount_amount": "discountAmount",
            "order_discount": "totalDiscount",
            "vat_rate": "vatRate",
            "line_total": "lineTotal",
            "staff_code": "staffCode",
            "staff_name": "staffName",
            "promotion_code": "promotionCode",
            "promotion_name": "promotionName",
        },
    },
}


def parse_curl_command(curl_str: str) -> dict[str, Any]:
    """Tự động phân tích lệnh bash cURL của Nazzy DMS hoặc NCC bất kỳ để lấy URL, Headers, Cookies và Query Params."""
    import re
    import urllib.parse

    result: dict[str, Any] = {
        "url": "",
        "headers": {},
        "cookies": "",
        "cookies_dict": {},
        "params": {},
    }
    cleaned = curl_str.replace("\\\r\n", " ").replace("\\\n", " ").replace("^\r\n", " ").replace("^\n", " ").strip()
    # Hỗ trợ Windows CMD cURL (copy as cURL (cmd) trên Edge/Chrome)
    if '^"' in cleaned or "^&" in cleaned or "^%" in cleaned:
        cleaned = (
            cleaned.replace('^"', '"')
            .replace("^&", "&")
            .replace("^%^", "%")
            .replace("^%", "%")
            .replace("^(", "(")
            .replace("^)", ")")
            .replace("^\\", "\\")
            .replace("^^", "^")
        )

    # 1. Trích xuất URL
    url_match = re.search(r"--url\s+['\"]([^'\"]+)['\"]", cleaned)
    if not url_match:
        url_match = re.search(r"curl\s+['\"]([^'\"]+)['\"]", cleaned)
    if not url_match:
        url_match = re.search(r"curl\s+([^\s]+)", cleaned)
    if url_match:
        full_url = url_match.group(1).strip()
        if "?" in full_url:
            base_url, query_str = full_url.split("?", 1)
            result["url"] = base_url
            parsed_params = urllib.parse.parse_qs(query_str)
            for k, v in parsed_params.items():
                result["params"][k] = v[0] if len(v) == 1 else v
        else:
            result["url"] = full_url

    # 1b. Trích xuất --data-raw / --data / -d (form-urlencoded, VD: AsiaFoods / Gấu Đỏ)
    data_match = re.search(r"(?:--data-raw|--data-urlencode|--data|-d)\s+['\"]([^'\"]*)['\"]", cleaned)
    if data_match:
        raw_body = data_match.group(1)
        result["data_raw"] = raw_body
        if "=" in raw_body and not raw_body.lstrip().startswith("{"):
            for k, v in urllib.parse.parse_qs(raw_body, keep_blank_values=True).items():
                result["params"][k] = v[0] if len(v) == 1 else v

    # 2. Trích xuất Headers: -H 'Key: Value'
    headers_matches = re.findall(r"-H\s+['\"]([^'\"]+)['\"]", cleaned)
    for h in headers_matches:
        if ":" in h:
            k, v = h.split(":", 1)
            clean_k = k.strip()
            clean_v = v.strip()
            result["headers"][clean_k] = clean_v
            if clean_k.lower() == "cookie":
                result["cookies"] = clean_v

    # 3. Trích xuất Cookies từ -b '...'
    cookie_match = re.search(r"-b\s+['\"]([^'\"]+)['\"]", cleaned)
    if cookie_match:
        result["cookies"] = cookie_match.group(1).strip()

    if result["cookies"]:
        for part in result["cookies"].split(";"):
            if "=" in part:
                ck, cv = part.strip().split("=", 1)
                result["cookies_dict"][ck.strip()] = cv.strip()

    return result


def _extract_value(row: dict[str, Any], configured_key: str | None, fallback_keys: tuple[str, ...] = ()) -> Any:
    if configured_key:
        ck = configured_key.strip()
        candidates = [ck, ck.lower(), ck.upper(), ck.capitalize(), ck[:1].upper() + ck[1:]]
        for candidate in candidates:
            if candidate in row and row[candidate] is not None and str(row[candidate]).strip() != "":
                return row[candidate]
        # Hỗ trợ nested key dạng "customer.code" hoặc "Branch.Name"
        if "." in ck:
            cursor: Any = row
            for part in ck.split("."):
                if isinstance(cursor, dict):
                    matched_k = next((k for k in cursor if k.lower() == part.lower()), None)
                    cursor = cursor[matched_k] if matched_k else None
                else:
                    cursor = None
                    break
            if cursor is not None and str(cursor).strip() != "":
                return cursor
        # Case-insensitive direct match
        ck_lower = ck.lower()
        for k, v in row.items():
            if k.lower() == ck_lower and v is not None and str(v).strip() != "":
                return v
    for key in fallback_keys:
        if key in row and row[key] is not None and str(row[key]).strip() != "":
            return row[key]
        key_lower = key.lower()
        for k, v in row.items():
            if k.lower() == key_lower and v is not None and str(v).strip() != "":
                return v
    return None


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).replace(",", "").replace("đ", "").replace("VND", "").strip()
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        return default


def _to_date(val: Any, fallback: date | None = None) -> date:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if val is not None:
        text = str(val).strip()
        # Hỗ trợ định dạng ASP.NET JSON Date: /Date(1763596800000)/ hoặc /Date(1763596800000+0700)/
        if text.startswith("/Date(") and text.endswith(")/"):
            import re
            m = re.search(r"-?\d+", text)
            if m:
                try:
                    ms = int(m.group(0))
                    return (datetime.utcfromtimestamp(ms / 1000.0) + timedelta(hours=7)).date()
                except (ValueError, OSError, OverflowError):
                    pass
        for fmt in (
            "%Y-%m-%d",
            "%d/%m/%Y",
            "%d-%m-%Y",
            "%Y/%m/%d",
            "%d/%m/%Y %H:%M:%S",
            "%d/%m/%Y %H:%M",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d %H:%M:%S",
            "%Y/%m/%d %H:%M:%S",
        ):
            try:
                return datetime.strptime(text[:19], fmt).date()
            except ValueError:
                continue
    return fallback or datetime.utcnow().date()


def fetch_vinamilk_orders(
    config: DistributorSupplierConfig,
    from_date: date,
    to_date: date,
    *,
    progress_cb: Any = None,
    valid_order_numbers_out: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Fetch Vinamilk DMS orders using its authenticated Excel-export flow."""
    from scripts.vinamilk_login import login_and_get_cookie

    def _report(msg: str, count: int = 0) -> None:
        if callable(progress_cb):
            try:
                progress_cb(msg, count)
            except Exception:
                pass

    endpoint = "https://vinamilk.dmsone.vn/sale-product/search-sale/export-excel"
    cookie = decrypt_supplier_secret(config.session_cookie)
    config.session_cookie = encrypt_supplier_secret(config.session_cookie)
    config.encrypted_secret = encrypt_supplier_secret(config.encrypted_secret)
    if not cookie:
        username = (config.username or "").strip()
        password = decrypt_supplier_secret(config.encrypted_secret)
        if not username or not password:
            raise RuntimeError(
                "Thiếu tài khoản hoặc mật khẩu Vinamilk DMS trong cấu hình nguồn. "
                "Vui lòng cập nhật thông tin đăng nhập rồi thử lại."
            )
        _report("Đang đăng nhập cổng Vinamilk DMS...")
        cookie = login_and_get_cookie(username, password)

    from_date_text = from_date.strftime("%d/%m/%Y")
    to_date_text = to_date.strftime("%d/%m/%Y")
    # Chỉ lấy đơn hàng ở trạng thái "Đã cập nhật" trên Vinamilk DMS (approved=1, approvedStep=3)
    req_cfg = getattr(config, "request_config", None)
    req_cfg = req_cfg if isinstance(req_cfg, dict) else {}
    approved = str(req_cfg.get("approved") or "1").strip() or "1"
    approved_step = str(req_cfg.get("approvedStep") or "3").strip() or "3"
    export_form = {
        "orderNumber": "",
        "refOrderNumber": "",
        "fromDate": from_date_text,
        "toDate": to_date_text,
        "deliveryDate": "",
        "customerCode": "",
        "customerName": "",
        "orderSource": "0",
        "priorityCode": "-1",
        "csvStatus": "",
        "xmlStatus": "",
        "saleStaff": "",
        "deliveryStaff": "",
        "orderType": "IN",
        "approved": approved,
        "approvedStep": approved_step,
        "reportCode": "1790085269000",
        "reportFormId": "",
    }
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": "https://vinamilk.dmsone.vn/sale-product/search-sale/info",
        "Origin": "https://vinamilk.dmsone.vn",
    }

    def relogin() -> str:
        username = (config.username or "").strip()
        password = decrypt_supplier_secret(config.encrypted_secret)
        if not username or not password:
            raise RuntimeError(
                "Phiên đăng nhập Vinamilk đã hết hạn; cấu hình chưa có đủ "
                "tài khoản/mật khẩu để đăng nhập lại."
            )
        _report("Phiên đăng nhập hết hạn, đang đăng nhập lại Vinamilk DMS...")
        refreshed_cookie = login_and_get_cookie(username, password)
        config.session_cookie = encrypt_supplier_secret(refreshed_cookie)
        return refreshed_cookie

    def parse_workbook(content: bytes) -> list[dict[str, Any]]:
        _report("Đang đọc & chuẩn hóa file Excel đơn hàng Vinamilk...")
        try:
            workbook = load_workbook(BytesIO(content), data_only=True)
        except Exception as exc:
            raise RuntimeError("Vinamilk trả về file Excel không hợp lệ.") from exc
        worksheet = workbook.active
        column_names = [cell.value for cell in worksheet[1]]
        rows: list[dict[str, Any]] = []
        for values in worksheet.iter_rows(min_row=2, values_only=True):
            row = dict(zip(column_names, values))
            if not row.get("Số đơn hàng"):
                continue
            rows.append(
                {
                    key: value.isoformat() if hasattr(value, "isoformat") else value
                    for key, value in row.items()
                }
            )
            if valid_order_numbers_out is not None:
                order_no = str(row.get("Số đơn hàng") or "").strip()
                if order_no and order_no != "None":
                    valid_order_numbers_out.add(order_no)
        return rows

    vinamilk_timeout = httpx.Timeout(connect=15.0, read=45.0, write=15.0, pool=15.0)
    with httpx.Client(timeout=vinamilk_timeout, headers=headers, follow_redirects=True) as client:
        max_attempts = 3
        for attempt in range(max_attempts):
            cookie_values = {
                part.split("=", 1)[0].strip(): part.split("=", 1)[1].strip()
                for part in cookie.split(";")
                if "=" in part and part.split("=", 1)[0].strip()
            }
            client.cookies.clear()
            client.cookies.update(cookie_values)
            _report(
                f"Đang yêu cầu Vinamilk DMS xuất đơn ({from_date_text} → {to_date_text})..."
                if attempt == 0
                else f"Đang thử xuất lại đơn Vinamilk ({from_date_text} → {to_date_text})..."
            )
            try:
                response = client.post(endpoint, data=export_form)
            except httpx.TimeoutException as exc:
                raise RuntimeError(
                    "Hết thời gian chờ phản hồi từ Vinamilk DMS khi xuất đơn hàng (timeout). "
                    "Vui lòng thử lại hoặc thu hẹp khoảng ngày."
                ) from exc
            except httpx.HTTPError as exc:
                raise RuntimeError(f"Lỗi kết nối mạng tới Vinamilk DMS: {exc}") from exc
            response_headers = getattr(response, "headers", {})
            content_type = response_headers.get("content-type", "").lower()
            needs_login = (
                response.status_code in (401, 403)
                or response_headers.get("requires_auth") == "1"
                or "text/html" in content_type
                or "/login" in str(getattr(response, "url", "")).lower()
            )
            if needs_login and attempt < max_attempts - 1:
                cookie = relogin()
                time.sleep(0.25 * (attempt + 1))
                continue
            if response.status_code != 200:
                raise RuntimeError(
                    f"Vinamilk DMS trả về HTTP {response.status_code} khi xuất đơn hàng."
                )
            if response.content.startswith(b"PK\x03\x04"):
                config.session_cookie = encrypt_supplier_secret(cookie)
                return parse_workbook(response.content)

            try:
                export_result = response.json()
            except ValueError as exc:
                if attempt < max_attempts - 1:
                    cookie = relogin()
                    time.sleep(0.25 * (attempt + 1))
                    continue
                response_text = getattr(response, "text", "")
                preview = " ".join(response_text[:160].split())
                raise RuntimeError(
                    "Vinamilk DMS không trả về JSON hoặc file Excel hợp lệ "
                    f"(Content-Type: {content_type or 'không xác định'}, "
                    f"preview: {preview or 'rỗng'}) sau {max_attempts} lần thử."
                ) from exc
            if not isinstance(export_result, dict):
                raise RuntimeError("Vinamilk DMS trả về cấu trúc phản hồi không hợp lệ.")
            if export_result.get("hasData") is False and not export_result.get("path"):
                config.session_cookie = encrypt_supplier_secret(cookie)
                return []
            file_path = export_result.get("path")
            if not file_path:
                raise RuntimeError("Vinamilk DMS không cung cấp đường dẫn tải file đơn hàng.")

            file_url = (
                file_path
                if str(file_path).startswith("http")
                else f"https://vinamilk.dmsone.vn{file_path}"
            )
            _report("Đang tải file Excel đơn hàng từ Vinamilk DMS...")
            try:
                download_response = client.get(file_url)
            except httpx.TimeoutException as exc:
                raise RuntimeError(
                    "Hết thời gian tải file Excel từ Vinamilk DMS (timeout)."
                ) from exc
            except httpx.HTTPError as exc:
                raise RuntimeError(f"Lỗi mạng khi tải file từ Vinamilk DMS: {exc}") from exc
            if download_response.status_code != 200:
                raise RuntimeError(
                    "Không thể tải file đơn hàng từ Vinamilk DMS "
                    f"(HTTP {download_response.status_code})."
                )
            config.session_cookie = encrypt_supplier_secret(cookie)
            return parse_workbook(download_response.content)

    raise RuntimeError("Không thể tạo phiên đăng nhập hợp lệ với Vinamilk DMS.")


def reconcile_unupdated_vinamilk_snapshots(
    db: Session,
    *,
    distributor_code: str | None,
    from_date: date,
    to_date: date,
    valid_remote_order_numbers: set[str],
    commit: bool = True,
) -> dict[str, Any]:
    """Đối soát các đơn Vinamilk trong khoảng ngày [from_date..to_date]:
    - Xóa các đơn Vinamilk gốc (is_synthetic=False) không còn nằm trong danh sách
      trạng thái "Đã cập nhật" (approved=1, approvedStep=3) trả về từ Vinamilk DMS.
    - Bảo vệ chứng từ: GIỮ LẠI nếu đơn đã nằm trong Yêu cầu xuất hàng (khác CANCELLED)
      hoặc Lệnh giao hàng DO đã xuất kho/giao hàng (khác DRAFT, CANCELLED).
    - Tự động xóa allocations liên quan và đồng bộ lại DO nháp.
    """
    from sqlalchemy import and_, delete as sa_delete, func as sa_func, or_
    from app.models.inventory import (
        DeliveryOrder,
        DeliveryOrderSource,
        DeliveryRequest,
        DeliveryRequestOrder,
    )
    from app.models.vinamilk_allocation import VinamilkOrderAllocation

    valid_upper = {s.strip().upper() for s in valid_remote_order_numbers if s and s.strip()}
    norm_dist = (distributor_code or "").strip().upper() or None

    vinamilk_source_filter = or_(
        sa_func.upper(VinamilkOrderSnapshot.sync_source) == "VINAMILK",
        and_(
            VinamilkOrderSnapshot.sync_source.is_(None),
            or_(
                VinamilkOrderSnapshot.processing_status.is_(None),
                sa_func.upper(VinamilkOrderSnapshot.processing_status) == "NCC:VINAMILK",
            ),
        ),
    )

    stmt = select(
        VinamilkOrderSnapshot.id,
        VinamilkOrderSnapshot.order_number,
    ).where(
        vinamilk_source_filter,
        VinamilkOrderSnapshot.is_synthetic.is_(False),
        VinamilkOrderSnapshot.order_created_date >= from_date,
        VinamilkOrderSnapshot.order_created_date <= to_date,
    )
    if norm_dist:
        stmt = stmt.where(
            or_(
                sa_func.upper(VinamilkOrderSnapshot.distributor_code) == norm_dist,
                VinamilkOrderSnapshot.performed_by == distributor_code,
                and_(
                    VinamilkOrderSnapshot.distributor_code.is_(None),
                    or_(
                        VinamilkOrderSnapshot.performed_by.is_(None),
                        VinamilkOrderSnapshot.performed_by == "Hệ thống",
                    ),
                ),
            )
        )

    missing_by_order: dict[str, list[int]] = {}
    for snap_id, ord_num in db.execute(stmt).all():
        key = (ord_num or "").strip().upper()
        # Không động vào đơn tự tạo / đơn tách / đơn gộp
        if key.startswith(("TC-", "TD-", "GD-")):
            continue
        if not key or key not in valid_upper:
            missing_by_order.setdefault(ord_num or "", []).append(snap_id)

    if not missing_by_order:
        return {"deleted_orders": 0, "deleted_lines": 0, "protected_orders": []}

    missing_order_nums_upper = {k.strip().upper() for k in missing_by_order.keys() if k and k.strip()}
    protected_upper: set[str] = set()
    if missing_order_nums_upper:
        do_stmt = (
            select(DeliveryOrderSource.order_number, DeliveryOrder.status)
            .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
            .where(sa_func.upper(DeliveryOrderSource.order_number).in_(missing_order_nums_upper))
        )
        for src_ord_num, do_status in db.execute(do_stmt).all():
            if (do_status or "").upper() not in ("DRAFT", "CANCELLED"):
                protected_upper.add((src_ord_num or "").strip().upper())

        dr_stmt = (
            select(DeliveryRequestOrder.order_number, DeliveryRequest.status)
            .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
            .where(sa_func.upper(DeliveryRequestOrder.order_number).in_(missing_order_nums_upper))
        )
        for req_ord_num, dr_status in db.execute(dr_stmt).all():
            if (dr_status or "").upper() != "CANCELLED":
                protected_upper.add((req_ord_num or "").strip().upper())

    ids_to_delete: list[int] = []
    deleted_order_nums: list[str] = []
    protected_orders: list[str] = []
    for ord_num, snap_ids in missing_by_order.items():
        if ord_num.strip().upper() in protected_upper:
            protected_orders.append(ord_num)
        else:
            ids_to_delete.extend(snap_ids)
            if ord_num:
                deleted_order_nums.append(ord_num)

    deleted_lines = 0
    if ids_to_delete:
        for start in range(0, len(ids_to_delete), 1000):
            chunk = ids_to_delete[start : start + 1000]
            db.execute(
                sa_delete(VinamilkOrderAllocation).where(
                    VinamilkOrderAllocation.snapshot_id.in_(chunk)
                )
            )
            res = db.execute(
                sa_delete(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.id.in_(chunk))
            )
            deleted_lines += res.rowcount or len(chunk)
        db.flush()
        if deleted_order_nums:
            try:
                from app.services.delivery_order_service import sync_draft_dos_from_snapshots

                sync_draft_dos_from_snapshots(
                    db,
                    sorted(set(deleted_order_nums)),
                    performed_by="Hệ thống",
                    commit=False,
                )
            except Exception:
                pass
        if commit:
            db.commit()

    return {
        "deleted_orders": len(set(deleted_order_nums)),
        "deleted_lines": deleted_lines,
        "protected_orders": sorted(set(protected_orders)),
    }


class DynamicFieldMapper:
    """Động cơ ánh xạ dữ liệu động từ cấu trúc bất kỳ của NCC sang Canonical Order Model."""

    @staticmethod
    def transform_rows_to_canonical(
        raw_rows: list[dict[str, Any]],
        supplier_code: str,
        field_mapping: dict[str, Any],
        distributor_code: str | None = None,
    ) -> list[CanonicalOrder]:
        orders_by_number: dict[str, CanonicalOrder] = {}

        for idx, row in enumerate(raw_rows, start=1):
            order_number = str(
                _extract_value(
                    row,
                    field_mapping.get("order_number"),
                    ("orderNumber", "Code", "so_don_hang", "orderNo", "DocNumber", "Số đơn hàng", "order_code"),
                )
                or f"{supplier_code}-ORD-{idx:04d}"
            ).strip()

            order_date = _to_date(
                _extract_value(
                    row,
                    field_mapping.get("order_date"),
                    ("orderDate", "BillsDate", "CreateDate", "ngay_dat", "DocDate", "Ngày đơn hàng", "created_at"),
                )
            )
            delivery_date = _to_date(
                _extract_value(
                    row,
                    field_mapping.get("delivery_date"),
                    ("deliveryDate", "ngay_giao", "ShipDate", "Ngày giao hàng"),
                ),
                fallback=order_date,
            )
            is_kiotviet_source = (supplier_code or "").strip().upper() == "KIOTVIET"
            extracted_customer_code = _extract_value(
                row,
                field_mapping.get("customer_code"),
                ("customerCode", "ma_khach_hang", "outletCode", "CustID", "Mã KH"),
            )
            if extracted_customer_code is not None and str(extracted_customer_code).strip() != "":
                raw_customer_code = str(extracted_customer_code).strip()
            else:
                raw_customer_code = "" if is_kiotviet_source else f"KH-{supplier_code}-001"
            customer_code = normalize_vinamilk_customer_code(raw_customer_code, supplier_code)
            extracted_customer_name = _extract_value(
                row,
                field_mapping.get("customer_name"),
                ("customerName", "ten_khach_hang", "outletName", "CustName", "Tên KH"),
            )
            if extracted_customer_name is not None and str(extracted_customer_name).strip() != "":
                customer_name = str(extracted_customer_name).strip()
            else:
                customer_name = "Khách lẻ" if is_kiotviet_source else "Khách hàng đại lý"
            customer_tax_code = str(
                _extract_value(
                    row,
                    field_mapping.get("customer_tax_code"),
                    ("taxCode", "mst_khach", "buyerTaxCode", "TaxRegNo", "Mã số thuế", "MST"),
                )
                or ""
            ).strip() or None
            customer_address = str(
                _extract_value(
                    row,
                    field_mapping.get("customer_address"),
                    ("address", "dia_chi_giao", "outletAddress", "ShipToAddress", "Địa chỉ"),
                )
                or ""
            ).strip() or None
            staff_code = str(
                _extract_value(
                    row,
                    field_mapping.get("staff_code"),
                    ("staffCode", "ma_nvbh", "salesRepId", "SalerCode", "Mã NVBH"),
                )
                or ""
            ).strip() or None
            staff_name = str(
                _extract_value(
                    row,
                    field_mapping.get("staff_name"),
                    ("staffName", "ten_nvbh", "salesRepName", "SalerName", "Tên NVBH"),
                )
                or ""
            ).strip() or None

            supplier_name = str(
                _extract_value(
                    row,
                    field_mapping.get("supplier_name"),
                    ("supplierName", "ten_nha_cung_cap", "supplier", "Nhà cung cấp", "NCC"),
                )
                or supplier_code
            ).strip()

            product_code = str(
                _extract_value(
                    row,
                    field_mapping.get("product_code"),
                    ("productCode", "ma_sku", "materialCode", "ItemCode", "Mã sản phẩm", "SKU"),
                )
                or f"SKU-{idx:03d}"
            ).strip()
            product_name = str(
                _extract_value(
                    row,
                    field_mapping.get("product_name"),
                    (
                        "productName",
                        "ten_hang_hoa",
                        "materialDescription",
                        "ItemName",
                        "Tên sản phẩm",
                        "Sản phẩm",
                        "product",
                        "itemName",
                        "product_name",
                        "Tên hàng hóa",
                        "Tên hàng",
                    ),
                )
                or f"Sản phẩm {product_code}"
            ).strip()
            raw_unit = _extract_value(
                row,
                field_mapping.get("unit"),
                ("unit", "don_vi_tinh", "uom", "Unit", "ĐVT"),
            )
            is_discount_only_line = (
                product_code.upper() == "CHIETKHAU"
                or product_name.casefold() in ("chiết khấu", "chiet khau")
            )
            unit = str(raw_unit).strip() if raw_unit is not None and str(raw_unit).strip() else ("" if is_discount_only_line else "Thùng")
            quantity = _to_float(
                _extract_value(
                    row,
                    field_mapping.get("quantity"),
                    ("quantity", "Amount", "so_luong_ban", "billedQty", "OrderQty", "Số lượng"),
                ),
                0.0,
            )
            promo_quantity = _to_float(
                _extract_value(
                    row,
                    field_mapping.get("promo_quantity"),
                    ("promoQuantity", "so_luong_tang", "freeGoodsQty", "BonusQty", "Số lượng KM"),
                ),
                0.0,
            )
            unit_price = _to_float(
                _extract_value(
                    row,
                    field_mapping.get("unit_price"),
                    ("unitPrice", "PriceNow", "don_gia_chua_vat", "basePrice", "UnitPrice", "Giá bán", "Đơn giá"),
                ),
                0.0,
            )
            discount_amount = _to_float(
                _extract_value(
                    row,
                    field_mapping.get("discount_amount"),
                    ("discountAmount", "chiet_khau_dong", "tradeDiscount", "DiscAmt", "Số tiền CK"),
                ),
                0.0,
            )
            vat_rate = _to_float(
                _extract_value(
                    row,
                    field_mapping.get("vat_rate"),
                    ("vatRate", "thue_gtgt", "vatPercent", "TaxRate", "Thuế suất"),
                ),
                8.0,
            )
            raw_line_total = _to_float(
                _extract_value(
                    row,
                    field_mapping.get("line_total"),
                    ("lineTotal", "tong_tien_dong", "netAmount", "TotalLineAmt", "Thành tiền", "Giá trị"),
                ),
                0.0,
            )
            line_total = raw_line_total if raw_line_total > 0 else max(0.0, quantity * unit_price - discount_amount)
            if unit_price <= 0 and quantity > 0 and line_total > 0:
                unit_price = round((line_total + discount_amount) / quantity, 2)
            order_discount = _to_float(
                _extract_value(
                    row,
                    field_mapping.get("order_discount"),
                    ("orderDiscount", "DiscountPromotion", "Chiết khấu đơn hàng"),
                ),
                0.0,
            )
            promotion_code = str(
                _extract_value(
                    row,
                    field_mapping.get("promotion_code"),
                    ("PromotionCode", "ProgramCode", "promotionCode", "Mã CTKM"),
                )
                or ""
            ).strip() or None
            promotion_name = str(
                _extract_value(
                    row,
                    field_mapping.get("promotion_name"),
                    ("PromotionName", "ProgramName", "promotionName", "Tên CTKM", "Tên Chương trình"),
                )
                or ""
            ).strip() or None

            if order_number not in orders_by_number:
                orders_by_number[order_number] = CanonicalOrder(
                    supplier_code=supplier_code.upper(),
                    supplier_name=supplier_name,
                    distributor_code=distributor_code,
                    order_number=order_number,
                    order_date=order_date,
                    delivery_date=delivery_date,
                    customer_code=customer_code,
                    customer_name=customer_name,
                    customer_tax_code=customer_tax_code,
                    customer_address=customer_address,
                    staff_code=staff_code,
                    staff_name=staff_name,
                    order_discount=order_discount,
                    items=[],
                )

            orders_by_number[order_number].items.append(
                CanonicalOrderItem(
                    product_code=product_code,
                    product_name=product_name,
                    unit=unit,
                    quantity=quantity,
                    promo_quantity=promo_quantity,
                    unit_price=unit_price,
                    discount_amount=discount_amount,
                    vat_rate=vat_rate,
                    line_total=line_total,
                    promotion_code=promotion_code,
                    promotion_name=promotion_name,
                )
            )

        return list(orders_by_number.values())


def persist_canonical_orders_to_snapshots(
    db: Session,
    canonical_orders: list[CanonicalOrder],
    distributor_code: str | None = None,
    return_stats: bool = False,
    progress_cb: Any = None,
) -> int | dict[str, Any]:
    """Lưu danh sách CanonicalOrder vào bảng VinamilkOrderSnapshot với cấu trúc chuẩn hóa
    để toàn bộ màn hình Đơn Hàng DMS, Tách/Gộp đơn và Xuất Hóa Đơn hoạt động đồng nhất.

    Tối ưu batch-prefetch theo remote_key (chunk 1000) để 5.000+ dòng chỉ mất ~1-2 giây
    thay vì N+1 SELECT từng dòng.
    """
    saved_rows = 0
    new_orders: set[str] = set()
    updated_orders: set[str] = set()
    new_lines = 0
    updated_lines = 0
    unchanged_lines = 0
    now_utc = datetime.utcnow()

    # Bước 1: Chuẩn bị toàn bộ dòng trong RAM (tránh lặp trùng remote_key trong cùng batch)
    prepared: dict[str, tuple[CanonicalOrder, CanonicalOrderItem, dict[str, Any]]] = {}
    valid_keys_by_order: dict[tuple[str, str], set[str]] = {}
    for order in canonical_orders:
        order_date_str = order.order_date.strftime("%d/%m/%Y")
        delivery_date_str = (order.delivery_date or order.order_date).strftime("%d/%m/%Y")
        order_proc_status = f"NCC:{order.supplier_code}"
        order_key_bucket = valid_keys_by_order.setdefault((order.order_number, order_proc_status), set())
        for line_idx, item in enumerate(order.items, start=1):
            key_seed = f"{distributor_code or 'DEFAULT'}|{order.supplier_code}|{order.order_number}|{item.product_code}|{line_idx}"
            remote_key = hashlib.sha1(key_seed.encode("utf-8")).hexdigest()
            order_key_bucket.add(remote_key)

            subtotal_val = round(item.quantity * item.unit_price)
            net_val = round(item.line_total if item.line_total > 0 else max(0.0, subtotal_val - item.discount_amount))

            normalized_payload: dict[str, Any] = {
                "Số đơn hàng": order.order_number,
                "Ngày tạo": order_date_str,
                "Ngày đơn hàng": order_date_str,
                "orderDate": order_date_str,
                "Ngày giao": delivery_date_str,
                "Ngày giao hàng": delivery_date_str,
                "deliveryDate": delivery_date_str,
                "Mã NPP": distributor_code or "",
                "Mã KH": order.customer_code,
                "Tên KH": order.customer_name,
                "Mã số thuế": order.customer_tax_code or "",
                "Địa chỉ": order.customer_address or "",
                "Mã sản phẩm": item.product_code,
                "Tên sản phẩm": item.product_name,
                "ĐVT": item.unit,
                "Số lượng": item.quantity,
                "Số lượng KM": item.promo_quantity,
                "Mã CTKM": item.promotion_code or "",
                "Tên CTKM": item.promotion_name or "",
                "Giá bán": item.unit_price,
                "Giá trị": subtotal_val,
                "Số tiền CK": item.discount_amount,
                "Chiết khấu đơn hàng": order.order_discount,
                "Thành tiền": net_val,
                "Thuế suất": item.vat_rate,
                "Mã NVBH": order.staff_code or "",
                "Tên NVBH": order.staff_name or "",
                "Trạng thái": order.status,
                "Nhà cung cấp": order.supplier_name or order.supplier_code,
                "Nguồn đồng bộ": order.supplier_code,
            }
            prepared[remote_key] = (order, item, normalized_payload)

    # Bước 2: Batch-prefetch toàn bộ bản ghi đã có trong DB theo từng lô 1000 khóa
    existing_by_key: dict[str, VinamilkOrderSnapshot] = {}
    all_keys = list(prepared.keys())
    chunk_size = 1000
    for start in range(0, len(all_keys), chunk_size):
        chunk = all_keys[start : start + chunk_size]
        rows = db.scalars(
            select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.remote_key.in_(chunk))
        ).all()
        for row in rows:
            existing_by_key[row.remote_key] = row

    # Bước 3: Đối soát trong RAM & gom danh sách insert mới
    to_insert: list[VinamilkOrderSnapshot] = []
    for remote_key, (order, item, normalized_payload) in prepared.items():
        existing = existing_by_key.get(remote_key)
        new_delivery = order.delivery_date or order.order_date
        if existing is None:
            to_insert.append(
                VinamilkOrderSnapshot(
                    remote_key=remote_key,
                    order_number=order.order_number,
                    original_order_number=order.order_number,
                    customer_code=order.customer_code,
                    customer_name=order.customer_name,
                    product_code=item.product_code,
                    product_name=item.product_name,
                    status=order.status,
                    processing_status=f"NCC:{order.supplier_code}",
                    performed_by=distributor_code,
                    distributor_code=(distributor_code or "").strip().upper() or None,
                    sync_source=(order.supplier_code or "").strip().upper() or None,
                    is_synthetic=False,
                    warehouse_updated=True,
                    returned=False,
                    order_created_date=order.order_date,
                    delivery_date=new_delivery,
                    synced_from=order.order_date,
                    synced_to=order.order_date,
                    synced_at=now_utc,
                    raw_payload=normalized_payload,
                )
            )
            new_orders.add(order.order_number)
            new_lines += 1
            saved_rows += 1
        else:
            old_payload = existing.raw_payload if isinstance(existing.raw_payload, dict) else {}
            changed = (
                (existing.customer_code or "") != (order.customer_code or "")
                or (existing.customer_name or "") != (order.customer_name or "")
                or (existing.product_code or "") != (item.product_code or "")
                or (existing.product_name or "") != (item.product_name or "")
                or (existing.status or "") != (order.status or "")
                or existing.order_created_date != order.order_date
                or existing.delivery_date != new_delivery
                or old_payload != normalized_payload
            )
            if changed:
                existing.customer_code = order.customer_code
                existing.customer_name = order.customer_name
                existing.product_code = item.product_code
                existing.product_name = item.product_name
                existing.status = order.status
                existing.order_created_date = order.order_date
                existing.delivery_date = new_delivery
                existing.processing_status = f"NCC:{order.supplier_code}"
                existing.performed_by = distributor_code
                existing.distributor_code = (distributor_code or "").strip().upper() or None
                existing.sync_source = (order.supplier_code or "").strip().upper() or None
                existing.synced_at = now_utc
                existing.raw_payload = normalized_payload
                if order.order_number not in new_orders:
                    updated_orders.add(order.order_number)
                updated_lines += 1
                saved_rows += 1
            else:
                unchanged_lines += 1

    if to_insert:
        db.add_all(to_insert)

    # Bước 3b: Dọn các dòng cũ dư thừa của các đơn vừa đồng bộ lại (tránh trùng dòng khi thay đổi cấu trúc/thứ tự dòng/remote_key)
    deleted_stale_lines = 0
    if valid_keys_by_order:
        from sqlalchemy import delete as sa_delete, or_

        valid_keys_by_order_num: dict[str, set[str]] = {}
        for (ord_num, _proc), rkeys in valid_keys_by_order.items():
            valid_keys_by_order_num.setdefault(ord_num, set()).update(rkeys)

        synced_order_numbers = sorted(valid_keys_by_order_num.keys())
        norm_dist = (distributor_code or "").strip().upper() or None
        stale_ids: list[int] = []
        for start in range(0, len(synced_order_numbers), 500):
            ord_chunk = synced_order_numbers[start : start + 500]
            stmt = select(
                VinamilkOrderSnapshot.id,
                VinamilkOrderSnapshot.order_number,
                VinamilkOrderSnapshot.remote_key,
            ).where(
                VinamilkOrderSnapshot.order_number.in_(ord_chunk),
                VinamilkOrderSnapshot.is_synthetic.is_(False),
            )
            if norm_dist:
                stmt = stmt.where(
                    or_(
                        VinamilkOrderSnapshot.distributor_code == norm_dist,
                        VinamilkOrderSnapshot.performed_by == distributor_code,
                        (
                            VinamilkOrderSnapshot.distributor_code.is_(None)
                            & VinamilkOrderSnapshot.performed_by.is_(None)
                        ),
                    )
                )
            for snap_id, snap_ord_num, snap_rkey in db.execute(stmt).all():
                expected_keys = valid_keys_by_order_num.get(snap_ord_num)
                if expected_keys is not None and snap_rkey not in expected_keys:
                    stale_ids.append(snap_id)
        if stale_ids:
            for start in range(0, len(stale_ids), 1000):
                id_chunk = stale_ids[start : start + 1000]
                res_del = db.execute(
                    sa_delete(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.id.in_(id_chunk))
                )
                deleted_stale_lines += res_del.rowcount or len(id_chunk)

        # Dọn dẹp các đơn Gấu Đỏ cũ đã lỡ đồng bộ sai (mã đơn không bắt đầu bằng IN, VD: V126...)
        gaudo_proc_statuses = {
            f"NCC:{(o.supplier_code or '').strip().upper()}"
            for o in canonical_orders
            if (o.supplier_code or "").strip().upper() in ("GAUDO", "GAU_DO", "ASIAFOODS")
        }
        if gaudo_proc_statuses:
            from sqlalchemy import func as sa_func

            invalid_gaudo_stmt = select(VinamilkOrderSnapshot.id).where(
                sa_func.upper(VinamilkOrderSnapshot.processing_status).in_(gaudo_proc_statuses),
                VinamilkOrderSnapshot.is_synthetic.is_(False),
                ~sa_func.upper(sa_func.coalesce(VinamilkOrderSnapshot.order_number, "")).like("IN%"),
            )
            if norm_dist:
                invalid_gaudo_stmt = invalid_gaudo_stmt.where(
                    or_(
                        VinamilkOrderSnapshot.distributor_code == norm_dist,
                        VinamilkOrderSnapshot.performed_by == distributor_code,
                        (
                            VinamilkOrderSnapshot.distributor_code.is_(None)
                            & VinamilkOrderSnapshot.performed_by.is_(None)
                        ),
                    )
                )
            invalid_gaudo_ids = [row[0] for row in db.execute(invalid_gaudo_stmt).all()]
            for start in range(0, len(invalid_gaudo_ids), 1000):
                id_chunk = invalid_gaudo_ids[start : start + 1000]
                res_del = db.execute(
                    sa_delete(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.id.in_(id_chunk))
                )
                deleted_stale_lines += res_del.rowcount or len(id_chunk)

    if new_lines > 0 or updated_lines > 0 or deleted_stale_lines > 0:
        db.flush()
        db.commit()
        try:
            from app.services.delivery_order_service import (
                auto_create_dos_for_orders,
                sync_draft_dos_from_snapshots,
            )
            if updated_orders:
                if callable(progress_cb):
                    progress_cb(f"Đang cập nhật {len(updated_orders)} phiếu giao hàng nháp...")
                sync_draft_dos_from_snapshots(
                    db,
                    sorted(updated_orders),
                    performed_by="Hệ thống",
                    commit=True,
                )
            if new_orders:
                if callable(progress_cb):
                    progress_cb(f"Đang khởi tạo phiếu giao hàng cho {len(new_orders)} đơn mới...")
                auto_create_dos_for_orders(
                    db,
                    sorted(new_orders),
                    only_recent_days=2,
                    performed_by="Hệ thống",
                    commit=True,
                )
        except Exception as post_err:
            import logging
            logging.getLogger(__name__).warning("Post-sync DO update failed: %s", post_err)
            db.rollback()

    if return_stats:
        return {
            "saved_rows": saved_rows,
            "new_orders": len(new_orders),
            "updated_orders": len(updated_orders),
            "new_lines": new_lines,
            "updated_lines": updated_lines,
            "unchanged_lines": unchanged_lines,
        }
    return saved_rows


class BaseSupplierConnector(ABC):
    """Giao diện chuẩn (Adapter Interface) cho mọi nguồn dữ liệu Nhà cung cấp."""

    @abstractmethod
    def fetch_raw_orders(
        self,
        config: DistributorSupplierConfig,
        from_date: date,
        to_date: date,
    ) -> list[dict[str, Any]]:
        pass


def kiotviet_login_session(retailer: str, username: str, password: str) -> tuple[str, str | None]:
    """Tự động đăng nhập KiotViet Web bằng username và password (gói Chuyên nghiệp không cần Open API).
    Trả về (Cookie header, Bearer token nếu máy chủ cung cấp)."""
    clean_retailer = retailer.strip().lower()
    clean_user = username.strip()
    headers = {
        "Retailer": clean_retailer,
        "Origin": f"https://{clean_retailer}.kiotviet.vn",
        "Referer": f"https://{clean_retailer}.kiotviet.vn/",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Content-Type": "application/json",
    }
    payloads = [
        {"model": {"UserName": clean_user, "Password": password, "RememberMe": True}},
        {"UserName": clean_user, "Password": password, "RememberMe": True},
    ]
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        # Khởi tạo phiên
        check_resp = client.get("https://api-man1.kiotviet.vn/api/account/checklogin?key=", headers=headers)
        check_data: dict[str, Any] = {}
        if check_resp.status_code == 200:
            try:
                parsed_check = check_resp.json()
                if isinstance(parsed_check, dict):
                    check_data = parsed_check
            except Exception:
                pass
        if check_data:
            model = check_data.get("model")
            model = model if isinstance(model, dict) else {}
            if check_data.get("ShowCaptcha") or model.get("ShowCaptcha"):
                raise RuntimeError(
                    "KiotViet yêu cầu Captcha. Phiên HTTP tự động hiện chưa hỗ trợ xác thực Captcha; "
                    "hãy sử dụng Cookie phiên được lấy từ trình duyệt đã đăng nhập."
                )

        data: dict[str, Any] = {}
        last_error = ""
        for payload in payloads:
            resp = client.post(
                "https://api-man1.kiotviet.vn/api/account/login",
                json=payload,
                headers=headers,
            )
            if resp.status_code != 200:
                last_error = f"HTTP {resp.status_code}: {resp.text[:300]}"
                continue
            try:
                parsed = resp.json()
            except Exception:
                last_error = "Máy chủ không trả JSON đăng nhập."
                continue
            if isinstance(parsed, dict):
                data = parsed
                challenge_keys = (
                    "otpRequired",
                    "OtpRequired",
                    "requireOtp",
                    "RequireOtp",
                    "twoFactorRequired",
                    "TwoFactorRequired",
                    "verificationRequired",
                    "VerificationRequired",
                    "showOtp",
                    "ShowOtp",
                )
                challenge = next((key for key in challenge_keys if data.get(key) is True), None)
                model = data.get("model")
                model = model if isinstance(model, dict) else {}
                if (
                    challenge
                    or data.get("isOTPVerifcationRequired") is True
                    or data.get("isForce2FAFlow") is True
                    or model.get("isOTPVerifcationRequired") is True
                    or model.get("isForce2FAFlow") is True
                ):
                    raise RuntimeError(
                        "KiotViet yêu cầu OTP/2FA và không cấp Bearer token cho phiên đăng nhập HTTP mới. "
                        "Hãy cấu hình Bearer token của phiên web đã đăng nhập."
                    )
                if model.get("ShowCaptcha") or model.get("showCaptcha"):
                    raise RuntimeError(
                        "KiotViet yêu cầu Captcha. Hãy dùng Cookie phiên hợp lệ hoặc đăng nhập bằng trình duyệt."
                    )
                if not data.get("error"):
                    nested = data.get("Data") or data.get("data")
                    if isinstance(nested, dict):
                        data = {**nested, **data}
                    break
                last_error = str(data.get("error"))

        if not data or data.get("error"):
            raise RuntimeError(f"KiotViet từ chối đăng nhập: {last_error or 'Thông tin không hợp lệ'}")

        cookies = [f"{k}={v}" for k, v in client.cookies.items() if v]
        token = ""
        for key in ("Token", "token", "AccessToken", "accessToken", "BearerToken", "bearerToken"):
            value = data.get(key)
            if value:
                token = str(value).strip()
                break
        if not cookies and not token:
            raise RuntimeError("Đăng nhập KiotViet thành công nhưng không lấy được cookie hoặc token phiên.")

        return "; ".join(cookies), token or None


def kiotviet_login_and_get_cookie(retailer: str, username: str, password: str) -> str:
    cookie, _ = kiotviet_login_session(retailer, username, password)
    return cookie


def nazzy_login_and_get_cookie(
    distributor_code: str,
    username: str,
    password: str,
    base_url: str = "http://dms21.nazzy.vn",
) -> str:
    """Tự động đăng nhập vào web Nazzy DMS (http://dms21.nazzy.vn) bằng HTTP thuần.
    Sử dụng Mã Doanh Nghiệp (txtDistributor), Mã Nhân Viên (txtCode) và Mật Khẩu (txtPassword).
    Trả về chuỗi Cookie phiên chứa ASP.NET_SessionId, ses_adminId, ses_disId..."""
    import re
    clean_base = base_url.rstrip("/").split("/handler")[0].split("/Pages")[0]
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    with httpx.Client(verify=False, timeout=20.0, follow_redirects=False) as client:
        # 1. GET trang chủ để lấy ASP.NET ViewState & Session Cookie ban đầu
        r_get = client.get(f"{clean_base}/", headers=headers)
        if r_get.status_code not in (200, 302):
            raise RuntimeError(f"Không thể kết nối tới máy chủ Nazzy DMS ({clean_base}): HTTP {r_get.status_code}")

        html = r_get.text
        vs_m = re.search(r'id="__VIEWSTATE"\s+value="([^"]+)"', html)
        vsg_m = re.search(r'id="__VIEWSTATEGENERATOR"\s+value="([^"]+)"', html)
        ev_m = re.search(r'id="__EVENTVALIDATION"\s+value="([^"]+)"', html)

        viewstate = vs_m.group(1) if vs_m else ""
        viewstategen = vsg_m.group(1) if vsg_m else "C2EE9ABB"
        eventval = ev_m.group(1) if ev_m else ""

        # 2. POST form đăng nhập
        payload = {
            "__VIEWSTATE": viewstate,
            "__VIEWSTATEGENERATOR": viewstategen,
            "__EVENTVALIDATION": eventval,
            "txtDistributor": distributor_code.strip(),
            "txtCode": username.strip(),
            "txtPassword": password.strip(),
            "btnLogin": "Đăng nhập",
        }
        post_headers = {
            **headers,
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": f"{clean_base}/",
            "Origin": clean_base,
        }
        r_post = client.post(f"{clean_base}/", data=payload, headers=post_headers)

        cookies = [f"{k}={v}" for k, v in client.cookies.items() if v]

        has_auth_cookie = any("ses_adminId" in c or "ses_disId" in c or "ses_adminName" in c for c in cookies)
        if r_post.status_code in (302, 301) or has_auth_cookie:
            return "; ".join(cookies)

        err_msg = ""
        msg_m = re.search(r'<span[^>]+id="[^"]*lbMessage[^"]*"[^>]*>(?:<font[^>]*>)?([^<]+)', r_post.text, re.IGNORECASE)
        if msg_m:
            err_msg = msg_m.group(1).strip()
        raise RuntimeError(err_msg or "Nazzy DMS từ chối đăng nhập. Vui lòng kiểm tra lại Mã DN, Mã NV và Mật khẩu.")


def fetch_nazzy_orders(
    config: DistributorSupplierConfig,
    from_date: date,
    to_date: date,
    *,
    strict: bool = False,
    progress_cb: Any = None,
    skip_existing_order_numbers: set[str] | None = None,
    existing_order_fingerprints: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Tự động đồng bộ đơn hàng từ DMS Nazzy (http://dms21.nazzy.vn) của NPP Mai Gold.
    Hỗ trợ tự động đăng nhập HTTP bằng Mã DN + Mã NV + Mật khẩu, phân trang, đa luồng
    dùng chung Keep-Alive pool, và báo tiến trình chi tiết theo thời gian thực."""
    def _report(stage: str, count: int = 0) -> None:
        if callable(progress_cb):
            try:
                progress_cb(stage, count)
            except Exception:
                pass

    raw_url = config.api_endpoint_url or "http://dms21.nazzy.vn/handler/BillsHandler.ashx"
    base_url = raw_url.split("?")[0].strip()

    req_cfg = config.request_config or {}
    dist_code = str(req_cfg.get("distributor_code") or req_cfg.get("distributorCode") or "").strip()
    clean_user = (config.username or "").strip()
    if "/" in clean_user:
        parts = clean_user.split("/", 1)
        if not dist_code:
            dist_code = parts[0].strip()
        clean_user = parts[1].strip()

    secret = decrypt_supplier_secret(config.encrypted_secret)
    cookie_str = decrypt_supplier_secret(config.session_cookie)
    config.encrypted_secret = encrypt_supplier_secret(secret)
    config.session_cookie = encrypt_supplier_secret(cookie_str)

    # Tự động đăng nhập qua HTTP nếu chưa có Cookie hoặc người dùng cập nhật mật khẩu mới
    if dist_code and clean_user and secret:
        _report("Đang đăng nhập máy chủ Nazzy DMS...", 0)
        try:
            new_cookie = nazzy_login_and_get_cookie(dist_code, clean_user, secret, base_url)
            cookie_str = new_cookie
            config.session_cookie = encrypt_supplier_secret(new_cookie)
        except Exception as login_exc:
            if not cookie_str and strict:
                raise RuntimeError(f"Đăng nhập Nazzy DMS thất bại: {login_exc}") from login_exc

    headers: dict[str, str] = {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Accept-Language": "en-US,en;q=0.9,vi;q=0.8",
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "Content-Type": "application/json;charset=utf-8",
        "Pragma": "no-cache",
        "Referer": "http://dms21.nazzy.vn/Pages/Bills/OrderV2.aspx",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36"
        ),
        "X-Requested-With": "XMLHttpRequest",
    }
    cookies: dict[str, str] = {}
    if cookie_str:
        for part in cookie_str.split(";"):
            if "=" in part:
                ck, cv = part.strip().split("=", 1)
                cookies[ck.strip()] = cv.strip()

    req_cfg = config.request_config or {}
    group_id = str(
        req_cfg.get("groupId")
        or req_cfg.get("group_id")
        or "1124|1064|1058|1059|1061|1062|1063|1060|-1"
    )
    type_val = req_cfg.get("type", 4)
    status_val = req_cfg.get("status", 2)
    # Nazzy SQL Server xử lý nặng theo pageSize -> mặc định 100 đơn/trang (tự hạ về 50 nếu timeout)
    raw_ps = int(req_cfg.get("pageSize") or 100)
    page_size = min(150, max(50, raw_ps if raw_ps != 50 else 100))

    from_str = from_date.strftime("%Y/%m/%d")
    to_str = to_date.strftime("%Y/%m/%d")

    all_order_summaries: list[dict[str, Any]] = []
    seen_summary_ids: set[str] = set()

    http_limits = httpx.Limits(max_connections=8, max_keepalive_connections=8)
    list_timeout = httpx.Timeout(45.0, connect=10.0)
    detail_timeout = httpx.Timeout(25.0, connect=10.0)

    with httpx.Client(
        verify=False,
        timeout=list_timeout,
        limits=http_limits,
        follow_redirects=True,
    ) as client:
        class _NazzySessionExpiredError(RuntimeError):
            pass

        def _is_login_html(resp_obj: Any) -> bool:
            text_val = getattr(resp_obj, "text", None)
            if not isinstance(text_val, str):
                return False
            sample = text_val[:2000].lower()
            return ("<html" in sample or "<!doctype" in sample) and (
                "txtpassword" in sample or "btnlogin" in sample or "__viewstate" in sample
            )

        def _fetch_list_page(page_num: int, ps: int) -> tuple[int, list[dict[str, Any]]]:
            params = {
                "t": "GetBillsOrderGetListV5",
                "type": str(type_val),
                "code": "",
                "note": "",
                "typePayment": "-1",
                "groupId": group_id,
                "customer": "",
                "productId": "-1",
                "depotId": str(req_cfg.get("depotId", -1)),
                "dicDepot": str(req_cfg.get("dicDepot", -1)),
                "saleId": str(req_cfg.get("saleId", -1)),
                "status": str(status_val),
                "fromDate": from_str,
                "toDate": to_str,
                "currentPage": str(page_num),
                "pageSize": str(ps),
                "orderBy": "1",
                "_": str(int(datetime.utcnow().timestamp() * 1000)),
            }
            resp = client.get(base_url, params=params, headers=headers, cookies=cookies)
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code} khi lấy danh sách đơn Nazzy trang {page_num}.")
            if _is_login_html(resp):
                raise _NazzySessionExpiredError(
                    "Phiên đăng nhập Nazzy DMS đã hết hạn. Vui lòng kiểm tra Mã DN / Mã NV / Mật khẩu hoặc cập nhật Cookie mới."
                )
            try:
                data = resp.json()
            except Exception as json_exc:
                raise _NazzySessionExpiredError(
                    "Nazzy DMS trả về dữ liệu không phải JSON (có thể phiên đăng nhập đã hết hạn)."
                ) from json_exc
            if not isinstance(data, dict):
                raise RuntimeError("Dữ liệu trả về từ Nazzy không đúng định dạng.")
            items_block = data.get("Items")
            if not isinstance(items_block, dict):
                if data.get("IsLogin") is False or data.get("Status") in (-1, 401):
                    raise _NazzySessionExpiredError(
                        str(data.get("Message") or "Phiên đăng nhập Nazzy DMS đã hết hạn.")
                    )
                raise RuntimeError("Dữ liệu trả về từ Nazzy không có danh sách đơn hàng hợp lệ.")
            return int(items_block.get("TotalRecord") or 0), (items_block.get("Items") or [])

        # Tải danh sách tuần tự từng trang (tránh ASP.NET Session Lock trên IIS gây timeout khi gọi song song)
        total_records = 0
        current_page = 1
        relogged_once = False
        while True:
            _report(
                f"Đang tải danh sách đơn Nazzy trang {current_page} ({page_size} đơn/trang)...",
                len(all_order_summaries),
            )
            page_items: list[dict[str, Any]] = []
            try:
                page_total, page_items = _fetch_list_page(current_page, page_size)
                if page_total > 0:
                    total_records = page_total
            except _NazzySessionExpiredError as sess_exc:
                if not relogged_once and dist_code and clean_user and secret:
                    relogged_once = True
                    _report("Phiên Nazzy hết hạn — đang tự động đăng nhập lại...", len(all_order_summaries))
                    new_cookie = nazzy_login_and_get_cookie(dist_code, clean_user, secret, base_url)
                    config.session_cookie = encrypt_supplier_secret(new_cookie)
                    cookies.clear()
                    for part in new_cookie.split(";"):
                        if "=" in part:
                            ck, cv = part.strip().split("=", 1)
                            cookies[ck.strip()] = cv.strip()
                    continue
                if strict:
                    raise RuntimeError(str(sess_exc)) from sess_exc
                break
            except httpx.TimeoutException as exc:
                if page_size > 50:
                    page_size = 50
                    current_page = max(1, (len(all_order_summaries) // page_size) + 1)
                    _report(
                        f"Máy chủ Nazzy phản hồi chậm — tự động hạ xuống 50 đơn/trang (trang {current_page})...",
                        len(all_order_summaries),
                    )
                    continue
                if strict and not all_order_summaries:
                    raise RuntimeError(f"Không thể lấy danh sách đơn Nazzy: {exc}") from exc
                _report(f"Trang {current_page} Nazzy bị quá thời gian — dừng tải danh sách với {len(all_order_summaries)} đơn đã lấy.", len(all_order_summaries))
                break
            except Exception as exc:
                if strict and not all_order_summaries:
                    raise RuntimeError(f"Không thể lấy danh sách đơn Nazzy: {exc}") from exc
                break

            if not page_items:
                break

            for item in page_items:
                key = str(item.get("BillsDepotId") or item.get("Code") or len(seen_summary_ids))
                if key not in seen_summary_ids:
                    seen_summary_ids.add(key)
                    all_order_summaries.append(item)

            _report(
                f"Đã tải danh sách {len(all_order_summaries)}/{total_records or len(all_order_summaries)} đơn Nazzy...",
                len(all_order_summaries),
            )
            if total_records > 0 and len(all_order_summaries) >= total_records:
                break
            if total_records == 0 and len(page_items) < page_size:
                break
            current_page += 1
            if current_page > 30:
                break

        if not all_order_summaries:
            _report("Nazzy trả về 0 đơn hàng trong khoảng ngày đã chọn.", 0)
            return []

        # Lọc bỏ các đơn lịch sử (trước ngày to_date) đã có trong CSDL VÀ không đổi tổng tiền / khách hàng.
        # Nếu đơn cũ có thay đổi giá trị, chiết khấu hoặc khách hàng -> vẫn tự động tải lại chi tiết để cập nhật.
        summaries_to_fetch = all_order_summaries
        if existing_order_fingerprints or skip_existing_order_numbers:
            filtered: list[dict[str, Any]] = []
            skipped_count = 0
            changed_historical = 0
            for ord_sum in all_order_summaries:
                ord_code = str(ord_sum.get("Code") or "").strip()
                raw_dt = ord_sum.get("BillsDate") or ord_sum.get("CreateDate")
                ord_date = _to_date(raw_dt, fallback=to_date) if raw_dt else None
                is_historical = ord_date is not None and ord_date < to_date
                if ord_code and is_historical:
                    fp = existing_order_fingerprints.get(ord_code) if existing_order_fingerprints else None
                    if fp is not None:
                        remote_total = float(ord_sum.get("TotalPrice") or 0.0)
                        remote_cust = str(ord_sum.get("CustomerCode") or "").strip().upper()
                        db_total = float(fp.get("total_amount") or 0.0)
                        db_gross = float(fp.get("gross_amount") or 0.0)
                        db_cust = str(fp.get("customer_code") or "").strip().upper()
                        # Khớp tổng tiền (theo thành tiền hoặc tổng trước CK trong sai số làm tròn 10đ) và cùng mã KH
                        total_matches = (
                            abs(remote_total - db_total) <= 10.0
                            or abs(remote_total - db_gross) <= 10.0
                        )
                        cust_matches = (not remote_cust) or (not db_cust) or (remote_cust == db_cust)
                        if total_matches and cust_matches:
                            skipped_count += 1
                            continue
                        changed_historical += 1
                    elif skip_existing_order_numbers and ord_code in skip_existing_order_numbers:
                        skipped_count += 1
                        continue
                filtered.append(ord_sum)
            summaries_to_fetch = filtered
            if skipped_count > 0 or changed_historical > 0:
                extra = f" (phát hiện {changed_historical} đơn cũ thay đổi cần tải lại)" if changed_historical > 0 else ""
                _report(
                    f"Bỏ qua {skipped_count}/{len(all_order_summaries)} đơn lịch sử không đổi{extra} — tải chi tiết {len(summaries_to_fetch)} đơn...",
                    0,
                )

        if not summaries_to_fetch:
            return []

        total_orders = len(summaries_to_fetch)
        _report(f"Đang tải chi tiết 0/{total_orders} đơn Nazzy...", 0)

        # Dùng chung 1 httpx.Client Keep-Alive với 4 luồng vừa phải (tránh nghẽn ASP.NET Session Lock) + retry 1 lần
        def _fetch_order_detail(ord_sum: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
            depot_id = ord_sum.get("BillsDepotId")
            if not depot_id:
                return [], "Thiếu BillsDepotId"
            det_data: dict[str, Any] | None = None
            last_err: str | None = None
            for attempt in range(2):
                try:
                    r_det = client.get(
                        base_url,
                        params={"t": "BillsOrderGetInfo", "id": str(depot_id), "option": "0"},
                        headers=headers,
                        cookies=cookies,
                        timeout=detail_timeout,
                    )
                    if r_det.status_code != 200:
                        last_err = f"HTTP {r_det.status_code}"
                        continue
                    det_data = r_det.json()
                    last_err = None
                    break
                except Exception as exc:
                    last_err = str(exc)
                    if attempt == 0:
                        time.sleep(0.5)
            if not isinstance(det_data, dict):
                return [], last_err or "Phản hồi chi tiết rỗng"

            info = det_data.get("Info") or {}
            details = det_data.get("Details") or []
            promotions = det_data.get("Promotion") or []

            def _is_cash_discount_promo(p: dict[str, Any]) -> bool:
                prod_id = p.get("ProductId")
                if prod_id is not None:
                    try:
                        if int(prod_id) <= 0:
                            return True
                    except (TypeError, ValueError):
                        pass
                p_name = str(p.get("ProductName") or "").strip().casefold()
                return p_name in ("chiết khấu", "chiet khau")

            def _promo_cash_value(p: dict[str, Any]) -> float:
                for key in ("Price", "Amount", "PromotionAmount", "TotalPrice", "Discount"):
                    val = p.get(key)
                    if val is not None:
                        try:
                            num = float(val)
                            if num > 0:
                                return num
                        except (TypeError, ValueError):
                            pass
                return 0.0

            def _promo_program_name(p: dict[str, Any]) -> str:
                for key in ("PromotionName", "ProgramName", "PromotionTitle", "Title", "Name"):
                    val = str(p.get(key) or "").strip()
                    if val:
                        return val
                return ""

            def _promo_program_code(p: dict[str, Any]) -> str:
                for key in ("PromotionCode", "ProgramCode"):
                    val = str(p.get(key) or "").strip()
                    if val:
                        return val
                return ""

            cash_discount_promos: list[tuple[dict[str, Any], float]] = []
            for p in promotions:
                if _is_cash_discount_promo(p):
                    val = _promo_cash_value(p)
                    if val > 0:
                        cash_discount_promos.append((p, val))

            cash_discount_total = sum(val for _, val in cash_discount_promos)
            order_discount = float(info.get("DiscountPromotion") or cash_discount_total or 0.0)
            header_data = {
                "Code": info.get("Code") or ord_sum.get("Code"),
                "BillsDate": info.get("BillsDate") or ord_sum.get("BillsDate"),
                "CreateDate": info.get("CreateDate") or ord_sum.get("CreateDate"),
                "CustomerCode": str(info.get("CustomerCode") or ord_sum.get("CustomerCode") or "KH-NAZZY").strip(),
                "CustomerName": info.get("CustomerName") or ord_sum.get("CustomerName"),
                "CustomerTaxCode": info.get("CustomerTaxCode") or "",
                "Address": info.get("Address") or ord_sum.get("Address") or "",
                "Phone": info.get("Phone") or "",
                "GroupName": info.get("GroupName") or ord_sum.get("GroupName") or "NAZZY",
                "SaleEmployeeCode": info.get("SaleEmployeeCode") or "",
                "SaleEmployeeName": info.get("SaleEmployeeName") or "",
                "DictDepotName": info.get("DictDepotName") or ord_sum.get("DictDepotName") or "Kho Mai Gold",
                "DepotName": info.get("DepotName") or ord_sum.get("DepotName") or "",
                "OrderTotalPrice": float(info.get("TotalPrice") or ord_sum.get("TotalPrice") or 0.0),
                "OrderDiscount": order_discount,
            }

            order_rows: list[dict[str, Any]] = []

            # 1. Các dòng sản phẩm đặt hàng (kể cả dòng Trưng bày giữ nguyên như trên Nazzy)
            for line in details:
                line_price = float(line.get("TotalPrice") or 0.0)
                line_discount = float(line.get("Discount") or 0.0)

                order_rows.append({
                    **header_data,
                    "ProductCode": str(line.get("ProductCode") or f"SP-{line.get('ProductId')}").strip(),
                    "ProductName": line.get("ProductName") or "Sản phẩm Nazzy",
                    "UnitName": line.get("UnitName") or "Thùng",
                    "Amount": float(line.get("Amount") or 0.0),
                    "promo_quantity": 0.0,
                    "PriceNow": float(line.get("PriceNow") or line.get("Price") or 0.0),
                    "Discount": line_discount,
                    "TaxPercent": float(line.get("TaxPercent") or 8.0),
                    "TotalPrice": max(0.0, line_price - line_discount),
                    "PromotionCode": "",
                    "PromotionName": "",
                })

            # 2. Các dòng khuyến mại chiết khấu tiền -> tạo thành dòng riêng với sản phẩm là "Chiết khấu"
            if cash_discount_promos:
                for p, discount_val in cash_discount_promos:
                    order_rows.append({
                        **header_data,
                        "ProductCode": str(p.get("ProductCode") or "CHIETKHAU").strip(),
                        "ProductName": str(p.get("ProductName") or "Chiết khấu").strip(),
                        "UnitName": str(p.get("UnitName") or "").strip(),
                        "Amount": 0.0,
                        "promo_quantity": 0.0,
                        "PriceNow": 0.0,
                        "Discount": discount_val,
                        "TaxPercent": 0.0,
                        "TotalPrice": 0.0,
                        "PromotionCode": _promo_program_code(p),
                        "PromotionName": _promo_program_name(p),
                    })
            elif order_discount > 0:
                order_rows.append({
                    **header_data,
                    "ProductCode": "CHIETKHAU",
                    "ProductName": "Chiết khấu",
                    "UnitName": "",
                    "Amount": 0.0,
                    "promo_quantity": 0.0,
                    "PriceNow": 0.0,
                    "Discount": order_discount,
                    "TaxPercent": 0.0,
                    "TotalPrice": 0.0,
                    "PromotionCode": "",
                    "PromotionName": "",
                })

            # 3. Các dòng hàng tặng khuyến mại hiện vật (bỏ qua giá trị tham khảo ở cột Thành tiền -> luôn để 0đ)
            for p in promotions:
                if not _is_cash_discount_promo(p) and float(p.get("Amount") or p.get("PromotionAmount") or 0) > 0:
                    p_qty = float(p.get("Amount") or p.get("PromotionAmount") or 0)
                    order_rows.append({
                        **header_data,
                        "ProductCode": str(p.get("ProductCode") or f"KM-{p.get('ProductId')}").strip(),
                        "ProductName": f"{p.get('ProductName', 'Hàng khuyến mại')} (Hàng KM không thu tiền)",
                        "UnitName": p.get("UnitName") or "Hộp",
                        "Amount": 0.0,
                        "promo_quantity": p_qty,
                        "PriceNow": 0.0,
                        "Discount": 0.0,
                        "TaxPercent": float(p.get("PromotionVATPercent") or 0.0),
                        "TotalPrice": 0.0,
                        "PromotionCode": _promo_program_code(p),
                        "PromotionName": _promo_program_name(p),
                    })

            return order_rows, None

        flat_results: list[dict[str, Any]] = []
        completed_orders = 0
        failed_details = 0
        last_detail_err: str | None = None
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(_fetch_order_detail, item) for item in summaries_to_fetch]
            for f in as_completed(futures):
                completed_orders += 1
                res, err = f.result()
                if res:
                    flat_results.extend(res)
                elif err:
                    failed_details += 1
                    last_detail_err = err
                if completed_orders == total_orders or completed_orders % 10 == 0:
                    err_note = f", {failed_details} lỗi" if failed_details else ""
                    _report(
                        f"Đang tải chi tiết đơn Nazzy {completed_orders}/{total_orders} ({len(flat_results)} dòng{err_note})...",
                        len(flat_results),
                    )

        if total_orders > 0 and not flat_results and failed_details > 0 and strict:
            raise RuntimeError(
                f"Không tải được chi tiết đơn Nazzy ({failed_details}/{total_orders} đơn lỗi): {last_detail_err}"
            )

    return flat_results


def _normalize_asiafoods_cookie(raw_cookie: str) -> str:
    """Chuẩn hóa chuỗi Cookie JSESSIONID cho AsiaFoods (Gấu Đỏ)."""
    cleaned = (raw_cookie or "").strip()
    if not cleaned:
        return ""
    if cleaned.lower().startswith("cookie:"):
        cleaned = cleaned.split(":", 1)[1].strip()
    if "=" not in cleaned:
        return f"JSESSIONID={cleaned}"
    return cleaned


def asiafoods_login_and_get_cookie(
    username: str,
    password: str,
    base_url: str = "https://sales.asiafoods.vn",
) -> str:
    """Tự động đăng nhập vào DMS Gấu Đỏ (https://sales.asiafoods.vn/login) bằng HTTP thuần để lấy JSESSIONID."""
    import re
    from urllib.parse import urlparse

    clean_user = (username or "").strip()
    clean_pass = (password or "").strip()
    if not clean_user or not clean_pass:
        raise RuntimeError("Thiếu Tài khoản hoặc Mật khẩu đăng nhập Gấu Đỏ (AsiaFoods).")

    parsed = urlparse(base_url or "https://sales.asiafoods.vn")
    origin = f"{parsed.scheme or 'https'}://{parsed.netloc or 'sales.asiafoods.vn'}"
    login_url = f"{origin}/login"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "vi,en-US;q=0.9,en;q=0.8",
    }

    with httpx.Client(timeout=25.0, follow_redirects=True) as client:
        r_get = client.get(login_url, headers=headers)
        if r_get.status_code != 200:
            raise RuntimeError(f"Không truy cập được trang đăng nhập Gấu Đỏ (HTTP {r_get.status_code}).")

        html = r_get.text or ""
        if re.search(r'<input[^>]+name=["\'][^"\']*captcha[^"\']*["\']', html, re.I):
            raise RuntimeError(
                "Trang đăng nhập Gấu Đỏ đang yêu cầu mã Captcha. "
                "Vui lòng đăng nhập trực tiếp trên trình duyệt rồi dán JSESSIONID hoặc cURL."
            )

        form_data: dict[str, str] = {
            "username": clean_user,
            "password": clean_pass,
            "lt": "",
            "_eventId": "submit",
            "submit": "Đăng nhập",
            "loginCount": "",
        }
        for hidden_name in ("lt", "_eventId", "loginCount", "_csrf"):
            m = re.search(
                rf'<input[^>]+name=["\']{re.escape(hidden_name)}["\'][^>]*value=["\']([^"\']*)["\']',
                html,
                re.I,
            )
            if m:
                form_data[hidden_name] = m.group(1)

        r_post = client.post(
            login_url,
            headers={
                **headers,
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": origin,
                "Referer": login_url,
            },
            data=form_data,
        )
        final_url = str(r_post.url).lower()
        post_html = r_post.text or ""
        if "/login" in final_url or 'name="password"' in post_html.lower():
            if re.search(r'<input[^>]+name=["\'][^"\']*captcha[^"\']*["\']', post_html, re.I):
                raise RuntimeError(
                    "Gấu Đỏ yêu cầu mã Captcha (có thể do sai mật khẩu nhiều lần). "
                    "Vui lòng đăng nhập trên trình duyệt và dán JSESSIONID hoặc cURL."
                )
            err_match = re.search(
                r'class=["\'][^"\']*(?:error|errMsg|alert)[^"\']*["\'][^>]*>\s*([^<]{3,180})',
                post_html,
                re.I,
            )
            err_hint = err_match.group(1).strip() if err_match else "Sai tài khoản hoặc mật khẩu."
            raise RuntimeError(f"Đăng nhập Gấu Đỏ (AsiaFoods) thất bại: {err_hint}")

        cookie_pairs = [f"{k}={v}" for k, v in client.cookies.items() if v]
        if not cookie_pairs:
            raise RuntimeError("Đăng nhập Gấu Đỏ không nhận được Cookie JSESSIONID.")
        return "; ".join(cookie_pairs)


def _resolve_asiafoods_shop_id(
    client: httpx.Client,
    origin: str,
    headers: dict[str, str],
    configured_shop_id: str | None = None,
    username: str | None = None,
) -> str:
    """Tự động xác định lstShopId cho AsiaFoods từ config, từ trang search-sale/info, hoặc từ username."""
    import re

    clean_cfg = (configured_shop_id or "").strip()
    if clean_cfg and clean_cfg.isdigit():
        return clean_cfg
    try:
        r_info = client.get(f"{origin}/sale-product/search-sale/info", headers=headers)
        if r_info.status_code == 200 and r_info.text:
            html = r_info.text
            for pat in (
                r'id=["\']lstShopId["\'][^>]*value=["\'](\d+)["\']',
                r'name=["\']lstShopId["\'][^>]*value=["\'](\d+)["\']',
                r'id=["\']shopId["\'][^>]*value=["\'](\d+)["\']',
                r'shopId\s*[:=]\s*["\']?(\d{2,10})["\']?',
            ):
                m = re.search(pat, html, re.I)
                if m:
                    return m.group(1)
    except Exception:
        pass
    clean_user = (username or "").strip()
    return clean_cfg or clean_user or "3001"


def _strip_vietnamese_accents(text: str) -> str:
    """Chuẩn hóa chuỗi tiếng Việt về dạng không dấu, chữ thường để so khớp trạng thái."""
    normalized = unicodedata.normalize("NFD", str(text or "").replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn").lower().strip()


def _is_valid_asiafoods_order_record(record: dict[str, Any], *, require_in_prefix: bool = True) -> bool:
    """Kiểm tra đơn Gấu Đỏ (AsiaFoods) có hợp lệ để đồng bộ hay không:
    1. Số đơn hàng (`orderNumber`) bắt đầu bằng `IN` (loại bỏ đơn `V...`, `RT...`, v.v.).
    2. Không phải đơn trả hàng / hủy / nháp; nếu có thông tin trạng thái dạng chữ thì bắt buộc là 'Đã cập nhật kho'.
    """
    if not isinstance(record, dict):
        return False

    ord_num = str(record.get("orderNumber") or "").strip().upper()
    if require_in_prefix and not ord_num.startswith("IN"):
        return False

    # Chặn các cờ trả hàng / chưa duyệt
    is_return = record.get("isReturn")
    if is_return not in (None, "", 0, "0", False, "false", "False", "N", "n"):
        return False

    approved = record.get("approved")
    if approved is not None and str(approved).strip().lower() in ("0", "false", "n", "no"):
        return False

    order_type_val = str(record.get("orderType") or "").strip().upper()
    if order_type_val and order_type_val != "IN":
        return False

    try:
        total_val = record.get("totalValue")
        if total_val not in (None, "") and float(total_val) < 0:
            return False
    except (TypeError, ValueError):
        pass

    # Kiểm tra các trường trạng thái dạng text (statusName, stateName, status, state, ...)
    status_keys = (
        "statusName",
        "stateName",
        "orderStatusName",
        "orderStateName",
        "stockStatusName",
        "warehouseStatusName",
        "status",
        "state",
        "orderStatus",
        "orderState",
        "stockStatus",
        "warehouseStatus",
    )
    text_statuses: list[str] = []
    for k in status_keys:
        v = record.get(k)
        if isinstance(v, str):
            cleaned = _strip_vietnamese_accents(v)
            # Chỉ xét chuỗi có chữ cái (bỏ qua mã số thuần như "1", "2")
            if cleaned and any(ch.isalpha() for ch in cleaned):
                text_statuses.append(cleaned)

    if text_statuses:
        rejected_keywords = (
            "da tra",
            "tra hang",
            "return",
            "huy",
            "cancel",
            "tu choi",
            "reject",
            "nhap",
            "draft",
            "cho duyet",
            "chua cap nhat",
        )
        for st in text_statuses:
            if any(kw in st for kw in rejected_keywords):
                return False
        # Bắt buộc có trạng thái "đã cập nhật kho"
        if not any("cap nhat kho" in st for st in text_statuses):
            return False

    return True


def reconcile_cancelled_asiafoods_snapshots(
    db: Session,
    *,
    supplier_code: str,
    distributor_code: str | None,
    from_date: date,
    to_date: date,
    valid_remote_order_numbers: set[str],
) -> dict[str, Any]:
    """Đối soát các đơn Gấu Đỏ trong khoảng ngày [from_date..to_date]:
    - Nếu đơn có trong DB nhưng KHÔNG còn trong danh sách hợp lệ trả về từ API
      (VD: đơn đã bị hủy / trả hàng sau khi đồng bộ, hoặc đơn không bắt đầu bằng IN):
      + Nếu đơn đã có Lệnh giao hàng (DO) đã xuất kho / giao hàng (status khác DRAFT, CANCELLED)
        thì GIỮ LẠI để bảo toàn chứng từ (trả về trong `protected_orders`).
      + Ngược lại, tự động XÓA snapshot và đồng bộ lại DO nháp.
    """
    from sqlalchemy import delete as sa_delete, func as sa_func, or_
    from app.models.inventory import DeliveryOrder, DeliveryOrderSource

    sup_code = (supplier_code or "").strip().upper()
    if sup_code not in ("GAUDO", "GAU_DO", "ASIAFOODS"):
        return {"deleted_orders": 0, "deleted_lines": 0, "protected_orders": []}

    valid_upper = {s.strip().upper() for s in valid_remote_order_numbers if s and s.strip()}
    norm_dist = (distributor_code or "").strip().upper() or None
    proc_status = f"NCC:{sup_code}"

    stmt = select(
        VinamilkOrderSnapshot.id,
        VinamilkOrderSnapshot.order_number,
    ).where(
        sa_func.upper(VinamilkOrderSnapshot.processing_status) == proc_status,
        VinamilkOrderSnapshot.is_synthetic.is_(False),
        VinamilkOrderSnapshot.order_created_date >= from_date,
        VinamilkOrderSnapshot.order_created_date <= to_date,
    )
    if norm_dist:
        stmt = stmt.where(
            or_(
                VinamilkOrderSnapshot.distributor_code == norm_dist,
                VinamilkOrderSnapshot.performed_by == distributor_code,
                (
                    VinamilkOrderSnapshot.distributor_code.is_(None)
                    & VinamilkOrderSnapshot.performed_by.is_(None)
                ),
            )
        )

    missing_by_order: dict[str, list[int]] = {}
    for snap_id, ord_num in db.execute(stmt).all():
        key = (ord_num or "").strip().upper()
        if not key or key not in valid_upper:
            missing_by_order.setdefault(ord_num or "", []).append(snap_id)

    if not missing_by_order:
        return {"deleted_orders": 0, "deleted_lines": 0, "protected_orders": []}

    missing_order_nums_upper = {k.strip().upper() for k in missing_by_order.keys() if k and k.strip()}
    protected_upper: set[str] = set()
    if missing_order_nums_upper:
        do_stmt = (
            select(DeliveryOrderSource.order_number, DeliveryOrder.status)
            .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
            .where(sa_func.upper(DeliveryOrderSource.order_number).in_(missing_order_nums_upper))
        )
        for src_ord_num, do_status in db.execute(do_stmt).all():
            if (do_status or "").upper() not in ("DRAFT", "CANCELLED"):
                protected_upper.add((src_ord_num or "").strip().upper())

    ids_to_delete: list[int] = []
    deleted_order_nums: list[str] = []
    protected_orders: list[str] = []
    for ord_num, snap_ids in missing_by_order.items():
        if ord_num.strip().upper() in protected_upper:
            protected_orders.append(ord_num)
        else:
            ids_to_delete.extend(snap_ids)
            if ord_num:
                deleted_order_nums.append(ord_num)

    deleted_lines = 0
    if ids_to_delete:
        for start in range(0, len(ids_to_delete), 1000):
            chunk = ids_to_delete[start : start + 1000]
            res = db.execute(sa_delete(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.id.in_(chunk)))
            deleted_lines += res.rowcount or len(chunk)
        db.flush()
        db.commit()
        if deleted_order_nums:
            try:
                from app.services.delivery_order_service import sync_draft_dos_from_snapshots

                sync_draft_dos_from_snapshots(
                    db,
                    sorted(set(deleted_order_nums)),
                    performed_by="Hệ thống",
                    commit=True,
                )
            except Exception:
                pass

    return {
        "deleted_orders": len(set(deleted_order_nums)),
        "deleted_lines": deleted_lines,
        "protected_orders": sorted(set(protected_orders)),
    }


def fetch_asiafoods_orders(
    config: DistributorSupplierConfig,
    from_date: date,
    to_date: date,
    *,
    strict: bool = False,
    progress_cb: Any = None,
    skip_existing_order_numbers: set[str] | None = None,
    existing_order_fingerprints: dict[str, dict[str, Any]] | None = None,
    valid_order_numbers_out: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Đồng bộ đơn hàng từ DMS Gấu Đỏ (AsiaFoods - https://sales.asiafoods.vn) bằng HTTP thuần (httpx).

    Luồng 2 bước:
    1. POST /sale-product/search-sale/search (phân trang) lấy danh sách đơn hàng trong khoảng from_date..to_date.
    2. GET /commons/adjust-load-product-for-sale?viewOnly=1&orderId={id}&shopCodeFilter={shopCode} (song song)
       lấy chi tiết dòng hàng (sale_order_lot) & hàng tặng (order_detail_promotion).
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from urllib.parse import urlparse

    def _report(msg: str, processed: int = 0) -> None:
        if callable(progress_cb):
            try:
                progress_cb(msg, processed)
            except Exception:
                pass

    raw_url = (config.api_endpoint_url or "").strip() or "https://sales.asiafoods.vn/sale-product/search-sale/search"
    parsed = urlparse(raw_url)
    origin = f"{parsed.scheme or 'https'}://{parsed.netloc or 'sales.asiafoods.vn'}"
    search_url = raw_url if "/search-sale/search" in raw_url else f"{origin}/sale-product/search-sale/search"
    detail_base_url = f"{origin}/commons/adjust-load-product-for-sale"

    secret = decrypt_supplier_secret(config.encrypted_secret)
    session_cookie = decrypt_supplier_secret(config.session_cookie)
    clean_user = (getattr(config, "username", None) or "").strip()
    secret_is_cookie = "jsessionid=" in (secret or "").lower()
    can_relogin = bool(clean_user and secret and not secret_is_cookie)

    cookie_header = _normalize_asiafoods_cookie(session_cookie or (secret if secret_is_cookie else ""))
    if not cookie_header and can_relogin:
        _report(f"Đang đăng nhập Gấu Đỏ (AsiaFoods) bằng tài khoản {clean_user}...", 0)
        cookie_header = asiafoods_login_and_get_cookie(clean_user, secret, origin)
        config.session_cookie = encrypt_supplier_secret(cookie_header)
    elif not cookie_header and secret:
        cookie_header = _normalize_asiafoods_cookie(secret)

    if not cookie_header:
        raise RuntimeError(
            "Thiếu Tài khoản/Mật khẩu hoặc Cookie JSESSIONID cho nguồn Gấu Đỏ (AsiaFoods)."
        )

    req_cfg = config.request_config if isinstance(config.request_config, dict) else {}
    configured_shop_id = str(
        req_cfg.get("lstShopId")
        or req_cfg.get("shop_id")
        or ""
    ).strip()
    order_type = "IN"
    order_source = str(req_cfg.get("orderSource") or "0").strip() or "0"
    priority_code = str(req_cfg.get("priorityCode") or "-1").strip() or "-1"
    raw_sale_order_type = str(req_cfg.get("lstSaleOrderType") or "").strip()
    sale_order_type = raw_sale_order_type if raw_sale_order_type and raw_sale_order_type != "-1" else "1,2"
    approved = str(req_cfg.get("approved") or "1").strip() or "1"
    approved_step = str(req_cfg.get("approvedStep") or "3").strip() or "3"

    base_headers = {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Accept-Language": "vi,en-US;q=0.9,en;q=0.8",
        "Origin": origin,
        "Referer": f"{origin}/sale-product/search-sale/info",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "X-Requested-With": "XMLHttpRequest",
        "Cookie": cookie_header,
    }

    from_str = from_date.strftime("%d/%m/%Y")
    to_str = to_date.strftime("%d/%m/%Y")

    all_summaries: list[dict[str, Any]] = []
    seen_order_ids: set[str] = set()
    seen_order_numbers: set[str] = set()
    page_size = 100
    current_page = 1
    total_records = 0
    retried_login = False

    with httpx.Client(timeout=30.0, follow_redirects=False) as client:
        shop_id = _resolve_asiafoods_shop_id(client, origin, base_headers, configured_shop_id, clean_user)
        _report(f"Đang tải danh sách đơn Gấu Đỏ ({from_str} → {to_str}, Shop {shop_id})...", 0)
        while current_page <= 50:
            form_data = {
                "orderNumber": "",
                "refOrderNumber": "",
                "fromDate": from_str,
                "toDate": to_str,
                "deliveryDate": "",
                "customerCode": "",
                "customerName": "",
                "orderSource": order_source,
                "saleStaff": "",
                "deliveryStaff": "",
                "priorityCode": priority_code,
                "lstShopId": shop_id,
                "orderType": order_type,
                "lstSaleOrderType": sale_order_type,
                "approved": approved,
                "approvedStep": approved_step,
                "page": str(current_page),
                "rows": str(page_size),
            }
            resp = client.post(
                search_url,
                headers={**base_headers, "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
                data=form_data,
            )
            ct = (resp.headers.get("content-type") or "").lower()
            # Lưu ý: AsiaFoods (DMS.ONE) trả về HTTP 404 (body rỗng) cho XHR request khi JSESSIONID hết hạn
            session_expired = resp.status_code in (301, 302, 303, 401, 403, 404) or (
                resp.status_code == 200 and "json" not in ct
            )
            if session_expired:
                if can_relogin and not retried_login:
                    retried_login = True
                    _report("Phiên JSESSIONID cũ hết hạn — đang tự động đăng nhập lại Gấu Đỏ...", 0)
                    cookie_header = asiafoods_login_and_get_cookie(clean_user, secret, origin)
                    config.session_cookie = encrypt_supplier_secret(cookie_header)
                    base_headers["Cookie"] = cookie_header
                    shop_id = _resolve_asiafoods_shop_id(client, origin, base_headers, configured_shop_id, clean_user)
                    continue
                raise RuntimeError(
                    "Phiên đăng nhập Gấu Đỏ (JSESSIONID) đã hết hạn hoặc không hợp lệ "
                    f"(HTTP {resp.status_code}). Vui lòng cấu hình Tài khoản & Mật khẩu để tự động đăng nhập lại, "
                    "hoặc cập nhật JSESSIONID mới."
                )
            if resp.status_code != 200:
                raise RuntimeError(f"Máy chủ Gấu Đỏ trả về HTTP {resp.status_code}.")

            payload = resp.json()
            if not isinstance(payload, dict):
                break
            rows = payload.get("rows") or []
            total_records = int(payload.get("total") or total_records or len(rows))
            if not rows:
                break

            seen_new_in_page = 0
            for r in rows:
                if not isinstance(r, dict):
                    continue
                oid = str(r.get("id") or r.get("orderNumber") or "").strip()
                ord_num_key = str(r.get("orderNumber") or "").strip().upper()
                if not oid or oid in seen_order_ids:
                    continue
                if ord_num_key and ord_num_key in seen_order_numbers:
                    continue
                seen_order_ids.add(oid)
                if ord_num_key:
                    seen_order_numbers.add(ord_num_key)
                seen_new_in_page += 1
                if not _is_valid_asiafoods_order_record(r, require_in_prefix=True):
                    continue
                all_summaries.append(r)

            _report(
                f"Đã tải danh sách {len(all_summaries)} đơn Gấu Đỏ hợp lệ (trang {current_page})...",
                len(all_summaries),
            )
            if seen_new_in_page == 0 or (current_page * page_size) >= total_records or len(rows) < page_size:
                break
            current_page += 1

    if valid_order_numbers_out is not None:
        for ord_sum in all_summaries:
            ord_num_key = str(ord_sum.get("orderNumber") or "").strip().upper()
            if ord_num_key:
                valid_order_numbers_out.add(ord_num_key)

    if not all_summaries:
        _report("Gấu Đỏ trả về 0 đơn hàng trong khoảng ngày đã chọn.", 0)
        return []

    # Incremental skip: bỏ qua đơn đã có và không thay đổi tổng tiền / chiết khấu
    fingerprints = existing_order_fingerprints or {}
    skip_set = {s.strip().upper() for s in (skip_existing_order_numbers or set()) if s}
    orders_to_fetch: list[dict[str, Any]] = []
    skipped_count = 0
    for ord_sum in all_summaries:
        ord_num = str(ord_sum.get("orderNumber") or "").strip().upper()
        if ord_num and ord_num in fingerprints:
            fp = fingerprints[ord_num]
            remote_total = round(float(ord_sum.get("totalValue") or 0), 2)
            remote_disc = round(float(ord_sum.get("totalDiscount") or 0), 2)
            if (
                abs(remote_total - round(float(fp.get("net_total") or 0), 2)) < 1.0
                and abs(remote_disc - round(float(fp.get("discount") or 0), 2)) < 1.0
            ):
                skipped_count += 1
                continue
        elif ord_num and ord_num in skip_set:
            skipped_count += 1
            continue
        orders_to_fetch.append(ord_sum)

    if not orders_to_fetch:
        _report(f"Tất cả {len(all_summaries)} đơn Gấu Đỏ đã đồng bộ mới nhất (bỏ qua {skipped_count} đơn).", 0)
        return []

    def _fetch_one_detail(ord_sum: dict[str, Any]) -> list[dict[str, Any]]:
        oid = ord_sum.get("id")
        shop_code = str(ord_sum.get("shopCode") or "").strip()
        ord_num = str(ord_sum.get("orderNumber") or f"GD-{oid}").strip()
        ord_date = str(ord_sum.get("orderDate") or "")[:10]
        deliv_date = str(ord_sum.get("deliveryDate") or ord_date)[:10]
        cust_code = str(ord_sum.get("customerCode") or "").strip() or "KH-GAUDO"
        cust_name = str(ord_sum.get("customerName") or "").strip() or "Khách lẻ Gấu Đỏ"
        cust_addr = str(ord_sum.get("address") or ord_sum.get("customerAddress") or "").strip()
        staff_code = str(ord_sum.get("staffCode") or "").strip()
        staff_name = str(ord_sum.get("staffName") or "").strip()
        delivery_code = str(ord_sum.get("deliveryCode") or "").strip()
        delivery_name = str(ord_sum.get("deliveryName") or "").strip()
        order_discount_total = float(ord_sum.get("totalDiscount") or 0)

        with httpx.Client(timeout=25.0, follow_redirects=False) as d_client:
            r_det = d_client.get(
                detail_base_url,
                params={"viewOnly": "1", "orderId": str(oid), "shopCodeFilter": shop_code},
                headers=base_headers,
            )
        if r_det.status_code != 200 or "json" not in (r_det.headers.get("content-type") or "").lower():
            raise RuntimeError(f"Đơn {ord_num}: HTTP {r_det.status_code}")

        det = r_det.json()
        sale_order = det.get("saleOrder") if isinstance(det.get("saleOrder"), dict) else {}
        if sale_order and not _is_valid_asiafoods_order_record(sale_order, require_in_prefix=False):
            return []
        customer_obj = sale_order.get("customer") if isinstance(sale_order.get("customer"), dict) else {}
        cust_tax = str(
            customer_obj.get("taxCode")
            or customer_obj.get("customerTaxCode")
            or customer_obj.get("idNo")
            or ""
        ).strip()
        if not cust_addr:
            cust_addr = str(customer_obj.get("address") or "").strip()

        lines_out: list[dict[str, Any]] = []
        seen_free_keys: set[tuple[str, str, float]] = set()
        sale_lots = det.get("sale_order_lot") if isinstance(det.get("sale_order_lot"), list) else []
        promo_details = det.get("order_detail_promotion") if isinstance(det.get("order_detail_promotion"), list) else []

        def _append_line(line: dict[str, Any], force_free: bool = False) -> None:
            p_code = str(line.get("productCode") or line.get("productId") or "").strip()
            p_name = str(line.get("productName") or "Sản phẩm Gấu Đỏ").strip()
            if not p_code:
                return
            is_free = force_free or bool(line.get("isFreeItem"))
            raw_qty = float(line.get("quantity") or 0)
            if raw_qty <= 0:
                return
            unit = str(line.get("uom1") or line.get("unit") or "GOI").strip()
            unit_price = float(line.get("price") or line.get("priceView") or 0)
            gross_amount = float(line.get("amount") or (raw_qty * unit_price))
            disc_amount = float(line.get("discountAmount") or 0)
            promo_name = str(
                line.get("promotionZV")
                or line.get("programCode")
                or line.get("promotionOntop")
                or ""
            ).strip()
            if is_free:
                free_key = (p_code.upper(), promo_name.upper(), round(raw_qty, 4))
                if free_key in seen_free_keys:
                    return
                seen_free_keys.add(free_key)
                qty_val = 0.0
                promo_qty_val = raw_qty
                line_total_val = 0.0
                disc_amount = 0.0
            else:
                qty_val = raw_qty
                promo_qty_val = 0.0
                line_total_val = max(0.0, gross_amount - disc_amount)
            vat_raw = line.get("vat")
            vat_rate = float(vat_raw) if vat_raw not in (None, "") else 8.0

            lines_out.append({
                "orderNumber": ord_num,
                "refOrderNumber": str(ord_sum.get("refOrderNumber") or "").strip(),
                "orderDate": ord_date,
                "deliveryDate": deliv_date,
                "supplierName": "Gấu Đỏ",
                "customerCode": cust_code,
                "customerName": cust_name,
                "customerTaxCode": cust_tax,
                "address": cust_addr,
                "productCode": p_code,
                "productName": p_name,
                "unit": unit,
                "quantity": qty_val,
                "promo_quantity": promo_qty_val,
                "unitPrice": unit_price,
                "discountAmount": disc_amount,
                "totalDiscount": order_discount_total,
                "vatRate": vat_rate,
                "lineTotal": line_total_val,
                "staffCode": staff_code,
                "staffName": staff_name,
                "deliveryCode": delivery_code,
                "deliveryName": delivery_name,
                "promotionCode": "",
                "promotionName": promo_name,
                "shopCode": shop_code,
                "convfact": int(line.get("convfact") or 1),
            })

        has_free_in_lots = any(
            isinstance(ln, dict) and bool(ln.get("isFreeItem"))
            for ln in sale_lots
        )
        for ln in sale_lots:
            if isinstance(ln, dict):
                _append_line(ln, force_free=False)
        if not has_free_in_lots:
            for pln in promo_details:
                if isinstance(pln, dict):
                    _append_line(pln, force_free=True)

        return lines_out

    flat_results: list[dict[str, Any]] = []
    total_to_fetch = len(orders_to_fetch)
    completed = 0
    failed = 0
    last_err = ""
    _report(f"Đang tải chi tiết 0/{total_to_fetch} đơn Gấu Đỏ...", 0)

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(_fetch_one_detail, o): o for o in orders_to_fetch}
        for fut in as_completed(futures):
            completed += 1
            try:
                flat_results.extend(fut.result())
            except Exception as exc:
                failed += 1
                last_err = str(exc)
            if completed % 5 == 0 or completed == total_to_fetch:
                err_note = f", {failed} lỗi" if failed else ""
                _report(
                    f"Đang tải chi tiết đơn Gấu Đỏ {completed}/{total_to_fetch} ({len(flat_results)} dòng{err_note})...",
                    completed,
                )

    if not flat_results and failed > 0 and strict:
        raise RuntimeError(f"Không tải được chi tiết đơn Gấu Đỏ ({failed}/{total_to_fetch} lỗi): {last_err}")

    return flat_results


def _kiotviet_list_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        candidates = [
            value
            for key, value in payload.items()
            if key.casefold() in ("data", "invoices", "orders", "rows")
            and isinstance(value, list)
            and value
        ]
        rows = candidates[0] if candidates else []
    else:
        rows = []
    return [
        row
        for row in rows
        if isinstance(row, dict) and (row.get("Code") or row.get("PurchaseDate"))
    ]


def _kiotviet_invoice_details(payload: Any) -> list[dict[str, Any]]:
    invoice = payload
    if isinstance(payload, dict):
        nested = next(
            (
                value
                for key, value in payload.items()
                if key.casefold() == "data" and isinstance(value, dict)
            ),
            None,
        )
        if nested is not None:
            invoice = nested
    if not isinstance(invoice, dict):
        return []
    candidates = [
        value
        for key, value in invoice.items()
        if key.casefold() in ("invoicedetails", "orderdetails")
        and isinstance(value, list)
        and value
    ]
    details = candidates[0] if candidates else []
    return [detail for detail in details if isinstance(detail, dict)]


def extract_kiotviet_jwt_claims(token: str) -> tuple[str | None, int | None]:
    """Giải mã không cần key (payload base64url) từ Bearer JWT KiotViet để lấy (kvrcode, kvbid)."""
    try:
        clean = (token or "").strip()
        if clean.lower().startswith("bearer "):
            clean = clean[7:].strip()
        parts = clean.split(".")
        if len(parts) < 2:
            return None, None
        payload_b64 = parts[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        import base64 as _b64
        decoded = json.loads(_b64.urlsafe_b64decode(payload_b64).decode("utf-8"))
        if not isinstance(decoded, dict):
            return None, None
        kvrcode = str(decoded.get("kvrcode") or "").strip().lower() or None
        raw_bid = decoded.get("kvbid")
        kvbid = int(raw_bid) if raw_bid not in (None, "") else None
        return kvrcode, kvbid
    except Exception:
        return None, None


def _fetch_kiotviet_invoice_rows(
    client: httpx.Client,
    retailer: str,
    token: str,
    from_date: date,
    to_date: date,
    branch_ids: list[int],
    progress_cb: Any = None,
    max_invoices: int | None = None,
    extra_headers: dict[str, str] | None = None,
    page_size: int = 50,
    max_workers: int = 4,
) -> list[dict[str, Any]]:
    jwt_retailer, jwt_branch_id = extract_kiotviet_jwt_claims(token)
    if jwt_retailer:
        retailer = jwt_retailer
    if not branch_ids and jwt_branch_id is not None:
        branch_ids = [jwt_branch_id]
    api_base = "https://api-man1.kiotviet.vn"
    invoices_url = f"{api_base}/api/invoices"
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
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
    if branch_ids:
        headers["BranchId"] = str(branch_ids[0])
    if extra_headers:
        for k, v in extra_headers.items():
            if v:
                headers[k] = str(v)
    includes = (
        "BranchName",
        "Branch",
        "DeliveryInfoes",
        "DeliveryPackages",
        "Customer",
        "Payments",
        "SoldBy",
        "User",
        "InvoiceOrderSurcharges",
        "Order",
        "ForSummaryRow",
        "SaleChannel",
        "Returns",
        "Refunds",
        "InvoiceMedicine",
        "PriceBook",
        "ReplacementEInvoice",
    )
    params: list[tuple[str, str]] = [("format", "json")]
    params.extend(("Includes", include) for include in includes)
    params.extend(
        [
            ("ForSummaryRow", "true"),
            ("UsingTotalApi", "true"),
            ("UsingStoreProcedure", "false"),
        ]
    )
    start = from_date.isoformat()
    end = to_date.isoformat()
    next_day = (to_date + timedelta(days=1)).isoformat()
    filters = {
        "BranchIds": branch_ids,
        "PriceBookIds": [],
        "FromDate": f"{start}T00:00:00",
        "ToDate": f"{next_day}T00:00:00",
        "FromDateStr": None,
        "ToDateStr": None,
        "TimeRange": "other",
        "InvoiceStatus": [1],
        "UsingCod": [0],
        "TableIds": [],
        "SalechannelIds": [],
        "StartDeliveryDate": None,
        "EndDeliveryDate": None,
        "StartDeliveryDateStr": None,
        "EndDeliveryDateStr": None,
        "UsingPrescription": 2,
        "EInvoiceStatus": [],
        "EInvoiceExternalStatus": [],
        "InvoiceAdjustmentType": [],
        "EInvoiceSellerTaxCodes": [],
        "InvoiceReturnStatus": [0, 1],
    }
    top = max(1, min(int(page_size or 50), 100))
    worker_count = max(1, min(int(max_workers or 4), 6))
    skip = 0
    processed_invoices = 0
    raw_rows: list[dict[str, Any]] = []

    def _post_list_with_retry(req_body: dict[str, Any]) -> Any:
        for attempt in range(3):
            resp = client.post(
                f"{invoices_url}/list",
                params=params,
                json=req_body,
                headers=headers,
            )
            if resp.status_code in (429, 503) and attempt < 2:
                time.sleep(1.0 * (2**attempt))
                continue
            return resp
        return resp

    def _fetch_one_detail(invoice: dict[str, Any]) -> list[dict[str, Any]]:
        invoice_id = invoice.get("Id") or invoice.get("id")
        code = invoice.get("Code") or invoice.get("code") or invoice_id
        if not invoice_id:
            raise RuntimeError(f"Hóa đơn {code} không có Id để tải dòng sản phẩm.")
        detail_response = None
        for attempt in range(3):
            detail_response = client.get(
                f"{invoices_url}/{invoice_id}",
                params={"format": "json"},
                headers=headers,
            )
            if detail_response.status_code in (429, 503) and attempt < 2:
                time.sleep(1.0 * (2**attempt))
                continue
            break
        assert detail_response is not None
        if detail_response.status_code in (401, 403):
            raise RuntimeError(
                "Bearer token KiotViet không hợp lệ hoặc đã hết hạn khi tải chi tiết "
                f"hóa đơn {code}; cần đăng nhập lại và cập nhật token."
            )
        if detail_response.status_code != 200:
            raise RuntimeError(
                f"Không tải được chi tiết hóa đơn {code} "
                f"(HTTP {detail_response.status_code})."
            )
        try:
            detail_payload = detail_response.json()
        except ValueError as exc:
            raise RuntimeError(f"Chi tiết hóa đơn {code} không phải JSON hợp lệ.") from exc
        details = _kiotviet_invoice_details(detail_payload)
        if not details:
            raise RuntimeError(f"Hóa đơn {code} không có dòng sản phẩm trong API chi tiết.")
        parent_fields = {
            key: value
            for key, value in invoice.items()
            if not isinstance(value, (dict, list))
        }
        return [{**parent_fields, **detail} for detail in details]

    while True:
        body = {
            "$inlinecount": "allpages",
            "$format": "json",
            "ExpectedDeliveryFilterType": "alltime",
            "FiltersForOrm": json.dumps(filters, separators=(",", ":")),
            "InvoiceStatus": "[1]",
            "$top": top,
            "$skip": skip,
            "$filter": (
                f"(PurchaseDate ge datetime'{start}T00:00:00' "
                f"and PurchaseDate lt datetime'{next_day}T00:00:00' "
                "and (UsingCod eq 0 or UsingCod eq null))"
            ),
        }
        response = _post_list_with_retry(body)
        if response.status_code in (401, 403):
            raise RuntimeError(
                "Bearer token KiotViet không hợp lệ hoặc đã hết hạn; cần đăng nhập lại "
                "và cập nhật token trong cấu hình nhà cung cấp."
            )
        if response.status_code != 200:
            raise RuntimeError(
                f"KiotViet trả HTTP {response.status_code} khi lấy danh sách hóa đơn."
            )
        try:
            page_invoices = _kiotviet_list_rows(response.json())
        except ValueError as exc:
            raise RuntimeError("KiotViet trả dữ liệu danh sách không phải JSON hợp lệ.") from exc

        remaining = max_invoices - processed_invoices if max_invoices is not None else None
        selected_invoices = page_invoices[:remaining] if remaining is not None else page_invoices
        if selected_invoices:
            if worker_count == 1 or len(selected_invoices) == 1:
                for invoice in selected_invoices:
                    raw_rows.extend(_fetch_one_detail(invoice))
            else:
                # Chạy song song có giới hạn (mặc định 4 luồng) và giữ nguyên thứ tự hóa đơn
                with ThreadPoolExecutor(max_workers=min(worker_count, len(selected_invoices))) as pool:
                    ordered_futures = [pool.submit(_fetch_one_detail, inv) for inv in selected_invoices]
                    for fut in ordered_futures:
                        raw_rows.extend(fut.result())
        processed_invoices += len(selected_invoices)

        if progress_cb:
            progress_cb(
                f"Đã tải {processed_invoices} hóa đơn KiotViet ({len(raw_rows)} dòng hàng)",
                len(raw_rows),
            )
        if max_invoices is not None and processed_invoices >= max_invoices:
            break
        if len(page_invoices) < top:
            break
        skip += top
    return raw_rows


class RestApiSupplierConnector(BaseSupplierConnector):
    """Connector kết nối REST API của các Nhà cung cấp (Nazzy, Gấu Đỏ/AsiaFoods, Masan, Unilever, KiotViet...)."""

    def fetch_raw_orders(
        self,
        config: DistributorSupplierConfig,
        from_date: date,
        to_date: date,
        *,
        allow_sample_fallback: bool = True,
        progress_cb: Any = None,
        skip_existing_order_numbers: set[str] | None = None,
        existing_order_fingerprints: dict[str, dict[str, Any]] | None = None,
        valid_order_numbers_out: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        is_vinamilk = (
            config.supplier_code.upper() == "VINAMILK"
            or "vinamilk.dmsone.vn" in (config.api_endpoint_url or "").lower()
        )
        if is_vinamilk:
            return fetch_vinamilk_orders(
                config,
                from_date,
                to_date,
                progress_cb=progress_cb,
                valid_order_numbers_out=valid_order_numbers_out,
            )

        # Tự động ưu tiên xử lý chuyên biệt cho Gấu Đỏ (AsiaFoods DMS)
        is_asiafoods = (
            config.supplier_code.upper() in ("GAUDO", "GAU_DO", "ASIAFOODS")
            or "asiafoods.vn" in (config.api_endpoint_url or "").lower()
        )
        if is_asiafoods:
            return fetch_asiafoods_orders(
                config,
                from_date,
                to_date,
                strict=not allow_sample_fallback,
                progress_cb=progress_cb,
                skip_existing_order_numbers=skip_existing_order_numbers,
                existing_order_fingerprints=existing_order_fingerprints,
                valid_order_numbers_out=valid_order_numbers_out,
            )

        # Tự động ưu tiên xử lý chuyên biệt cho Nazzy DMS (NPP Mai Gold)
        is_nazzy = (
            config.supplier_code.upper() == "NAZZY"
            or "nazzy" in (config.api_endpoint_url or "").lower()
            or "BillsHandler" in (config.api_endpoint_url or "")
        )
        if is_nazzy:
            return fetch_nazzy_orders(
                config,
                from_date,
                to_date,
                strict=not allow_sample_fallback,
                progress_cb=progress_cb,
                skip_existing_order_numbers=skip_existing_order_numbers,
                existing_order_fingerprints=existing_order_fingerprints,
            )
        headers: dict[str, str] = {"Accept": "application/json"}
        secret = decrypt_supplier_secret(config.encrypted_secret)
        session_cookie = decrypt_supplier_secret(config.session_cookie)
        config.encrypted_secret = encrypt_supplier_secret(secret)
        config.session_cookie = encrypt_supplier_secret(session_cookie)
        clean_token = secret.strip()
        if clean_token[:7].casefold() == "bearer ":
            clean_token = clean_token[7:].strip()

        if config.auth_type == "BEARER_TOKEN" and clean_token:
            headers["Authorization"] = f"Bearer {clean_token}"
        elif config.auth_type == "API_KEY" and secret:
            headers["X-API-Key"] = secret
        elif config.auth_type == "COOKIE" and (session_cookie or secret):
            if clean_token.startswith("eyJ"):
                headers["Authorization"] = f"Bearer {clean_token}"
            headers["Cookie"] = session_cookie or secret

        # Tự động tối ưu riêng cho KiotViet (Web API)
        is_kiotviet = config.supplier_code.upper() == "KIOTVIET" or "kiotviet" in (config.api_endpoint_url or "").lower()
        if is_kiotviet:
            req_cfg = config.request_config or {}
            retailer = str(req_cfg.get("retailer") or "ctyquyanhna").strip().lower()
            clean_user = config.username or ""
            if "/" in clean_user:
                parts = clean_user.split("/", 1)
                retailer, clean_user = parts[0].strip(), parts[1].strip()
            elif "@" in clean_user and not clean_user.endswith(".com"):
                parts = clean_user.split("@", 1)
                clean_user, retailer = parts[0].strip(), parts[1].strip()

            headers["Retailer"] = retailer
            headers["Origin"] = f"https://{retailer}.kiotviet.vn"
            headers["Referer"] = f"https://{retailer}.kiotviet.vn/"
            headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            bearer_token = (
                clean_token
                if (
                    config.auth_type == "BEARER_TOKEN"
                    or clean_token.startswith("eyJ")
                    or secret.lower().startswith("bearer ")
                )
                else ""
            )
            if not bearer_token and session_cookie:
                candidate_token = session_cookie.removeprefix("Bearer ").strip()
                if candidate_token.startswith("eyJ"):
                    bearer_token = candidate_token
            if not bearer_token and config.auth_type == "COOKIE" and clean_user and secret and not secret.startswith("eyJ"):
                try:
                    cookie, token = kiotviet_login_session(retailer, clean_user, secret)
                    config.session_cookie = encrypt_supplier_secret(cookie)
                    if cookie:
                        headers["Cookie"] = cookie
                    if token:
                        bearer_token = token.removeprefix("Bearer ").strip()
                except RuntimeError as exc:
                    raise RuntimeError(f"Không thể xác thực KiotViet: {exc}") from exc
            if not bearer_token:
                raise RuntimeError(
                    "Thiếu Bearer token KiotViet. Chọn kiểu xác thực Bearer Token và nhập token "
                    "từ phiên web đã đăng nhập; Cookie đơn lẻ không đủ để gọi API hóa đơn."
                )

            headers["Authorization"] = f"Bearer {bearer_token}"
            branch_ids_value = req_cfg.get("branch_ids")
            if branch_ids_value is None:
                branch_id_value = req_cfg.get("branch_id")
                branch_ids_value = [branch_id_value] if branch_id_value not in (None, "") else []
            if not isinstance(branch_ids_value, list):
                raise RuntimeError("request_config.branch_ids phải là danh sách mã chi nhánh.")
            try:
                branch_ids = [int(value) for value in branch_ids_value]
            except (TypeError, ValueError) as exc:
                raise RuntimeError("Mã chi nhánh KiotViet phải là số nguyên.") from exc

            extra_kv_headers: dict[str, str] = {}
            if req_cfg.get("group_id"):
                extra_kv_headers["X-GROUP-ID"] = str(req_cfg["group_id"])
            if req_cfg.get("fingerprint_key"):
                extra_kv_headers["FingerPrintKey"] = str(req_cfg["fingerprint_key"])

            with httpx.Client(timeout=30.0, follow_redirects=True) as client:
                if extra_kv_headers:
                    return _fetch_kiotviet_invoice_rows(
                        client,
                        retailer,
                        bearer_token,
                        from_date,
                        to_date,
                        branch_ids,
                        progress_cb,
                        extra_headers=extra_kv_headers,
                    )
                return _fetch_kiotviet_invoice_rows(
                    client,
                    retailer,
                    bearer_token,
                    from_date,
                    to_date,
                    branch_ids,
                    progress_cb,
                )

        req_cfg = config.request_config or {}
        # Hỗ trợ tự động gọi API thật nếu có URL HTTP/HTTPS
        endpoint_url = config.api_endpoint_url
        if endpoint_url and "public.kiotapi.com" in endpoint_url and is_kiotviet:
            endpoint_url = "https://api-man1.kiotviet.vn/api/invoices?format=json&$top=30"

        if endpoint_url and (endpoint_url.startswith("http://") or endpoint_url.startswith("https://")):
            if req_cfg.get("retailer"):
                headers["Retailer"] = str(req_cfg["retailer"]).strip()

            try:
                with httpx.Client(timeout=30.0, follow_redirects=True) as client:
                    resp = client.get(
                        endpoint_url,
                        params={"fromDate": from_date.isoformat(), "toDate": to_date.isoformat()},
                        headers=headers,
                    )
                    if resp.status_code != 200:
                        raise RuntimeError(f"HTTP {resp.status_code} khi kết nối nguồn Nhà cung cấp.")
                    data = resp.json()
                    raw_list: list[Any] = []
                    if isinstance(data, list):
                        raw_list = data
                    elif isinstance(data, dict):
                        root_key = req_cfg.get("root_data_path", "data")
                        raw_list = (
                            data.get("Data")
                            or data.get(root_key)
                            or data.get("orders")
                            or data.get("invoices")
                            or data.get("rows")
                            or []
                        )
                    elif not allow_sample_fallback:
                        raise RuntimeError("Nguồn Nhà cung cấp trả về dữ liệu không đúng định dạng danh sách.")

                    # Bỏ qua hàng tổng kết Id == -1 của KiotViet
                    if isinstance(raw_list, list):
                        raw_list = [r for r in raw_list if isinstance(r, dict) and r.get("Id") != -1]

                    if not isinstance(raw_list, list):
                        raise RuntimeError("Nguồn Nhà cung cấp không trả về danh sách đơn hàng.")

                    # Tự động làm phẳng (Flatten) nếu đơn hàng chứa mảng chi tiết (như InvoiceDetails của KiotViet)
                    flat_rows: list[dict[str, Any]] = []
                    for item in raw_list:
                        if isinstance(item, dict):
                            # Nếu là KiotViet và chưa có chi tiết, gọi API xem chi tiết hóa đơn
                            if is_kiotviet and item.get("Id") and not item.get("InvoiceDetails") and not item.get("OrderDetails"):
                                try:
                                    base_endpoint = endpoint_url.split("?")[0].rstrip("/")
                                    r_detail = client.get(f"{base_endpoint}/{item['Id']}?format=json", headers=headers)
                                    if r_detail.status_code == 200:
                                        item = r_detail.json()
                                except Exception:
                                    pass

                            details = (
                                item.get("InvoiceDetails")
                                or item.get("invoiceDetails")
                                or item.get("OrderDetails")
                                or item.get("orderDetails")
                                or item.get("items")
                                or item.get("lines")
                                or item.get("products")
                            )
                            if isinstance(details, list) and len(details) > 0:
                                for line in details:
                                    if isinstance(line, dict):
                                        merged = {**item, **line}
                                        if "id" in line:
                                            merged["detail_id"] = line["id"]
                                        flat_rows.append(merged)
                            else:
                                flat_rows.append(item)
                    if flat_rows or not allow_sample_fallback:
                        return flat_rows
            except Exception as exc:
                if not allow_sample_fallback:
                    raise RuntimeError(f"Không thể đồng bộ nguồn Nhà cung cấp: {exc}") from exc
                # Fallback dữ liệu mẫu nếu API endpoint không phản hồi hoặc đang trong môi trường demo/offline
                pass
                # Fallback dữ liệu mẫu nếu API endpoint không phản hồi hoặc đang trong môi trường demo/offline
                pass
        elif not allow_sample_fallback:
            raise RuntimeError("Cấu hình nguồn Nhà cung cấp chưa có URL HTTP hợp lệ.")

        # Dữ liệu mẫu mô phỏng chuẩn xác theo đúng cấu trúc field_mapping của NCC để test/demo ngay lập tức
        return generate_sample_raw_rows_for_supplier(config, from_date)


def generate_sample_raw_rows_for_supplier(
    config: DistributorSupplierConfig,
    target_date: date,
) -> list[dict[str, Any]]:
    """Sinh dữ liệu mẫu theo đúng tên trường (field_mapping) riêng của từng Nhà cung cấp."""
    fm = config.field_mapping or {}
    sup = config.supplier_code.upper()
    date_str = target_date.strftime("%Y-%m-%d")

    f_order = fm.get("order_number", "order_number")
    f_date = fm.get("order_date", "order_date")
    f_deliv = fm.get("delivery_date", "delivery_date")
    f_ccode = fm.get("customer_code", "customer_code")
    f_cname = fm.get("customer_name", "customer_name")
    f_ctax = fm.get("customer_tax_code", "customer_tax_code")
    f_caddr = fm.get("customer_address", "customer_address")
    f_pcode = fm.get("product_code", "product_code")
    f_pname = fm.get("product_name", "product_name")
    f_unit = fm.get("unit", "unit")
    f_qty = fm.get("quantity", "quantity")
    f_promo = fm.get("promo_quantity", "promo_quantity")
    f_price = fm.get("unit_price", "unit_price")
    f_disc = fm.get("discount_amount", "discount_amount")
    f_vat = fm.get("vat_rate", "vat_rate")
    f_total = fm.get("line_total", "line_total")
    f_scode = fm.get("staff_code", "staff_code")
    f_sname = fm.get("staff_name", "staff_name")

    if sup == "MASAN":
        samples = [
            {
                f_order: f"MSN-{target_date:%y%m%d}-001",
                f_date: date_str,
                f_deliv: date_str,
                f_ccode: "KH-MSN-101",
                f_cname: "Siêu thị Mini Minh Châu",
                f_ctax: "0108923456",
                f_caddr: "128 Nguyễn Trãi, Thanh Xuân, Hà Nội",
                f_pcode: "MSN-CHINSU-500",
                f_pname: "Nước mắm Nam Ngư Đệ Nhị 800ml (Thùng 18 chai)",
                f_unit: "Thùng",
                f_qty: 10,
                f_promo: 1,
                f_price: 420000,
                f_disc: 120000,
                f_vat: 8,
                f_total: 4080000,
                f_scode: "NV-MS01",
                f_sname: "Trần Quốc Tuấn",
            },
            {
                f_order: f"MSN-{target_date:%y%m%d}-001",
                f_date: date_str,
                f_deliv: date_str,
                f_ccode: "KH-MSN-101",
                f_cname: "Siêu thị Mini Minh Châu",
                f_ctax: "0108923456",
                f_caddr: "128 Nguyễn Trãi, Thanh Xuân, Hà Nội",
                f_pcode: "MSN-OMACHI-30",
                f_pname: "Mì khoai tây Omachi Xốt Bò Hầm (Thùng 30 gói)",
                f_unit: "Thùng",
                f_qty: 15,
                f_promo: 0,
                f_price: 235000,
                f_disc: 75000,
                f_vat: 8,
                f_total: 3450000,
                f_scode: "NV-MS01",
                f_sname: "Trần Quốc Tuấn",
            },
            {
                f_order: f"MSN-{target_date:%y%m%d}-002",
                f_date: date_str,
                f_deliv: date_str,
                f_ccode: "KH-MSN-102",
                f_cname: "Đại lý Bách Hóa Hoàng Gia",
                f_ctax: "0314567891",
                f_caddr: "45 Lê Văn Sỹ, Quận 3, TP.HCM",
                f_pcode: "MSN-WAKEUP-247",
                f_pname: "Nước tăng lực Wake-Up 247 (Thùng 24 chai)",
                f_unit: "Thùng",
                f_qty: 20,
                f_promo: 2,
                f_price: 195000,
                f_disc: 90000,
                f_vat: 8,
                f_total: 3810000,
                f_scode: "NV-MS02",
                f_sname: "Lê Hoàng Nam",
            },
        ]
        return samples

    if sup == "UNILEVER":
        return [
            {
                f_order: f"ULV-{target_date:%y%m%d}-001",
                f_date: date_str,
                f_deliv: date_str,
                f_ccode: "KH-ULV-201",
                f_cname: "Công ty TNHH Thương Mại Phú Thành",
                f_ctax: "0309876543",
                f_caddr: "210 Cộng Hòa, Tân Bình, TP.HCM",
                f_pcode: "ULV-OMO-3KG",
                f_pname: "Nước giặt OMO Matic Cửa Trước 3.6kg (Thùng 4 túi)",
                f_unit: "Thùng",
                f_qty: 8,
                f_promo: 1,
                f_price: 680000,
                f_disc: 140000,
                f_vat: 10,
                f_total: 5300000,
                f_scode: "SR-UL09",
                f_sname: "Nguyễn Minh Khôi",
            },
            {
                f_order: f"ULV-{target_date:%y%m%d}-002",
                f_date: date_str,
                f_deliv: date_str,
                f_ccode: "KH-ULV-202",
                f_cname: "Cửa hàng Tạp hóa Ánh Dương",
                f_ctax: "0102345678",
                f_caddr: "88 Cầu Giấy, Hà Nội",
                f_pcode: "ULV-SUNLIGHT-1KG",
                f_pname: "Nước rửa chén Sunlight Chanh 100 (Thùng 12 chai)",
                f_unit: "Thùng",
                f_qty: 12,
                f_promo: 0,
                f_price: 310000,
                f_disc: 60000,
                f_vat: 10,
                f_total: 3660000,
                f_scode: "SR-UL09",
                f_sname: "Nguyễn Minh Khôi",
            },
        ]

    if sup == "KIOTVIET":
        return [
            {
                f_order: f"KV-{target_date:%y%m%d}-001",
                f_date: date_str,
                f_deliv: date_str,
                f_ccode: "KH-KV-301",
                f_cname: "Đại lý Bách Hóa Toàn Thắng",
                f_ctax: "0312345678",
                f_caddr: "45 Lê Văn Sỹ, Phường 13, Quận 3, TP.HCM",
                f_pcode: "SP-KV-1001",
                f_pname: "Dầu ăn Simply Canola 1L (Thùng 12 chai)",
                f_unit: "Thùng",
                f_qty: 15,
                f_promo: 1,
                f_price: 610000,
                f_disc: 150000,
                f_vat: 8,
                f_total: 9000000,
                f_scode: "NV-KV01",
                f_sname: "Trần Văn Bình",
            },
            {
                f_order: f"KV-{target_date:%y%m%d}-002",
                f_date: date_str,
                f_deliv: date_str,
                f_ccode: "KH-KV-302",
                f_cname: "Hộ kinh doanh Mai Anh",
                f_ctax: "0109988776",
                f_caddr: "12 Kim Mã, Ba Đình, Hà Nội",
                f_pcode: "SP-KV-1002",
                f_pname: "Gạo ST25 Ông Cua Túi 5kg",
                f_unit: "Túi",
                f_qty: 30,
                f_promo: 0,
                f_price: 195000,
                f_disc: 0,
                f_vat: 5,
                f_total: 5850000,
                f_scode: "NV-KV02",
                f_sname: "Hoàng Thị Mai",
            },
        ]

    if sup == "NAZZY":
        return [
            {
                f_order: "26113337",
                f_date: date_str,
                f_deliv: date_str,
                f_ccode: "10129223",
                f_cname: "Võ Hạ",
                f_ctax: "040076033328",
                f_caddr: "Số nhà 224, khối Hòa Bắc, Xã Tương Dương, Nghệ An",
                f_pcode: "323105",
                f_pname: "Bánh Marshmallow Phủ Sô Cô La Nextar 392g",
                f_unit: "Thùng",
                f_qty: 1,
                f_promo: 0,
                f_price: 328000,
                f_disc: 24000,
                f_vat: 8,
                f_total: 304000,
                f_scode: "BH001",
                f_sname: "Giao hàng",
            },
            {
                f_order: "26113337",
                f_date: date_str,
                f_deliv: date_str,
                f_ccode: "10129223",
                f_cname: "Võ Hạ",
                f_ctax: "040076033328",
                f_caddr: "Số nhà 224, khối Hòa Bắc, Xã Tương Dương, Nghệ An",
                f_pcode: "320029",
                f_pname: "Bánh kem xốp phô mai-Richeese Nabati Cheese Cream Wafer 330g",
                f_unit: "Thùng",
                f_qty: 1,
                f_promo: 0,
                f_price: 240000,
                f_disc: 24000,
                f_vat: 8,
                f_total: 216000,
                f_scode: "BH001",
                f_sname: "Giao hàng",
            },
            {
                f_order: "26113338",
                f_date: date_str,
                f_deliv: date_str,
                f_ccode: "10129224",
                f_cname: "Lam Giang",
                f_ctax: "040191033257",
                f_caddr: "Số 212 Khối Hòa Nam, Xã Tương Dương, Nghệ An",
                f_pcode: "320935",
                f_pname: "Bánh Xốp Nhân Kem Goguma - Nabati Goguma Cream Wafer 110g",
                f_unit: "Thùng",
                f_qty: 3,
                f_promo: 0,
                f_price: 209712,
                f_disc: 77136,
                f_vat: 8,
                f_total: 552000,
                f_scode: "BH001",
                f_sname: "Giao hàng",
            },
        ]

    return [
        {
            f_order: f"{sup}-{target_date:%y%m%d}-001",
            f_date: date_str,
            f_deliv: date_str,
            f_ccode: f"KH-{sup}-001",
            f_cname: f"Đại lý Phân Phối {config.supplier_name}",
            f_ctax: "0106688999",
            f_caddr: "Khu Đô Thị Mới, Quận Cầu Giấy, Hà Nội",
            f_pcode: f"{sup}-SKU-01",
            f_pname: f"Sản phẩm tiêu chuẩn {config.supplier_name} Loại 1",
            f_unit: "Thùng",
            f_qty: 10,
            f_promo: 1,
            f_price: 350000,
            f_disc: 50000,
            f_vat: 8,
            f_total: 3450000,
            f_scode: "NV01",
            f_sname: "Nhân viên kinh doanh",
        }
    ]


def parse_excel_with_dynamic_mapping(
    file_bytes: bytes,
    config: DistributorSupplierConfig,
    distributor_code: str | None = None,
) -> list[CanonicalOrder]:
    """Đọc file Excel có cấu trúc cột bất kỳ của Nhà cung cấp và chuyển đổi qua DynamicFieldMapper."""
    wb = load_workbook(BytesIO(file_bytes), data_only=True)
    sheet = wb.active
    rows_iter = list(sheet.iter_rows(values_only=True))
    if not rows_iter:
        return []
    headers = [str(cell).strip() if cell is not None else f"COL_{i}" for i, cell in enumerate(rows_iter[0])]
    raw_rows: list[dict[str, Any]] = []
    for row_vals in rows_iter[1:]:
        if not any(v is not None and str(v).strip() != "" for v in row_vals):
            continue
        raw_rows.append(dict(zip(headers, row_vals)))

    return DynamicFieldMapper.transform_rows_to_canonical(
        raw_rows=raw_rows,
        supplier_code=config.supplier_code,
        field_mapping=config.field_mapping or {},
        distributor_code=distributor_code,
    )

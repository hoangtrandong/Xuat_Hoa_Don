"""HTTP Client tích hợp trực tiếp API Hóa đơn Điện tử IntrustDSS E-Invoice.

Tài liệu tham khảo: docs/intrust_einvoice_api.md
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

DEFAULT_INTRUST_API_URL = "https://api-deveinvoice.intrustdss.xyz/integrate/partner"
LEGACY_INTRUST_API_PATH = "/public"
PARTNER_INTRUST_API_PATH = "/integrate/partner"

# Đường dẫn endpoint theo bộ API: partner (/integrate/partner) hoặc legacy (/public/v1)
_PARTNER_PATHS = {
    "login": "/login",
    "templates": "/templates",
    "export": "/invoices/export",
    "export_draft": "/invoices/export-draft",
    "by_other_ids": "/invoices/get-by-other-ids",
    "business_info": "/customers/business-info",
    "preview": "/invoices/preview",
}
_LEGACY_PATHS = {
    "login": "/v1/login",
    "templates": "/v1/getTemplate",
    "export": "/v1/exportInvoice",
    "export_draft": "/v1/exportInvoiceDraft",
    "by_other_ids": "/v1/getInvoiceByOtherIds",
    "business_info": "/v1/getBusinessInfo",
    "preview": "/v1/previewInvoice",
}


def _normalize_base_url(raw: str | None) -> str:
    """URL chỉ có host (không path) được hiểu là bộ API partner."""
    url = ((raw or "").strip() or DEFAULT_INTRUST_API_URL).rstrip("/")
    scheme_end = url.find("://")
    if scheme_end != -1 and "/" not in url[scheme_end + 3 :]:
        url += PARTNER_INTRUST_API_PATH
    return url

# Cache access_token theo (base_url, taxcode, username) -> (access_token, expires_at_monotonic)
_TOKEN_CACHE: dict[tuple[str, str, str], tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()

# Phụ lục 8: Danh mục trạng thái người nộp thuế (IntrustDSS v1.2)
TAXPAYER_STATUS_LABELS: dict[str, str] = {
    "00": "NNT đã được cấp MST",
    "01": "NNT ngừng hoạt động và đã hoàn thành thủ tục chấm dứt hiệu lực MST",
    "02": "NNT đã chuyển cơ quan thuế quản lý",
    "03": "NNT ngừng hoạt động nhưng chưa hoàn thành thủ tục chấm dứt hiệu lực MST",
    "04": "NNT đang hoạt động (HKD/CNKD chưa đủ thông tin đăng ký thuế)",
    "05": "NNT tạm ngừng hoạt động, kinh doanh",
    "06": "NNT không hoạt động tại địa chỉ đã đăng ký",
    "07": "NNT chờ làm thủ tục phá sản",
    "09": "NNT chờ xác minh tình trạng hoạt động tại địa chỉ đã đăng ký",
    "10": "MST chờ cập nhật thông tin số định danh cá nhân",
}


class IntrustEInvoiceError(RuntimeError):
    """Lỗi trả về từ cổng API IntrustDSS E-Invoice."""

    def __init__(
        self,
        message: str,
        code: str | None = None,
        raw_response: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.raw_response = raw_response or {}


def map_intrust_status_to_internal(provider_status: str | None, default_status: str = "ISSUED") -> str:
    """Ánh xạ trạng thái hóa đơn IntrustDSS (Phụ lục 1) sang trạng thái nội bộ của DMS."""
    normalized = (provider_status or "").strip().upper()
    if not normalized:
        return default_status
    if normalized == "GHI_TAM":
        return "DRAFT"
    if normalized in {"DA_CAP", "DA_TIEP_NHAN"}:
        return "SIGNED"
    if normalized in {"CHUA_GUI_CQT", "DA_GUI_CQT"}:
        return "ISSUED"
    if normalized in {"KHONG_TIEP_NHAN", "KHONG_DU_DK_CAP_MA", "GUI_LOI"}:
        return "ERROR"
    return default_status


class IntrustEInvoiceClient:
    """Client HTTP thuần (httpx) gọi các endpoint IntrustDSS E-Invoice v1."""

    def __init__(
        self,
        taxcode: str,
        username: str,
        password: str,
        base_url: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.taxcode = (taxcode or "").strip()
        self.username = (username or "").strip()
        self.password = password or ""
        self.base_url = _normalize_base_url(base_url)
        self.is_legacy = LEGACY_INTRUST_API_PATH in self.base_url and "/integrate" not in self.base_url
        self._paths = _LEGACY_PATHS if self.is_legacy else _PARTNER_PATHS
        self.timeout = timeout

        if not self.taxcode:
            raise IntrustEInvoiceError("Thiếu mã số thuế (taxcode) để kết nối IntrustDSS E-Invoice.")
        if not self.username or not self.password:
            raise IntrustEInvoiceError("Thiếu tài khoản hoặc mật khẩu đăng nhập IntrustDSS E-Invoice.")

    @property
    def _cache_key(self) -> tuple[str, str, str]:
        return (self.base_url, self.taxcode, self.username)

    def _invalidate_token(self) -> None:
        with _TOKEN_LOCK:
            _TOKEN_CACHE.pop(self._cache_key, None)

    def login(self, force_refresh: bool = False) -> str:
        """Đăng nhập lấy access_token (có cache theo expires_in)."""
        if not force_refresh:
            with _TOKEN_LOCK:
                cached = _TOKEN_CACHE.get(self._cache_key)
                if cached and cached[1] > time.monotonic():
                    return cached[0]

        url = f"{self.base_url}{self._paths['login']}"
        body: dict[str, Any] = {"username": self.username, "password": self.password}
        if self.is_legacy:
            # Server legacy đọc "tax_code" (tài liệu ghi "taxcode") -> gửi cả hai.
            body["tax_code"] = self.taxcode
            body["taxcode"] = self.taxcode
        headers = {"Content-Type": "application/json; charset=UTF-8"}

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise IntrustEInvoiceError(f"Không thể kết nối cổng IntrustDSS ({url}): {exc}") from exc

        try:
            payload = resp.json()
        except ValueError as exc:
            raise IntrustEInvoiceError(
                f"Phản hồi đăng nhập IntrustDSS không hợp lệ (HTTP {resp.status_code})."
            ) from exc

        if resp.status_code >= 400 or str(payload.get("status") or "").lower() != "success":
            code = str(payload.get("code") or "")
            msg = str(payload.get("message") or f"Đăng nhập IntrustDSS thất bại (HTTP {resp.status_code}).")
            raise IntrustEInvoiceError(f"[{code}] {msg}" if code else msg, code=code, raw_response=payload)

        data = payload.get("data") or {}
        token = str(data.get("access_token") or "").strip()
        if not token:
            raise IntrustEInvoiceError("IntrustDSS không trả về access_token.", raw_response=payload)

        expires_in = int(data.get("expires_in") or 28800)
        ttl = max(60, expires_in - 120)
        with _TOKEN_LOCK:
            _TOKEN_CACHE[self._cache_key] = (token, time.monotonic() + ttl)
        return token

    def _post_authed(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Gửi POST request có Bearer token + taxcode; tự động refresh token 1 lần nếu gặp IWE008/401."""
        url = f"{self.base_url}{path}"

        for attempt in range(2):
            token = self.login(force_refresh=(attempt == 1))
            headers = {
                "Content-Type": "application/json; charset=UTF-8",
                "taxcode": self.taxcode,
                "Authorization": f"Bearer {token}",
            }
            try:
                with httpx.Client(timeout=self.timeout) as client:
                    resp = client.post(url, json=body if body is not None else {}, headers=headers)
            except httpx.HTTPError as exc:
                raise IntrustEInvoiceError(f"Lỗi kết nối IntrustDSS ({path}): {exc}") from exc

            try:
                payload = resp.json()
            except ValueError as exc:
                raise IntrustEInvoiceError(
                    f"Phản hồi IntrustDSS ({path}) không phải JSON hợp lệ (HTTP {resp.status_code})."
                ) from exc

            code = str(payload.get("code") or "")
            status_str = str(payload.get("status") or "").lower()
            if (resp.status_code == 401 or code == "IWE008") and attempt == 0:
                self._invalidate_token()
                continue

            if resp.status_code >= 400 or status_str != "success":
                msg = str(payload.get("message") or f"Lỗi gọi API IntrustDSS {path} (HTTP {resp.status_code}).")
                extra_detail = payload.get("data") or payload.get("errors") or payload.get("error")
                logger.warning(
                    "IntrustDSS API error path=%s http=%s taxcode=%s code=%s message=%s raw_response=%s",
                    path,
                    resp.status_code,
                    self.taxcode,
                    code,
                    msg,
                    json.dumps(payload, ensure_ascii=False)[:1500],
                )
                full_msg = f"[{code}] {msg}" if code else msg
                if extra_detail:
                    detail_str = (
                        json.dumps(extra_detail, ensure_ascii=False)
                        if not isinstance(extra_detail, str)
                        else extra_detail
                    )
                    if detail_str and detail_str not in ("{}", "[]", "null"):
                        full_msg = f"{full_msg} — Chi tiết: {detail_str[:400]}"
                raise IntrustEInvoiceError(full_msg, code=code, raw_response=payload)

            return payload

        raise IntrustEInvoiceError(f"Không thể xác thực lại với IntrustDSS cho {path}.")

    def get_templates(self) -> list[dict[str, Any]]:
        """Gọi API lấy danh sách mẫu (getTemplate/templates) mẫu số & ký hiệu hóa đơn."""
        payload = self._post_authed(self._paths["templates"], body={})
        data = payload.get("data")
        if isinstance(data, list):
            return data
        return []

    def export_invoice(self, invoice_payload: dict[str, Any]) -> dict[str, Any]:
        """Gọi POST /v1/exportInvoice để phát hành hóa đơn trực tiếp."""
        return self._post_authed(self._paths["export"], body=invoice_payload)

    def export_invoice_draft(self, invoice_payload: dict[str, Any]) -> dict[str, Any]:
        """Gọi POST /v1/exportInvoiceDraft để tạo hóa đơn ghi tạm (nháp)."""
        return self._post_authed(self._paths["export_draft"], body=invoice_payload)

    def get_invoices_by_other_ids(
        self,
        other_ids: list[str],
        xml_type: int | None = None,
    ) -> list[dict[str, Any]]:
        """Gọi POST /v1/getInvoiceByOtherIds để tra cứu trạng thái hóa đơn theo other_id."""
        clean_ids = [str(item).strip() for item in other_ids if str(item).strip()]
        if not clean_ids:
            return []

        invoice_body: dict[str, Any] = {"other_ids": clean_ids}
        if xml_type is not None:
            invoice_body["xml_type"] = xml_type

        payload = self._post_authed(self._paths["by_other_ids"], body={"invoice": invoice_body})
        data = payload.get("data") or {}
        invoices = data.get("invoices")
        if isinstance(invoices, list):
            return invoices
        return []

    def lookup_business_info(self, buyer_tax_code: str) -> dict[str, Any]:
        """Gọi POST /integrate/partner/customers/business-info để tra cứu thông tin người nộp thuế theo MST."""
        clean_code = (buyer_tax_code or "").strip()
        if not clean_code:
            raise IntrustEInvoiceError("Vui lòng nhập mã số thuế cần tra cứu.")

        payload = self._post_authed(
            self._paths["business_info"],
            body={"tax_code": clean_code, "taxcode": clean_code},
        )
        raw_data = payload.get("data")
        info: dict[str, Any] = {}
        if isinstance(raw_data, list) and raw_data and isinstance(raw_data[0], dict):
            info = raw_data[0]
        elif isinstance(raw_data, dict):
            info = raw_data

        def _pick(*keys: str) -> str:
            for k in keys:
                val = info.get(k)
                if val is not None and str(val).strip():
                    return str(val).strip()
            return ""

        status_code = _pick("status", "trang_thai")
        return {
            "tax_code": _pick("tax_code", "taxcode", "mst", "code") or clean_code,
            "company_name": _pick("company_name", "name", "customer_name", "ten_nnt", "title"),
            "address": _pick("address", "buyer_address", "dia_chi"),
            "status": status_code,
            "status_label": TAXPAYER_STATUS_LABELS.get(status_code, status_code),
            "raw_data": info,
        }

    def preview_invoice(self, invoice_payload: dict[str, Any]) -> dict[str, Any]:
        """Gọi POST /integrate/partner/invoices/preview để xem trước hóa đơn dạng PDF (base64)."""
        payload = self._post_authed(self._paths["preview"], body=invoice_payload)
        raw_data = payload.get("data")

        pdf_obj: dict[str, Any] = {}
        file_content = ""
        file_name = "invoice_preview.pdf"
        if isinstance(raw_data, list) and raw_data:
            first = raw_data[0] if isinstance(raw_data[0], dict) else {}
            inv = first.get("invoice") if isinstance(first.get("invoice"), dict) else first
            if isinstance(inv, dict):
                if isinstance(inv.get("pdf_file"), dict):
                    pdf_obj = inv["pdf_file"]
                elif isinstance(inv.get("pdf_file"), str):
                    file_content = inv["pdf_file"].strip()
                elif inv.get("file_content"):
                    file_content = str(inv.get("file_content") or "").strip()
        elif isinstance(raw_data, dict):
            inv = raw_data.get("invoice") if isinstance(raw_data.get("invoice"), dict) else raw_data
            if isinstance(inv, dict):
                if isinstance(inv.get("pdf_file"), dict):
                    pdf_obj = inv["pdf_file"]
                elif isinstance(inv.get("pdf_file"), str):
                    file_content = inv["pdf_file"].strip()
                elif inv.get("file_content"):
                    file_content = str(inv.get("file_content") or "").strip()

        if pdf_obj:
            file_content = str(pdf_obj.get("file_content") or "").strip() or file_content
            file_name = str(pdf_obj.get("file_name") or file_name).strip()
        if not file_content:
            raw_snippet = json.dumps(payload, ensure_ascii=False)[:400]
            logger.warning("IntrustDSS preview returned empty file_content: %s", raw_snippet)
            raise IntrustEInvoiceError(
                f"IntrustDSS không trả về nội dung file PDF xem trước (file_content rỗng). Phản hồi: {raw_snippet}",
                raw_response=payload,
            )

        return {
            "file_name": file_name,
            "file_content": file_content,
            "raw_response": payload,
        }

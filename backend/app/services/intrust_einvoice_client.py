"""HTTP Client tích hợp trực tiếp API Hóa đơn Điện tử IntrustDSS E-Invoice.

Tài liệu tham khảo: docs/intrust_einvoice_api.md
"""

from __future__ import annotations

import threading
import time
from typing import Any

import httpx

DEFAULT_INTRUST_API_URL = "https://api-deveinvoice.intrustdss.xyz/public"

# Cache access_token theo (base_url, taxcode, username) -> (access_token, expires_at_monotonic)
_TOKEN_CACHE: dict[tuple[str, str, str], tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()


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
        self.base_url = ((base_url or "").strip() or DEFAULT_INTRUST_API_URL).rstrip("/")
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
        """Gọi POST /v1/login lấy access_token (có cache theo expires_in)."""
        if not force_refresh:
            with _TOKEN_LOCK:
                cached = _TOKEN_CACHE.get(self._cache_key)
                if cached and cached[1] > time.monotonic():
                    return cached[0]

        url = f"{self.base_url}/v1/login"
        body = {
            # Server dev thực tế đọc "tax_code" (tài liệu ghi "taxcode") -> gửi cả hai.
            "tax_code": self.taxcode,
            "taxcode": self.taxcode,
            "username": self.username,
            "password": self.password,
        }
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
                raise IntrustEInvoiceError(f"[{code}] {msg}" if code else msg, code=code, raw_response=payload)

            return payload

        raise IntrustEInvoiceError(f"Không thể xác thực lại với IntrustDSS cho {path}.")

    def get_templates(self) -> list[dict[str, Any]]:
        """Gọi POST /v1/getTemplate lấy danh sách mẫu số & ký hiệu hóa đơn."""
        payload = self._post_authed("/v1/getTemplate", body={})
        data = payload.get("data")
        if isinstance(data, list):
            return data
        return []

    def export_invoice(self, invoice_payload: dict[str, Any]) -> dict[str, Any]:
        """Gọi POST /v1/exportInvoice để phát hành hóa đơn trực tiếp."""
        return self._post_authed("/v1/exportInvoice", body=invoice_payload)

    def export_invoice_draft(self, invoice_payload: dict[str, Any]) -> dict[str, Any]:
        """Gọi POST /v1/exportInvoiceDraft để tạo hóa đơn ghi tạm (nháp)."""
        return self._post_authed("/v1/exportInvoiceDraft", body=invoice_payload)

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

        payload = self._post_authed("/v1/getInvoiceByOtherIds", body={"invoice": invoice_body})
        data = payload.get("data") or {}
        invoices = data.get("invoices")
        if isinstance(invoices, list):
            return invoices
        return []

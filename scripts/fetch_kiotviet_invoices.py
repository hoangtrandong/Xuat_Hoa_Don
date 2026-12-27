#!/usr/bin/env python3
"""Fetch KiotViet invoices through the retail web API."""

import argparse
import csv
import json
import os
import sys
from datetime import date, timedelta
from getpass import getpass
from pathlib import Path
from typing import Any

import httpx


API_BASE = "https://api-man1.kiotviet.vn"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Dang nhap KiotViet va tai danh sach hoa don san pham."
    )
    parser.add_argument("--retailer", default=os.getenv("KIOTVIET_RETAILER", "npploithien01"))
    parser.add_argument("--username", default=os.getenv("KIOTVIET_USERNAME", ""))
    parser.add_argument("--password", default=os.getenv("KIOTVIET_PASSWORD", ""))
    parser.add_argument("--cookie", default=os.getenv("KIOTVIET_COOKIE", ""))
    parser.add_argument("--bearer-token", default=os.getenv("KIOTVIET_BEARER_TOKEN", ""))
    parser.add_argument("--top", type=int, default=15)
    parser.add_argument("--period", default="lastmonth", help="Mặc định lấy tháng trước.")
    parser.add_argument("--from-date", default=None, help="Ngày bắt đầu khi dùng khoảng tùy chỉnh.")
    parser.add_argument("--to-date", default=None, help="Ngày kết thúc khi dùng khoảng tùy chỉnh.")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument(
        "--include-details",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Tải chi tiết mặt hàng từng hóa đơn (mặc định bật).",
    )
    parser.add_argument("--branch-id", default=os.getenv("KIOTVIET_BRANCH_ID", "1332852"))
    return parser.parse_args()


def normalize_retailer_and_username(retailer: str, username: str) -> tuple[str, str]:
    username = username.strip()
    retailer = retailer.strip().lower().strip("/")
    if "/" in username:
        retailer, username = (part.strip() for part in username.split("/", 1))
        retailer = retailer.lower()
    elif "@" in username and not username.lower().endswith(".com"):
        username, retailer = (part.strip() for part in username.split("@", 1))
        retailer = retailer.lower()
    if not retailer or not username:
        raise RuntimeError("Can cung cap retailer va username.")
    return retailer, username


def extract_login_error(payload: dict[str, Any]) -> str:
    for key in ("error", "Error", "message", "Message"):
        value = payload.get(key)
        if value:
            return str(value)
    return "Ten dang nhap hoac mat khau khong hop le."


def login(client: httpx.Client, retailer: str, username: str, password: str) -> tuple[str, str | None]:
    headers = {
        "Retailer": retailer,
        "Origin": f"https://{retailer}.kiotviet.vn",
        "Referer": f"https://{retailer}.kiotviet.vn/",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    check = client.get(f"{API_BASE}/api/account/checklogin?key=", headers=headers)
    if check.status_code != 200:
        raise RuntimeError(f"Khong khoi tao duoc phien KiotViet: HTTP {check.status_code}")
    try:
        check_payload = check.json()
    except Exception:
        check_payload = {}
    if isinstance(check_payload, dict):
        model = check_payload.get("model")
        model = model if isinstance(model, dict) else {}
        if check_payload.get("ShowCaptcha") or model.get("ShowCaptcha"):
            raise RuntimeError(
                "KiotViet yeu cau Captcha. Chuong trinh can Cookie phien da dang nhap hoac luong OTP."
            )

    payloads = [
        {"model": {"UserName": username, "Password": password, "RememberMe": True}},
        {"UserName": username, "Password": password, "RememberMe": True},
    ]
    payload_result: dict[str, Any] | None = None
    last_error = ""

    for payload in payloads:
        response = client.post(f"{API_BASE}/api/account/login", json=payload, headers=headers)
        if response.status_code != 200:
            last_error = f"HTTP {response.status_code}: {response.text[:300]}"
            continue
        try:
            payload_result = response.json()
        except Exception:
            last_error = "KiotViet khong tra ve JSON dang nhap."
            continue
        if not isinstance(payload_result, dict):
            last_error = "Phan hoi dang nhap khong hop le."
            continue

        model = payload_result.get("model")
        model = model if isinstance(model, dict) else {}
        challenge_data = {**payload_result, **model}
        challenge_keys = (
            "otpRequired", "OtpRequired", "requireOtp", "RequireOtp",
            "twoFactorRequired", "TwoFactorRequired",
            "verificationRequired", "VerificationRequired",
            "showOtp", "ShowOtp",
        )
        if (
            any(challenge_data.get(key) is True for key in challenge_keys)
            or challenge_data.get("isOTPVerifcationRequired") is True
            or challenge_data.get("isForce2FAFlow") is True
        ):
            raise RuntimeError(
                "KiotViet yêu cầu OTP/2FA cho phiên HTTP này; đăng nhập bằng mật khẩu chưa đủ. "
                "Hãy hoàn tất OTP trên web rồi cung cấp Bearer token phiên bằng --bearer-token "
                "hoặc KIOTVIET_BEARER_TOKEN."
            )

        if model.get("ShowCaptcha") or model.get("showCaptcha"):
            raise RuntimeError("KiotViet yeu cau Captcha.")
        if not payload_result.get("error") and not payload_result.get("Error"):
            nested = payload_result.get("Data") or payload_result.get("data")
            if isinstance(nested, dict):
                payload_result = {**payload_result, **nested}
            break
        last_error = extract_login_error(payload_result)
    else:
        raise RuntimeError(f"Dang nhap that bai: {last_error or 'Thong tin khong hop le'}")

    if not payload_result:
        raise RuntimeError(f"Dang nhap that bai: {last_error}")

    cookie_parts = [f"{name}={value}" for name, value in client.cookies.items() if value]
    token = ""
    for key in ("Token", "token", "AccessToken", "accessToken", "BearerToken", "bearerToken"):
        value = payload_result.get(key)
        if value:
            token = str(value).strip()
            break
    if not token:
        try:
            session_check = client.get(f"{API_BASE}/api/account/checklogin?key=", headers=headers)
            if session_check.status_code == 200:
                token = find_bearer_token(session_check.json())
        except Exception:
            pass
    if not cookie_parts and not token:
        raise RuntimeError("Dang nhap thanh cong nhung khong nhan duoc cookie hoac token.")
    return "; ".join(cookie_parts), token or None


def extract_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []

    for key in ("Data", "data", "invoices", "orders", "rows"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def remove_invoice_summary_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if row.get("Code") or row.get("PurchaseDate")]


def build_invoice_list_request(
    *,
    branch_id: str,
    period: str,
    top: int,
    skip: int,
    from_date: str | None = None,
    to_date: str | None = None,
) -> tuple[list[tuple[str, str]], dict[str, Any]]:
    custom_range = bool(from_date or to_date)
    if custom_range and (not from_date or not to_date):
        raise ValueError("Cần truyền đồng thời --from-date và --to-date.")
    next_day = None
    if custom_range:
        period = "other"
        next_day = (date.fromisoformat(str(to_date)) + timedelta(days=1)).isoformat()

    filters: dict[str, Any] = {
        "BranchIds": [int(branch_id)] if branch_id else [],
        "PriceBookIds": [],
        "FromDate": f"{from_date}T00:00:00" if custom_range else None,
        "ToDate": f"{next_day}T00:00:00" if custom_range else None,
        "FromDateStr": None,
        "ToDateStr": None,
        "TimeRange": period,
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

    if custom_range:
        invoice_filter = (
            f"(PurchaseDate ge datetime'{from_date}T00:00:00' "
            f"and PurchaseDate lt datetime'{next_day}T00:00:00' "
            "and (UsingCod eq 0 or UsingCod eq null))"
        )
    else:
        invoice_filter = (
            f"(PurchaseDate eq '{period}' "
            "and (UsingCod eq 0 or UsingCod eq null))"
        )

    includes = [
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
    ]
    params = [("format", "json")]
    params.extend(("Includes", include) for include in includes)
    params.extend(
        [
            ("ForSummaryRow", "true"),
            ("UsingTotalApi", "true"),
            ("UsingStoreProcedure", "false"),
        ]
    )
    body = {
        "$inlinecount": "allpages",
        "$format": "json",
        "ExpectedDeliveryFilterType": "alltime",
        "FiltersForOrm": json.dumps(filters, separators=(",", ":")),
        "InvoiceStatus": "[1]",
        "$top": top,
        "$skip": skip,
        "$filter": invoice_filter,
    }
    return params, body


def find_bearer_token(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("BearerToken", "bearerToken", "AccessToken", "accessToken", "Token", "token"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for value in payload.values():
            token = find_bearer_token(value)
            if token:
                return token
    elif isinstance(payload, list):
        for value in payload:
            token = find_bearer_token(value)
            if token:
                return token
    return ""


def flatten_invoice(invoice: dict[str, Any]) -> list[dict[str, Any]]:
    details = (
        invoice.get("InvoiceDetails")
        or invoice.get("invoiceDetails")
        or invoice.get("OrderDetails")
        or invoice.get("orderDetails")
        or []
    )
    if not isinstance(details, list) or not details:
        return [invoice]

    result = []
    for detail in details:
        if not isinstance(detail, dict):
            continue
        merged = {key: value for key, value in invoice.items() if not isinstance(value, (dict, list))}
        merged.update(detail)
        result.append(merged)
    return result


def write_outputs(
    output_dir: Path,
    retailer: str,
    from_date: str,
    to_date: str,
    invoices: list[dict[str, Any]],
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = date.today().isoformat()
    json_path = output_dir / f"kiotviet_invoices_{retailer}_{stamp}.json"
    csv_path = output_dir / f"kiotviet_invoices_{retailer}_{stamp}.csv"

    json_path.write_text(
        json.dumps(invoices, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    rows = []
    for invoice in invoices:
        rows.extend(flatten_invoice(invoice))
    fieldnames = sorted({key for row in rows for key in row.keys()})
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key) for key in fieldnames})

    return json_path, csv_path


def main() -> int:
    args = parse_args()
    retailer = args.retailer
    username = args.username
    password = args.password
    cookie = args.cookie.strip()
    token = args.bearer_token.strip().removeprefix("Bearer ").strip()
    if args.top < 1:
        print("Loi: --top phai lon hon 0.", file=sys.stderr)
        return 2

    if not token and not cookie and not username:
        username = input("Ten dang nhap (ma cua hang/TenDangNhap): ").strip()
    if not token and not cookie and not password:
        password = getpass("Mat khau KiotViet: ")

    try:
        if "/" in username:
            retailer, username = normalize_retailer_and_username(retailer, username)
        elif not cookie:
            retailer, username = normalize_retailer_and_username(retailer, username)
        elif not retailer:
            raise RuntimeError("Can cung cap retailer khi dang dung Cookie.")
    except RuntimeError as exc:
        print(f"Loi: {exc}", file=sys.stderr)
        return 2

    headers = {
        "Accept": "application/json",
        "Retailer": retailer,
        "Origin": f"https://{retailer}.kiotviet.vn",
        "Referer": f"https://{retailer}.kiotviet.vn/",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
    }
    with httpx.Client(timeout=30.0, follow_redirects=True) as client:
        if not token and not cookie:
            try:
                cookie, token = login(client, retailer, username, password)
            except RuntimeError as exc:
                print(f"Loi dang nhap: {exc}", file=sys.stderr)
                return 3

        if cookie:
            headers["Cookie"] = cookie
        if token:
            headers["Authorization"] = f"Bearer {token}"
        else:
            print(
                "Loi: API KiotViet yêu cầu Bearer token của phiên đã xác thực; "
                "Cookie đăng nhập đơn thuần không đủ. Hãy truyền --bearer-token.",
                file=sys.stderr,
            )
            return 3

        if args.branch_id:
            try:
                int(args.branch_id)
            except ValueError:
                print("Loi: --branch-id phai la so nguyen.", file=sys.stderr)
                return 2
            headers["BranchId"] = str(args.branch_id)
        headers["X-RETAILER-CODE"] = retailer

        detail_base_url = f"{API_BASE}/api/invoices"
        invoices: list[dict[str, Any]] = []
        skip = 0
        while True:
            try:
                params, body = build_invoice_list_request(
                    branch_id=args.branch_id,
                    period=args.period,
                    top=args.top,
                    skip=skip,
                    from_date=args.from_date,
                    to_date=args.to_date,
                )
            except ValueError as exc:
                print(f"Loi tham so loc: {exc}", file=sys.stderr)
                return 2
            try:
                response = client.post(
                    f"{detail_base_url}/list",
                    params=params,
                    json=body,
                    headers={**headers, "Content-Type": "application/json"},
                )
            except httpx.HTTPError as exc:
                print(f"Loi ket noi khi lay danh sach hoa don: {exc}", file=sys.stderr)
                return 4
            if response.status_code != 200:
                print(
                    f"Loi lay danh sach hoa don: HTTP {response.status_code}: "
                    f"{response.text[:500]}",
                    file=sys.stderr,
                )
                return 4
            try:
                page_rows = remove_invoice_summary_rows(extract_list(response.json()))
            except Exception as exc:
                print(f"Loi phan tich response hoa don: {exc}", file=sys.stderr)
                return 5
            invoices.extend(page_rows)
            print(f"Da tai {len(invoices)} hoa don...", file=sys.stderr)
            if len(page_rows) < args.top:
                break
            skip += args.top

        if args.include_details:
            for index, invoice in enumerate(invoices, start=1):
                invoice_id = invoice.get("Id") or invoice.get("id")
                if not invoice_id:
                    raise RuntimeError("Hoa don tra ve khong co Id de tai chi tiet.")
                try:
                    detail = client.get(
                        f"{detail_base_url}/{invoice_id}",
                        params={"format": "json"},
                        headers=headers,
                    )
                except httpx.HTTPError as exc:
                    print(
                        f"Loi ket noi khi tai chi tiet hoa don {index}/{len(invoices)}: {exc}",
                        file=sys.stderr,
                    )
                    return 5
                if detail.status_code != 200:
                    raise RuntimeError(
                        f"Khong tai duoc chi tiet hoa don {index}/{len(invoices)} "
                        f"(HTTP {detail.status_code})."
                    )
                try:
                    detail_payload = detail.json()
                except Exception as exc:
                    raise RuntimeError(
                        f"Response chi tiet hoa don {index}/{len(invoices)} khong phai JSON."
                    ) from exc
                if not isinstance(detail_payload, dict):
                    raise RuntimeError(
                        f"Response chi tiet hoa don {index}/{len(invoices)} khong dung dinh dang."
                    )
                invoice.update(detail_payload)
                if index % 25 == 0:
                    print(f"Da tai chi tiet {index}/{len(invoices)} hoa don...", file=sys.stderr)

    if not invoices:
        print("Khong co hoa don trong khoang thoi gian da chon.")
        return 6

    json_path, csv_path = write_outputs(
        Path(args.output_dir),
        retailer,
        args.from_date or args.period,
        args.to_date or args.period,
        invoices,
    )
    line_count = sum(len(flatten_invoice(invoice)) for invoice in invoices)
    print(f"Da tai: {len(invoices)} hoa don, {line_count} dong hang")
    print(f"JSON: {json_path}")
    print(f"CSV:  {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

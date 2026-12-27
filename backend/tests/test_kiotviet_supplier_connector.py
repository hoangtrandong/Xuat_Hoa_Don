import json
from datetime import date
from types import SimpleNamespace

import pytest

from app.services import supplier_connectors
from app.services.supplier_connectors import (
    DynamicFieldMapper,
    RestApiSupplierConnector,
    SUPPLIER_FIELD_MAPPING_PRESETS,
    _fetch_kiotviet_invoice_rows,
    kiotviet_login_session,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload
        self.text = ""

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeCookies:
    def items(self):
        return [("ss-id", "session-id"), ("ss-pid", "session-pid")]


class FakeClient:
    def __init__(self, check_payload=None, login_payload=None):
        self.check_payload = check_payload or {}
        self.login_payload = login_payload or {}
        self.cookies = FakeCookies()
        self.post_payload = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, *args, **kwargs):
        return FakeResponse(payload=self.check_payload)

    def post(self, *args, **kwargs):
        self.post_payload = kwargs["json"]
        return FakeResponse(payload=self.login_payload)


def test_kiotviet_login_uses_nested_model_payload(monkeypatch):
    fake = FakeClient(
        check_payload={"model": {"RememberMe": True, "ShowCaptcha": False}},
        login_payload={"Token": "token-value"},
    )
    monkeypatch.setattr("app.services.supplier_connectors.httpx.Client", lambda *args, **kwargs: fake)

    cookie, token = kiotviet_login_session("shop-code", "username", "password")

    assert fake.post_payload == {
        "model": {"UserName": "username", "Password": "password", "RememberMe": True}
    }
    assert cookie == "ss-id=session-id; ss-pid=session-pid"
    assert token == "token-value"


@pytest.mark.parametrize("challenge_key", ["otpRequired", "OtpRequired", "requireOtp", "twoFactorRequired"])
def test_kiotviet_login_reports_otp_challenge(monkeypatch, challenge_key):
    fake = FakeClient(
        check_payload={"model": {"RememberMe": True, "ShowCaptcha": False}},
        login_payload={challenge_key: True},
    )
    monkeypatch.setattr("app.services.supplier_connectors.httpx.Client", lambda *args, **kwargs: fake)

    with pytest.raises(RuntimeError, match="OTP|2FA"):
        kiotviet_login_session("shop-code", "username", "password")


@pytest.mark.parametrize("challenge_key", ["isOTPVerifcationRequired", "isForce2FAFlow"])
def test_kiotviet_login_reports_native_2fa_flags(monkeypatch, challenge_key):
    fake = FakeClient(
        check_payload={"model": {"RememberMe": True, "ShowCaptcha": False}},
        login_payload={challenge_key: True},
    )
    monkeypatch.setattr("app.services.supplier_connectors.httpx.Client", lambda *args, **kwargs: fake)

    with pytest.raises(RuntimeError, match="Bearer token"):
        kiotviet_login_session("shop-code", "username", "password")


def test_kiotviet_login_reports_captcha_challenge(monkeypatch):
    fake = FakeClient(
        check_payload={"model": {"RememberMe": True, "ShowCaptcha": True}},
    )
    monkeypatch.setattr("app.services.supplier_connectors.httpx.Client", lambda *args, **kwargs: fake)

    with pytest.raises(RuntimeError, match="Captcha"):
        kiotviet_login_session("shop-code", "username", "password")


class FakeInvoiceApiClient:
    def __init__(self):
        self.list_requests = []
        self.detail_ids = []

    def post(self, url, *, params, json, headers):
        self.list_requests.append((url, params, json, headers))
        skip = json["$skip"]
        start_id = 1 if skip == 0 else 16
        count = 15 if skip == 0 else 1
        rows = [{"Id": -1, "Total": 1000}]
        rows.extend(
            {
                "Id": invoice_id,
                "Code": f"HD{invoice_id:03d}",
                "PurchaseDate": "2026-11-30T08:00:00",
                "CustomerName": "Khách hàng",
            }
            for invoice_id in range(start_id, start_id + count)
        )
        return FakeResponse(payload={"Data": rows})

    def get(self, url, *, params, headers):
        invoice_id = int(url.rsplit("/", 1)[-1])
        self.detail_ids.append(invoice_id)
        return FakeResponse(
            payload={
                "Id": invoice_id,
                "InvoiceDetails": [
                    {
                        "ProductCode": f"SP{invoice_id:03d}",
                        "ProductName": "Sản phẩm",
                        "Quantity": 2,
                    }
                ],
            }
        )


def test_fetch_kiotviet_invoice_rows_posts_pages_and_flattens_details():
    client = FakeInvoiceApiClient()

    rows = _fetch_kiotviet_invoice_rows(
        client,
        "shop-code",
        "session-token",
        date(2026, 11, 1),
        date(2026, 11, 30),
        [1332852],
        page_size=15,
    )

    assert len(rows) == 16
    assert rows[0]["Code"] == "HD001"
    assert rows[0]["ProductCode"] == "SP001"
    assert [request[2]["$skip"] for request in client.list_requests] == [0, 15]
    assert all(request[0].endswith("/api/invoices/list") for request in client.list_requests)
    assert all(request[3]["Authorization"] == "Bearer session-token" for request in client.list_requests)
    assert all(request[3]["Retailer"] == "shop-code" for request in client.list_requests)
    assert all(request[3]["BranchId"] == "1332852" for request in client.list_requests)
    filters = json.loads(client.list_requests[0][2]["FiltersForOrm"])
    assert filters["BranchIds"] == [1332852]
    assert filters["TimeRange"] == "other"
    assert filters["FromDate"] == "2026-11-01T00:00:00"
    assert filters["ToDate"] == "2026-12-01T00:00:00"
    assert client.list_requests[0][2]["$filter"] == (
        "(PurchaseDate ge datetime'2026-11-01T00:00:00' "
        "and PurchaseDate lt datetime'2026-12-01T00:00:00' "
        "and (UsingCod eq 0 or UsingCod eq null))"
    )
    assert len(client.detail_ids) == 16


def test_kiotviet_sample_limit_stops_pagination_and_detail_requests():
    client = FakeInvoiceApiClient()

    rows = _fetch_kiotviet_invoice_rows(
        client,
        "shop-code",
        "session-token",
        date(2026, 11, 1),
        date(2026, 11, 30),
        [],
        max_invoices=10,
    )

    assert len(rows) == 10
    assert len(client.list_requests) == 1
    assert len(client.detail_ids) == 10


def test_kiotviet_rows_map_to_dms_canonical_order_lines():
    rows = [
        {
            "Code": "HD001",
            "PurchaseDate": "2026-11-30T08:00:00",
            "CreatedDate": "2026-11-30T08:00:00",
            "CustomerCode": "KH001",
            "CustomerName": "Khách hàng",
            "ProductCode": "SP001",
            "ProductName": "Sản phẩm",
            "Unit": "Thùng",
            "Quantity": 2,
            "Price": 10000,
            "Discount": 1000,
            "Tax": 8,
            "SubTotal": 19000,
            "SoldById": 10,
            "SoldByGivenName": "Nhân viên",
        }
    ]

    orders = DynamicFieldMapper.transform_rows_to_canonical(
        raw_rows=rows,
        supplier_code="KIOTVIET",
        field_mapping=SUPPLIER_FIELD_MAPPING_PRESETS["KIOTVIET"]["field_mapping"],
        distributor_code="NPP001",
    )

    assert len(orders) == 1
    assert orders[0].order_number == "HD001"
    assert orders[0].customer_code == "KH001"
    assert len(orders[0].items) == 1
    assert orders[0].items[0].product_code == "SP001"
    assert orders[0].items[0].quantity == 2
    assert orders[0].items[0].line_total == 19000


def test_kiotviet_walkin_customer_keeps_empty_code_and_khach_le_name():
    rows = [
        {
            "Code": "HD636793",
            "PurchaseDate": "2026-12-27T10:10:03",
            "CustomerCode": "",
            "CustomerName": "",
            "ProductCode": "SP001",
            "ProductName": "Sản phẩm",
            "Quantity": 1,
            "Price": 68000,
            "SubTotal": 68000,
        }
    ]

    orders = DynamicFieldMapper.transform_rows_to_canonical(
        raw_rows=rows,
        supplier_code="KIOTVIET",
        field_mapping=SUPPLIER_FIELD_MAPPING_PRESETS["KIOTVIET"]["field_mapping"],
        distributor_code="NPPLOITHIEN01",
    )

    assert len(orders) == 1
    assert orders[0].customer_code == ""
    assert orders[0].customer_name == "Khách lẻ"


@pytest.mark.parametrize(
    ("auth_type", "configured_secret"),
    [
        ("BEARER_TOKEN", "test-bearer"),
        ("COOKIE", "Bearer test-bearer"),
    ],
)
def test_kiotviet_connector_uses_configured_bearer_and_retailer(
    monkeypatch,
    auth_type,
    configured_secret,
):
    config = SimpleNamespace(
        supplier_code="KIOTVIET",
        api_endpoint_url="https://api-man1.kiotviet.vn/api/invoices",
        auth_type=auth_type,
        username="shop-code/user",
        encrypted_secret=configured_secret,
        session_cookie=None,
        request_config={"branch_ids": [1332852]},
    )
    captured = {}

    monkeypatch.setattr(supplier_connectors, "decrypt_supplier_secret", lambda value: value or "")
    monkeypatch.setattr(supplier_connectors, "encrypt_supplier_secret", lambda value: value)

    def fake_fetch(client, retailer, token, from_date, to_date, branch_ids, progress_cb=None):
        captured.update(
            retailer=retailer,
            token=token,
            branch_ids=branch_ids,
            from_date=from_date,
            to_date=to_date,
        )
        return [{"Code": "HD001", "ProductCode": "SP001"}]

    monkeypatch.setattr(supplier_connectors, "_fetch_kiotviet_invoice_rows", fake_fetch)
    rows = RestApiSupplierConnector().fetch_raw_orders(
        config,
        date(2026, 11, 1),
        date(2026, 11, 30),
        allow_sample_fallback=False,
    )

    assert rows == [{"Code": "HD001", "ProductCode": "SP001"}]
    assert captured == {
        "retailer": "shop-code",
        "token": "test-bearer",
        "branch_ids": [1332852],
        "from_date": date(2026, 11, 1),
        "to_date": date(2026, 11, 30),
    }

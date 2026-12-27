import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "fetch_kiotviet_invoices.py"
SPEC = importlib.util.spec_from_file_location("fetch_kiotviet_invoices", SCRIPT_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


def test_normalize_retailer_and_username():
    retailer, username = MODULE.normalize_retailer_and_username("", "ctyquyanhna/0364341308")
    assert retailer == "ctyquyanhna"
    assert username == "0364341308"


def test_extract_list_supports_common_kiotviet_roots():
    assert len(MODULE.extract_list({"Data": [{"Id": 1}]})) == 1
    assert len(MODULE.extract_list([{"Id": 2}])) == 1
    assert MODULE.extract_list({"Data": []}) == []


def test_flatten_invoice_merges_invoice_details():
    invoice = {
        "Id": 10,
        "Code": "HD001",
        "InvoiceDetails": [{"ProductCode": "SP001", "Quantity": 2}],
    }
    rows = MODULE.flatten_invoice(invoice)
    assert rows == [{"Id": 10, "Code": "HD001", "ProductCode": "SP001", "Quantity": 2}]


def test_find_bearer_token_in_nested_session():
    payload = {"model": {"BearerToken": "browser-session-token"}}
    assert MODULE.find_bearer_token(payload) == "browser-session-token"


def test_remove_invoice_summary_rows_keeps_real_invoice_rows():
    rows = [
        {"Id": 0, "BranchId": 4, "Total": 100, "InvoiceDetails": []},
        {"Id": 1, "Code": "HD001", "PurchaseDate": "2026-11-30"},
    ]
    assert MODULE.remove_invoice_summary_rows(rows) == [rows[1]]


def test_build_invoice_list_request_matches_ui_paging_and_filter():
    params, body = MODULE.build_invoice_list_request(
        branch_id="1332852",
        period="lastmonth",
        top=15,
        skip=15,
    )
    filters = json.loads(body["FiltersForOrm"])

    assert ("Includes", "Customer") in params
    assert body["$top"] == 15
    assert body["$skip"] == 15
    assert body["$filter"] == "(PurchaseDate eq 'lastmonth' and (UsingCod eq 0 or UsingCod eq null))"
    assert filters["BranchIds"] == [1332852]
    assert filters["TimeRange"] == "lastmonth"


def test_build_invoice_list_request_custom_range_uses_other_and_exclusive_next_day():
    _, body = MODULE.build_invoice_list_request(
        branch_id="1332852",
        period="lastmonth",
        top=15,
        skip=0,
        from_date="2026-12-27",
        to_date="2026-12-27",
    )
    filters = json.loads(body["FiltersForOrm"])

    assert filters["BranchIds"] == [1332852]
    assert filters["TimeRange"] == "other"
    assert filters["FromDate"] == "2026-12-27T00:00:00"
    assert filters["ToDate"] == "2026-12-28T00:00:00"
    assert body["$filter"] == (
        "(PurchaseDate ge datetime'2026-12-27T00:00:00' "
        "and PurchaseDate lt datetime'2026-12-28T00:00:00' "
        "and (UsingCod eq 0 or UsingCod eq null))"
    )


@pytest.mark.parametrize(
    "challenge",
    [
        {"isOTPVerifcationRequired": True},
        {"model": {"isForce2FAFlow": True}},
    ],
)
def test_login_reports_kiotviet_otp_challenge(challenge):
    client = Mock()
    client.get.return_value = SimpleNamespace(status_code=200, json=lambda: {})
    client.post.return_value = SimpleNamespace(
        status_code=200,
        json=lambda: challenge,
    )

    with pytest.raises(RuntimeError, match="OTP/2FA"):
        MODULE.login(client, "retailer", "user", "password")

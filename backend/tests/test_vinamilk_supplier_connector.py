from datetime import date
from io import BytesIO
from types import SimpleNamespace

from openpyxl import Workbook

from app.services.supplier_connectors import RestApiSupplierConnector
from app.services.supplier_secrets import decrypt_supplier_secret
from app.services.supplier_secrets import encrypt_supplier_secret, is_encrypted_supplier_secret


class FakeResponse:
    def __init__(self, status_code, *, data=None, content=b"", headers=None):
        self.status_code = status_code
        self._data = data
        self.content = content
        self.headers = headers or {}

    def json(self):
        return self._data


class FakeClient:
    instance = None

    def __init__(self, **_kwargs):
        self.cookies = {}
        self.post_calls = []
        self.responses = [
            FakeResponse(403),
            FakeResponse(200, data={"path": "/exports/orders.xlsx"}),
        ]
        self.download_response = FakeResponse(200, content=_build_workbook())
        FakeClient.instance = self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def post(self, url, *, data):
        self.post_calls.append((url, data.copy(), self.cookies.copy()))
        return self.responses.pop(0)

    def get(self, url):
        assert url == "https://vinamilk.dmsone.vn/exports/orders.xlsx"
        return self.download_response


def _build_workbook():
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(["Số đơn hàng", "Tên sản phẩm", "Số lượng"])
    worksheet.append(["VM-001", "Sữa tươi", 4])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def test_supplier_secret_encryption_and_legacy_compatibility():
    encrypted = encrypt_supplier_secret("JSESSIONID=secret")

    assert encrypted != "JSESSIONID=secret"
    assert is_encrypted_supplier_secret(encrypted)
    assert decrypt_supplier_secret(encrypted) == "JSESSIONID=secret"
    assert decrypt_supplier_secret("JSESSIONID=legacy") == "JSESSIONID=legacy"


def test_vinamilk_connector_logs_in_and_retries_expired_session(monkeypatch):
    logins = []

    def fake_login(username, password):
        logins.append((username, password))
        return "JSESSIONID=fresh"

    monkeypatch.setattr("scripts.vinamilk_login.login_and_get_cookie", fake_login)
    monkeypatch.setattr("app.services.supplier_connectors.httpx.Client", FakeClient)
    config = SimpleNamespace(
        supplier_code="VINAMILK",
        api_endpoint_url="https://vinamilk.dmsone.vn/sale-product/search-sale/search",
        username="dms-user",
        encrypted_secret="dms-password",
        session_cookie="JSESSIONID=expired",
    )

    rows = RestApiSupplierConnector().fetch_raw_orders(
        config,
        date(2026, 11, 17),
        date(2026, 11, 18),
        allow_sample_fallback=False,
    )

    assert logins == [("dms-user", "dms-password")]
    assert len(FakeClient.instance.post_calls) == 2
    assert FakeClient.instance.post_calls[0][0].endswith("/export-excel")
    assert FakeClient.instance.post_calls[1][2] == {"JSESSIONID": "fresh"}
    assert FakeClient.instance.post_calls[1][1]["fromDate"] == "17/11/2026"
    assert FakeClient.instance.post_calls[1][1]["toDate"] == "18/11/2026"
    assert FakeClient.instance.post_calls[1][1]["approved"] == "1"
    assert FakeClient.instance.post_calls[1][1]["approvedStep"] == "3"
    assert "saleOrderType" not in FakeClient.instance.post_calls[1][1]
    assert decrypt_supplier_secret(config.session_cookie) == "JSESSIONID=fresh"
    assert rows == [{"Số đơn hàng": "VM-001", "Tên sản phẩm": "Sữa tươi", "Số lượng": 4}]


def test_vinamilk_connector_retries_empty_success_responses(monkeypatch):
    class EmptyResponse(FakeResponse):
        def json(self):
            raise ValueError("empty response")

    class EmptyThenValidClient:
        instance = None

        def __init__(self, **_kwargs):
            self.cookies = {}
            self.post_count = 0
            EmptyThenValidClient.instance = self

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def post(self, _url, *, data):
            self.post_count += 1
            if self.post_count <= 2:
                return EmptyResponse(200)
            return FakeResponse(200, data={"path": "/exports/orders.xlsx"})

        def get(self, url):
            assert url == "https://vinamilk.dmsone.vn/exports/orders.xlsx"
            return FakeResponse(200, content=_build_workbook())

    monkeypatch.setattr(
        "scripts.vinamilk_login.login_and_get_cookie",
        lambda username, password: "JSESSIONID=fresh",
    )
    monkeypatch.setattr(
        "app.services.supplier_connectors.httpx.Client",
        EmptyThenValidClient,
    )
    monkeypatch.setattr("app.services.supplier_connectors.time.sleep", lambda _seconds: None)
    config = SimpleNamespace(
        supplier_code="VINAMILK",
        api_endpoint_url="https://vinamilk.dmsone.vn/sale-product/search-sale/search",
        username="dms-user",
        encrypted_secret="dms-password",
        session_cookie="JSESSIONID=expired",
    )

    rows = RestApiSupplierConnector().fetch_raw_orders(
        config,
        date(2026, 11, 17),
        date(2026, 11, 18),
        allow_sample_fallback=False,
    )

    assert EmptyThenValidClient.instance.post_count == 3
    assert decrypt_supplier_secret(config.session_cookie) == "JSESSIONID=fresh"
    assert rows[0]["Số đơn hàng"] == "VM-001"


def test_sync_endpoint_fetch_vinamilk_defaults_to_updated_status(monkeypatch):
    from app.api.v1.endpoints.sync import _fetch_vinamilk_sync

    captured = []

    class CaptureClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def post(self, url, *, data):
            captured.append((url, data.copy()))
            return FakeResponse(200, content=_build_workbook())

    monkeypatch.setattr("app.api.v1.endpoints.sync.httpx.Client", CaptureClient)

    result = _fetch_vinamilk_sync(
        "JSESSIONID=valid",
        {"fromDate": "17/12/2026", "toDate": "17/12/2026"},
    )

    assert result["status"] == 200
    assert len(captured) == 1
    posted_url, posted_data = captured[0]
    assert posted_url.endswith("/export-excel")
    assert posted_data["approved"] == "1"
    assert posted_data["approvedStep"] == "3"
    assert "saleOrderType" not in posted_data


def test_reconcile_unupdated_vinamilk_snapshots_deletes_unupdated_and_protects_shipped_or_other_sources():
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from app.core.database import Base
    from app.models.inventory import DeliveryOrder, DeliveryOrderSource
    from app.models.vinamilk import VinamilkOrderSnapshot
    from app.services.supplier_connectors import reconcile_unupdated_vinamilk_snapshots

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        day = date(2026, 12, 17)
        db.add_all([
            # 1. Đơn Vinamilk đã cập nhật kho -> giữ
            VinamilkOrderSnapshot(
                remote_key="vnm-valid-1",
                order_number="VNM-VALID",
                order_created_date=day,
                synced_from=day,
                synced_to=day,
                sync_source="VINAMILK",
                processing_status="NCC:VINAMILK",
                distributor_code="NPP01",
                is_synthetic=False,
                warehouse_updated=True,
                raw_payload={"Số đơn hàng": "VNM-VALID"},
            ),
            # 2. Đơn Vinamilk cũ chưa cập nhật kho, chưa giao -> XÓA
            VinamilkOrderSnapshot(
                remote_key="vnm-unupdated-1",
                order_number="VNM-UNUPDATED",
                order_created_date=day,
                synced_from=day,
                synced_to=day,
                sync_source="VINAMILK",
                processing_status="NCC:VINAMILK",
                distributor_code="NPP01",
                is_synthetic=False,
                warehouse_updated=True,
                raw_payload={"Số đơn hàng": "VNM-UNUPDATED"},
            ),
            # 3. Đơn Vinamilk cũ chưa cập nhật kho nhưng đã xuất DO -> BẢO VỆ
            VinamilkOrderSnapshot(
                remote_key="vnm-shipped-1",
                order_number="VNM-SHIPPED",
                order_created_date=day,
                synced_from=day,
                synced_to=day,
                sync_source="VINAMILK",
                processing_status="NCC:VINAMILK",
                distributor_code="NPP01",
                is_synthetic=False,
                warehouse_updated=False,
                raw_payload={"Số đơn hàng": "VNM-SHIPPED"},
            ),
            # 4. Đơn tự tạo TC- -> không đụng
            VinamilkOrderSnapshot(
                remote_key="vnm-manual-1",
                order_number="TC-20261217-001",
                order_created_date=day,
                synced_from=day,
                synced_to=day,
                sync_source="VINAMILK",
                distributor_code="NPP01",
                is_synthetic=False,
                raw_payload={"Số đơn hàng": "TC-20261217-001"},
            ),
            # 5. Đơn NCC khác (GAUDO) -> không đụng
            VinamilkOrderSnapshot(
                remote_key="gaudo-1",
                order_number="IN999999",
                order_created_date=day,
                synced_from=day,
                synced_to=day,
                sync_source="GAUDO",
                processing_status="NCC:GAUDO",
                distributor_code="NPP01",
                is_synthetic=False,
                raw_payload={"orderNumber": "IN999999"},
            ),
        ])
        do = DeliveryOrder(
            code="DO-TEST-01",
            status="SHIPPED",
        )
        db.add(do)
        db.flush()
        db.add(DeliveryOrderSource(delivery_order_id=do.id, order_number="VNM-SHIPPED"))
        db.commit()

        result = reconcile_unupdated_vinamilk_snapshots(
            db,
            distributor_code="NPP01",
            from_date=day,
            to_date=day,
            valid_remote_order_numbers={"VNM-VALID"},
        )

        assert result["deleted_orders"] == 1
        assert result["deleted_lines"] == 1
        assert result["protected_orders"] == ["VNM-SHIPPED"]
        remaining = set(db.scalars(select(VinamilkOrderSnapshot.order_number)).all())
        assert remaining == {"VNM-VALID", "VNM-SHIPPED", "TC-20261217-001", "IN999999"}
    finally:
        db.close()
        engine.dispose()

"""Tests for Gấu Đỏ (AsiaFoods - sales.asiafoods.vn) supplier connector and CMD cURL parser."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.services.supplier_connectors import (
    SUPPLIER_FIELD_MAPPING_PRESETS as SUPPLIER_PRESETS,
    DynamicFieldMapper,
    asiafoods_login_and_get_cookie,
    fetch_asiafoods_orders,
    parse_curl_command,
)


def test_parse_windows_cmd_curl_for_asiafoods():
    cmd_curl = (
        'curl --url ^"https://sales.asiafoods.vn/sale-product/search-sale/search^" ^\n'
        '  -H ^"Accept: application/json, text/javascript, */*; q=0.01^" ^\n'
        '  -b ^"JSESSIONID=8040B0C1D38825A07206126534121A05-n1^" ^\n'
        '  --data-raw ^"orderNumber=^&fromDate=17^%^2F11^%^2F2026^&toDate=29^%^2F11^%^2F2026^&lstShopId=3001^&orderType=IN^&page=1^&rows=20^"'
    )
    parsed = parse_curl_command(cmd_curl)
    assert parsed["url"] == "https://sales.asiafoods.vn/sale-product/search-sale/search"
    assert "JSESSIONID=8040B0C1D38825A07206126534121A05-n1" in parsed["cookies"]
    assert parsed["params"]["lstShopId"] == "3001"
    assert parsed["params"]["fromDate"] == "17/11/2026"
    assert parsed["params"]["toDate"] == "29/11/2026"
    assert parsed["params"]["orderType"] == "IN"


def test_fetch_asiafoods_orders_and_canonical_mapping():
    search_response = MagicMock(
        status_code=200,
        headers={"content-type": "application/json;charset=UTF-8"},
    )
    search_response.json.return_value = {
        "total": 1,
        "page": 1,
        "rows": [
            {
                "id": 13949179487973951,
                "orderNumber": "IN148605",
                "refOrderNumber": "V1261687973951",
                "orderDate": "2026-11-17T08:42:19",
                "deliveryDate": "2026-11-17T08:42:00",
                "customerCode": "1305277",
                "customerName": "Hiền Thịnh",
                "address": "Xóm 3, Xã Đô Lương, Tỉnh Nghệ An",
                "shopCode": "12528",
                "staffCode": "E-16503",
                "staffName": "Nguyễn Đình Đài",
                "deliveryCode": "12528G003",
                "deliveryName": "ANh Dụng",
                "totalDiscount": 15000,
                "totalValue": 760000,
            }
        ],
    }

    detail_response = MagicMock(
        status_code=200,
        headers={"content-type": "application/json;charset=UTF-8"},
    )
    detail_response.json.return_value = {
        "saleOrder": {"orderNumber": "IN148605", "customer": {"taxCode": "2901234567"}},
        "sale_order_lot": [
            {
                "productCode": "900001013",
                "productName": "Cháo Gấu Đỏ 50 gói HV Thịt Bằm",
                "uom1": "GOI",
                "convfact": 50,
                "quantity": 50,
                "price": 3100,
                "amount": 155000,
                "discountAmount": 3000,
                "isFreeItem": 0,
                "promotionZV": "TB196_CKDH_CGD_130988",
            },
            {
                "productCode": "900001014",
                "productName": "Cháo Gấu Đỏ 50 gói HV Thịt Gà",
                "uom1": "GOI",
                "convfact": 50,
                "quantity": 150,
                "price": 3100,
                "amount": 465000,
                "discountAmount": 9000,
                "isFreeItem": 0,
                "promotionZV": "TB196_CKDH_CGD_130988",
            },
            {
                "productCode": "900001018",
                "productName": "Cháo Gấu Đỏ 50 gói HV Chay",
                "uom1": "GOI",
                "convfact": 50,
                "quantity": 50,
                "price": 3100,
                "amount": 155000,
                "discountAmount": 3000,
                "isFreeItem": 0,
                "promotionZV": "TB196_CKDH_CGD_130988",
            },
        ],
        "order_detail_promotion": [
            {
                "productCode": "900001099",
                "productName": "Mì Gấu Đỏ Tặng",
                "uom1": "GOI",
                "quantity": 10,
                "price": 0,
                "amount": 0,
                "isFreeItem": 1,
            }
        ],
    }

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = None
    mock_client.post.return_value = search_response
    mock_client.get.return_value = detail_response

    cfg = SimpleNamespace(
        supplier_code="GAUDO",
        supplier_name="Gấu Đỏ (AsiaFoods DMS)",
        api_endpoint_url="https://sales.asiafoods.vn/sale-product/search-sale/search",
        encrypted_secret="",
        session_cookie="JSESSIONID=8040B0C1D38825A07206126534121A05-n1",
        request_config={"lstShopId": "3001"},
        field_mapping=SUPPLIER_PRESETS["GAUDO"]["field_mapping"],
    )

    with patch("app.services.supplier_connectors.httpx.Client", return_value=mock_client):
        raw_rows = fetch_asiafoods_orders(cfg, date(2026, 11, 17), date(2026, 11, 29), strict=True)

    assert len(raw_rows) == 4
    canonical = DynamicFieldMapper.transform_rows_to_canonical(
        raw_rows=raw_rows,
        supplier_code="GAUDO",
        field_mapping=SUPPLIER_PRESETS["GAUDO"]["field_mapping"],
        distributor_code="NPP01",
    )
    assert len(canonical) == 1
    ord_obj = canonical[0]
    assert ord_obj.order_number == "IN148605"
    assert ord_obj.customer_code == "1305277"
    assert ord_obj.customer_name == "Hiền Thịnh"
    assert ord_obj.staff_code == "E-16503"
    assert ord_obj.staff_name == "Nguyễn Đình Đài"
    assert len(ord_obj.items) == 4
    paid_total = sum(it.line_total for it in ord_obj.items)
    assert paid_total == 760000
    promo_line = next(it for it in ord_obj.items if it.product_code == "900001099")
    assert promo_line.quantity == 0
    assert promo_line.promo_quantity == 10


def test_asiafoods_login_and_get_cookie():
    get_resp = MagicMock(
        status_code=200,
        text='<form action="/login"><input name="lt" value="LT-123"/><input name="_eventId" value="submit"/></form>',
    )
    post_resp = MagicMock(
        status_code=200,
        url="https://sales.asiafoods.vn/home",
        text="<html><body>Dashboard</body></html>",
    )
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = None
    mock_client.get.return_value = get_resp
    mock_client.post.return_value = post_resp
    mock_client.cookies = {"JSESSIONID": "NEW-SESSION-999"}

    with patch("app.services.supplier_connectors.httpx.Client", return_value=mock_client):
        cookie = asiafoods_login_and_get_cookie("user_gd", "pass_gd", "https://sales.asiafoods.vn")
    assert cookie == "JSESSIONID=NEW-SESSION-999"
    posted_data = mock_client.post.call_args.kwargs["data"]
    assert posted_data["username"] == "user_gd"
    assert posted_data["password"] == "pass_gd"
    assert posted_data["lt"] == "LT-123"


def test_asiafoods_404_on_expired_cookie_triggers_auto_relogin():
    from app.services.supplier_connectors import encrypt_supplier_secret, fetch_asiafoods_orders

    cfg = SimpleNamespace(
        supplier_code="GAUDO",
        supplier_name="Gấu Đỏ",
        api_endpoint_url="https://sales.asiafoods.vn/sale-product/search-sale/search",
        username="MAIGOLD",
        encrypted_secret=encrypt_supplier_secret("secret_pass"),
        session_cookie=encrypt_supplier_secret("JSESSIONID=EXPIRED-COOKIE"),
        request_config={},
    )

    resp_404 = MagicMock(status_code=404, headers={}, text="")
    resp_ok = MagicMock(
        status_code=200,
        headers={"content-type": "application/json"},
        json=lambda: {"total": 0, "rows": []},
    )
    info_expired = MagicMock(status_code=302, text="")
    info_ok = MagicMock(status_code=200, text='<input id="lstShopId" value="3001" />')

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = None
    mock_client.get.side_effect = [info_expired, info_ok]
    mock_client.post.side_effect = [resp_404, resp_ok]

    with (
        patch("app.services.supplier_connectors.httpx.Client", return_value=mock_client),
        patch(
            "app.services.supplier_connectors.asiafoods_login_and_get_cookie",
            return_value="JSESSIONID=FRESH-COOKIE",
        ) as mock_login,
    ):
        rows = fetch_asiafoods_orders(cfg, date(2026, 11, 29), date(2026, 11, 29))

    assert rows == []
    assert mock_login.call_count == 1
    assert mock_client.post.call_count == 2
    second_post_data = mock_client.post.call_args_list[1].kwargs["data"]
    assert second_post_data["lstShopId"] == "3001"


def test_deleted_supplier_orders_are_hidden_and_cleaned_up():
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker
    from app.core.database import Base
    from app.models.multi_tenant_invoice import Distributor, DistributorSupplierConfig
    from app.models.vinamilk import VinamilkOrderSnapshot
    from app.api.v1.endpoints.sync import list_local_vinamilk_orders
    from app.api.v1.endpoints.multi_tenant_einvoice import delete_supplier_config

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = SessionLocal()
    try:
        dist = Distributor(code="NPP-MAIGOLD", name="NPP Mai Gold", tax_code="0100000099")
        db.add(dist)
        db.flush()

        cfg_nazzy = DistributorSupplierConfig(
            distributor_id=dist.id,
            supplier_code="NAZZY",
            supplier_name="DMS Nazzy",
            connector_type="REST_API",
        )
        db.add(cfg_nazzy)
        db.flush()

        db.add_all([
            VinamilkOrderSnapshot(
                remote_key="nazzy-001",
                order_number="NZ-001",
                order_created_date=date(2026, 11, 20),
                synced_from=date(2026, 11, 20),
                synced_to=date(2026, 11, 20),
                processing_status="NCC:NAZZY",
                performed_by="NPP-MAIGOLD",
                warehouse_updated=False,
                raw_payload={"orderNumber": "NZ-001", "Mã NPP": "NPP-MAIGOLD", "Nguồn đồng bộ": "NAZZY"},
            ),
            VinamilkOrderSnapshot(
                remote_key="nazzy-exported",
                order_number="NZ-EXPORTED",
                order_created_date=date(2026, 11, 20),
                synced_from=date(2026, 11, 20),
                synced_to=date(2026, 11, 20),
                processing_status="NCC:NAZZY",
                performed_by="NPP-MAIGOLD",
                warehouse_updated=True,
                raw_payload={"orderNumber": "NZ-EXPORTED", "Mã NPP": "NPP-MAIGOLD", "Nguồn đồng bộ": "NAZZY"},
            ),
            VinamilkOrderSnapshot(
                remote_key="vnm-001",
                order_number="VNM-001",
                order_created_date=date(2026, 11, 20),
                synced_from=date(2026, 11, 20),
                synced_to=date(2026, 11, 20),
                performed_by="NPP-MAIGOLD",
                raw_payload={"orderNumber": "VNM-001", "Mã NPP": "NPP-MAIGOLD"},
            ),
        ])
        db.commit()

        admin_user = SimpleNamespace(
            id=1, username="admin", distributor_id=dist.id,
            roles=[SimpleNamespace(name="admin")],
        )

        # Trước khi xóa cấu hình NAZZY -> thấy đủ 3 đơn
        before = list_local_vinamilk_orders(
            from_date=date(2026, 11, 20), to_date=date(2026, 11, 20), source="sync",
            search=None, status=None, skip=0, limit=100,
            distributor_code=dist.code, db=db, current_user=admin_user,
        )
        assert {r["orderNumber"] for r in before["rows"]} == {"NZ-001", "NZ-EXPORTED", "VNM-001"}

        # Xóa cấu hình NAZZY -> xóa đơn chưa xuất kho/HĐ (NZ-001), bảo vệ đơn đã xuất kho (NZ-EXPORTED)
        del_res = delete_supplier_config(config_id=cfg_nazzy.id, db=db, current_user=admin_user)
        assert del_res["deleted"] is True
        assert del_res["deleted_snapshots"] == 1
        assert del_res["preserved_snapshots"] == 1
        assert db.scalar(select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.order_number == "NZ-001")) is None
        assert db.scalar(select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.order_number == "NZ-EXPORTED")) is not None

        # Trên danh sách vận hành -> chỉ còn VNM-001 (đơn NAZZY đã bị ẩn)
        after = list_local_vinamilk_orders(
            from_date=date(2026, 11, 20), to_date=date(2026, 11, 20), source="sync",
            search=None, status=None, skip=0, limit=100,
            distributor_code=dist.code, db=db, current_user=admin_user,
        )
        assert {r["orderNumber"] for r in after["rows"]} == {"VNM-001"}

        # Trường hợp snapshot NAZZY mồ côi (kể cả khi processing_status đã đổi thành 'Đã duyệt đơn' hoặc NULL
        # nhưng raw_payload['Nguồn đồng bộ'] vẫn là 'NAZZY') -> tự động bị ẩn
        db.add_all([
            VinamilkOrderSnapshot(
                remote_key="nazzy-orphan",
                order_number="NZ-ORPHAN",
                order_created_date=date(2026, 11, 20),
                synced_from=date(2026, 11, 20),
                synced_to=date(2026, 11, 20),
                processing_status="NCC:NAZZY",
                performed_by="NPP-MAIGOLD",
                raw_payload={"orderNumber": "NZ-ORPHAN", "Mã NPP": "NPP-MAIGOLD"},
            ),
            VinamilkOrderSnapshot(
                remote_key="nazzy-status-changed",
                order_number="NZ-APPROVED",
                order_created_date=date(2026, 11, 20),
                synced_from=date(2026, 11, 20),
                synced_to=date(2026, 11, 20),
                processing_status="Đã duyệt đơn",
                performed_by="NPP-MAIGOLD",
                raw_payload={"orderNumber": "NZ-APPROVED", "Mã NPP": "NPP-MAIGOLD", "Nguồn đồng bộ": "NAZZY"},
            ),
        ])
        # Trường hợp NPP khác (NPP-OTHER) vẫn cấu hình NAZZY:
        # khi Super Admin xem 'Tất cả NPP' (distributor_code=None), đơn NAZZY của NPP-MAIGOLD vẫn bị ẩn,
        # còn đơn NAZZY của NPP-OTHER vẫn hiển thị bình thường.
        dist_other = Distributor(code="NPP-OTHER", name="NPP Khác", tax_code="0100000088")
        db.add(dist_other)
        db.flush()
        db.add(DistributorSupplierConfig(
            distributor_id=dist_other.id,
            supplier_code="NAZZY",
            supplier_name="DMS Nazzy",
            connector_type="REST_API",
        ))
        db.add(VinamilkOrderSnapshot(
            remote_key="nazzy-other-npp",
            order_number="NZ-OTHER-001",
            order_created_date=date(2026, 11, 20),
            synced_from=date(2026, 11, 20),
            synced_to=date(2026, 11, 20),
            processing_status="NCC:NAZZY",
            performed_by="NPP-OTHER",
            raw_payload={"orderNumber": "NZ-OTHER-001", "Mã NPP": "NPP-OTHER", "Nguồn đồng bộ": "NAZZY"},
        ))
        db.commit()

        after_orphan = list_local_vinamilk_orders(
            from_date=date(2026, 11, 20), to_date=date(2026, 11, 20), source="sync",
            search=None, status=None, skip=0, limit=100,
            distributor_code=dist.code, db=db, current_user=admin_user,
        )
        assert {r["orderNumber"] for r in after_orphan["rows"]} == {"VNM-001"}

        super_admin = SimpleNamespace(
            id=99, username="superadmin", distributor_id=None,
            roles=[SimpleNamespace(name="admin")],
        )
        all_npp_view = list_local_vinamilk_orders(
            from_date=date(2026, 11, 20), to_date=date(2026, 11, 20), source="sync",
            search=None, status=None, skip=0, limit=100,
            distributor_code=None, db=db, current_user=super_admin,
        )
        assert {r["orderNumber"] for r in all_npp_view["rows"]} == {"VNM-001", "NZ-OTHER-001"}
    finally:
        db.close()
        engine.dispose()


def test_fetch_asiafoods_orders_filters_non_in_prefix_and_returned_status():
    """Chỉ lấy đơn Gấu Đỏ bắt đầu bằng IN và có trạng thái Đã cập nhật kho (loại bỏ V... và Đã trả)."""
    search_response = MagicMock(
        status_code=200,
        headers={"content-type": "application/json;charset=UTF-8"},
    )
    search_response.json.return_value = {
        "total": 4,
        "page": 1,
        "rows": [
            {
                "id": 1,
                "orderNumber": "IN149701",
                "statusName": "Đã cập nhật kho",
                "orderDate": "2026-12-16T07:00:00",
                "customerCode": "10072519",
                "customerName": "Chung Linh",
                "shopCode": "12528",
                "totalValue": 500000,
            },
            {
                "id": 2,
                "orderNumber": "V1261639188123",
                "statusName": "Đã cập nhật kho",
                "orderDate": "2026-12-16T07:00:00",
                "customerCode": "10072519",
                "customerName": "Chung Linh",
                "shopCode": "12528",
                "totalValue": 500000,
            },
            {
                "id": 3,
                "orderNumber": "IN149658",
                "statusName": "Đã trả",
                "orderDate": "2026-12-16T07:00:00",
                "customerCode": "10072519",
                "customerName": "Chung Linh",
                "shopCode": "12528",
                "totalValue": 300000,
            },
            {
                "id": 4,
                "orderNumber": "IN149659",
                "isReturn": 1,
                "orderDate": "2026-12-16T07:00:00",
                "customerCode": "10072519",
                "customerName": "Chung Linh",
                "shopCode": "12528",
                "totalValue": 200000,
            },
        ],
    }

    detail_response = MagicMock(
        status_code=200,
        headers={"content-type": "application/json;charset=UTF-8"},
    )
    detail_response.json.return_value = {
        "saleOrder": {"orderNumber": "IN149701", "statusName": "Đã cập nhật kho"},
        "sale_order_lot": [
            {
                "productCode": "900001013",
                "productName": "Mì Gấu Đỏ",
                "uom1": "GOI",
                "quantity": 30,
                "price": 3000,
                "amount": 90000,
                "isFreeItem": 0,
            }
        ],
        "order_detail_promotion": [],
    }

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = None
    mock_client.post.return_value = search_response
    mock_client.get.return_value = detail_response

    cfg = SimpleNamespace(
        supplier_code="GAUDO",
        supplier_name="Gấu Đỏ (AsiaFoods DMS)",
        api_endpoint_url="https://sales.asiafoods.vn/sale-product/search-sale/search",
        encrypted_secret="",
        session_cookie="JSESSIONID=TEST-SESSION",
        request_config={"lstShopId": "3001"},
        field_mapping=SUPPLIER_PRESETS["GAUDO"]["field_mapping"],
    )

    with patch("app.services.supplier_connectors.httpx.Client", return_value=mock_client):
        raw_rows = fetch_asiafoods_orders(cfg, date(2026, 12, 16), date(2026, 12, 16), strict=True)

    assert len(raw_rows) == 1
    assert raw_rows[0]["orderNumber"] == "IN149701"
    posted_data = mock_client.post.call_args.kwargs["data"]
    assert posted_data["orderType"] == "IN"
    assert posted_data["lstSaleOrderType"] == "1,2"
    assert posted_data["approved"] == "1"
    assert posted_data["approvedStep"] == "3"


def test_reconcile_cancelled_asiafoods_snapshots_deletes_unshipped_and_protects_delivered():
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker
    from app.core.database import Base
    from app.models.inventory import DeliveryOrder, DeliveryOrderSource
    from app.models.vinamilk import VinamilkOrderSnapshot
    from app.services.supplier_connectors import reconcile_cancelled_asiafoods_snapshots

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        target_day = date(2026, 12, 16)
        db.add_all([
            VinamilkOrderSnapshot(
                remote_key="gaudo-in149701-1",
                order_number="IN149701",
                order_created_date=target_day,
                synced_from=target_day,
                synced_to=target_day,
                processing_status="NCC:GAUDO",
                distributor_code="NPP01",
                is_synthetic=False,
                raw_payload={"orderNumber": "IN149701"},
            ),
            VinamilkOrderSnapshot(
                remote_key="gaudo-in149658-1",
                order_number="IN149658",
                order_created_date=target_day,
                synced_from=target_day,
                synced_to=target_day,
                processing_status="NCC:GAUDO",
                distributor_code="NPP01",
                is_synthetic=False,
                raw_payload={"orderNumber": "IN149658"},
            ),
            VinamilkOrderSnapshot(
                remote_key="gaudo-in149600-1",
                order_number="IN149600",
                order_created_date=target_day,
                synced_from=target_day,
                synced_to=target_day,
                processing_status="NCC:GAUDO",
                distributor_code="NPP01",
                is_synthetic=False,
                raw_payload={"orderNumber": "IN149600"},
            ),
        ])
        do_delivered = DeliveryOrder(code="DO-TEST-DELIV", status="DELIVERED")
        db.add(do_delivered)
        db.flush()
        db.add(DeliveryOrderSource(delivery_order_id=do_delivered.id, order_number="IN149600"))
        db.commit()

        res = reconcile_cancelled_asiafoods_snapshots(
            db,
            supplier_code="GAUDO",
            distributor_code="NPP01",
            from_date=target_day,
            to_date=target_day,
            valid_remote_order_numbers={"IN149701"},
        )
        assert res["deleted_orders"] == 1
        assert res["deleted_lines"] == 1
        assert res["protected_orders"] == ["IN149600"]

        remaining = {
            row[0] for row in db.execute(select(VinamilkOrderSnapshot.order_number)).all()
        }
        assert remaining == {"IN149701", "IN149600"}
    finally:
        db.close()
        engine.dispose()



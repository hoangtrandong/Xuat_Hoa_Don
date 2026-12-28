from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints.sync import (
    _today_vn,
    MergeOrdersRequest,
    OrderLineReplaceProductRequest,
    approve_vinamilk_split_order_request,
    create_vinamilk_merge_order_request,
    delete_vinamilk_order_line,
    merge_vinamilk_orders,
    replace_vinamilk_order_line_product,
)
from app.core.database import Base
from app.models.product import DistributorProduct
from app.models.vinamilk import VinamilkOrderSnapshot, VinamilkOrderSplitRequest

ADMIN = SimpleNamespace(username="admin", roles=[], distributor_id=None, employee_id=None)
STAFF = SimpleNamespace(username="staff1", roles=[], distributor_id=None, employee_id=None)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    Base.metadata.drop_all(engine)
    engine.dispose()


def _snap(key: str, order: str, code: str, name: str = "SP") -> VinamilkOrderSnapshot:
    return VinamilkOrderSnapshot(
        remote_key=key,
        order_number=order,
        customer_code="KH1",
        customer_name="Khach 1",
        product_code=code,
        product_name=name,
        order_created_date=_today_vn(),
        synced_from=_today_vn(),
        synced_to=_today_vn(),
        raw_payload={"Mã sản phẩm": code, "Số lượng": 5, "Giá trị": 1000},
    )


def test_replace_and_delete_order_line_admin_only(db):
    db.add_all([_snap("a", "DH1", "OLD"), _snap("b", "DH1", "KEEP")])
    db.add(DistributorProduct(distributor_sku="NEW", distributor_product_name="Moi", unit="HOP", status="active"))
    db.commit()
    line = db.scalar(select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.product_code == "OLD"))

    with pytest.raises(HTTPException) as exc:
        replace_vinamilk_order_line_product("DH1", line.id, OrderLineReplaceProductRequest(new_product_code="NEW"), db, STAFF)
    assert exc.value.status_code == 403

    result = replace_vinamilk_order_line_product("DH1", line.id, OrderLineReplaceProductRequest(new_product_code="new"), db, ADMIN)
    assert result["product_code"] == "NEW"
    db.refresh(line)
    assert line.product_code == "NEW"
    assert line.raw_payload["originalProductCode"] == "OLD"

    delete_vinamilk_order_line("DH1", line.id, None, db, ADMIN)
    assert db.get(VinamilkOrderSnapshot, line.id) is None

    last = db.scalar(select(VinamilkOrderSnapshot))
    with pytest.raises(HTTPException) as exc:
        delete_vinamilk_order_line("DH1", last.id, None, db, ADMIN)
    assert exc.value.status_code == 400


def test_merge_requires_approval_then_creates_merged_order(db):
    db.add_all([_snap("a", "DH1", "P1"), _snap("b", "DH2", "P2")])
    db.commit()
    payload = MergeOrdersRequest(order_numbers=["DH1", "DH2"])

    with pytest.raises(HTTPException) as exc:
        merge_vinamilk_orders(payload, db, STAFF)
    assert exc.value.status_code == 403

    req = create_vinamilk_merge_order_request(payload, db, STAFF)
    assert req["kind"] == "MERGE" and req["status"] == "PENDING"

    with pytest.raises(HTTPException) as exc:
        create_vinamilk_merge_order_request(payload, db, STAFF)
    assert exc.value.status_code == 400

    approved = approve_vinamilk_split_order_request(req["id"], db, ADMIN)
    assert approved["status"] == "APPROVED"
    assert len(approved["new_order_numbers"]) == 1
    assert db.get(VinamilkOrderSplitRequest, req["id"]).result_order_numbers == approved["new_order_numbers"]

from datetime import date, datetime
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
from app.models.inventory import DeliveryOrder, DeliveryOrderItem, DeliveryOrderSource
from app.models.product import DistributorProduct, PriceList, PriceListItem
from app.models.vinamilk import VinamilkOrderLineEdit, VinamilkOrderSnapshot, VinamilkOrderSplitRequest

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
    new_product = DistributorProduct(
        distributor_sku="NEW",
        distributor_product_name="Moi",
        unit="HOP",
        status="active",
    )
    price_list = PriceList(
        name="Gia chung",
        customer_type="ALL",
        effective_date=datetime.utcnow(),
    )
    db.add_all([_snap("a", "DH1", "OLD"), _snap("b", "DH1", "KEEP"), new_product, price_list])
    db.flush()
    db.add(PriceListItem(price_list_id=price_list.id, product_id=new_product.id, price=250))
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
    assert [edit.action for edit in db.scalars(select(VinamilkOrderLineEdit).order_by(VinamilkOrderLineEdit.id)).all()] == [
        "REPLACE",
        "DELETE",
    ]

    last = db.scalar(select(VinamilkOrderSnapshot))
    with pytest.raises(HTTPException) as exc:
        delete_vinamilk_order_line("DH1", last.id, None, db, ADMIN)
    assert exc.value.status_code == 400


def test_replace_order_line_reprices_and_updates_linked_draft_do(db):
    old_product = DistributorProduct(
        distributor_sku="OLD",
        distributor_product_name="Cu",
        unit="HOP",
        unit_price=200,
        status="active",
    )
    new_product = DistributorProduct(
        distributor_sku="NEW",
        distributor_product_name="Moi",
        unit="THUNG",
        boxes_per_carton=12,
        status="active",
    )
    price_list = PriceList(name="Gia ALL", customer_type="ALL", effective_date=datetime.utcnow())
    db.add_all([_snap("a", "DH1", "OLD"), _snap("b", "DH1", "KEEP"), old_product, new_product, price_list])
    db.flush()
    line = db.scalar(select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.product_code == "OLD"))
    do = DeliveryOrder(
        code="DO-TEST-1",
        status="DRAFT",
        total_qty=5,
        total_amount=1000,
        order_count=1,
    )
    db.add(do)
    db.flush()
    do_line = DeliveryOrderItem(
        delivery_order_id=do.id,
        source_order_number="DH1",
        source_order_line_id=line.id,
        product_id=old_product.id,
        sku="OLD",
        product_name="Cu",
        boxes_per_carton=1,
        sale_qty=5,
        quantity=5,
        unit_price=200,
        amount=1000,
    )
    db.add_all([
        do_line,
        DeliveryOrderSource(
            delivery_order_id=do.id,
            order_number="DH1",
            amount=1000,
            total_qty=5,
        ),
        PriceListItem(price_list_id=price_list.id, product_id=new_product.id, price=300),
    ])
    db.commit()

    result = replace_vinamilk_order_line_product(
        "DH1",
        line.id,
        OrderLineReplaceProductRequest(new_product_code="NEW", expected_unit_price=300),
        db,
        ADMIN,
    )

    db.refresh(line)
    db.refresh(do)
    db.refresh(do_line)
    assert result["old_unit_price"] == 200
    assert result["new_unit_price"] == 300
    assert line.raw_payload["Giá trị"] == 1500
    assert do_line.product_id == new_product.id
    assert do_line.unit_price == 300
    assert do_line.amount == 1500
    assert do.total_amount == 1500
    assert result["updated_dos"][0]["total_amount"] == 1500
    edit = db.scalar(select(VinamilkOrderLineEdit))
    assert edit.action == "REPLACE"
    assert edit.old_unit_price == 200
    assert edit.new_unit_price == 300


def test_delete_order_line_removes_linked_draft_do_line(db):
    old_product = DistributorProduct(
        distributor_sku="OLD",
        distributor_product_name="Cu",
        unit="HOP",
        status="active",
    )
    keep_product = DistributorProduct(
        distributor_sku="KEEP",
        distributor_product_name="Con lai",
        unit="HOP",
        status="active",
    )
    db.add_all([_snap("a", "DH1", "OLD"), _snap("b", "DH1", "KEEP"), old_product, keep_product])
    db.flush()
    line = db.scalar(select(VinamilkOrderSnapshot).where(VinamilkOrderSnapshot.product_code == "OLD"))
    do = DeliveryOrder(code="DO-TEST-2", status="DRAFT", total_qty=10, total_amount=2000, order_count=1)
    db.add(do)
    db.flush()
    db.add_all([
        DeliveryOrderItem(
            delivery_order_id=do.id,
            source_order_number="DH1",
            source_order_line_id=line.id,
            product_id=old_product.id,
            sku="OLD",
            product_name="Cu",
            quantity=5,
            sale_qty=5,
            unit_price=200,
            amount=1000,
        ),
        DeliveryOrderItem(
            delivery_order_id=do.id,
            source_order_number="DH1",
            product_id=keep_product.id,
            sku="KEEP",
            product_name="Con lai",
            quantity=5,
            sale_qty=5,
            unit_price=200,
            amount=1000,
        ),
        DeliveryOrderSource(
            delivery_order_id=do.id,
            order_number="DH1",
            amount=2000,
            total_qty=10,
        ),
    ])
    db.commit()

    result = delete_vinamilk_order_line("DH1", line.id, "Thiếu tồn", db, ADMIN)

    db.refresh(do)
    remaining_do_items = db.scalars(
        select(DeliveryOrderItem).where(DeliveryOrderItem.delivery_order_id == do.id)
    ).all()
    source = db.scalar(select(DeliveryOrderSource).where(DeliveryOrderSource.delivery_order_id == do.id))
    assert len(remaining_do_items) == 1
    assert remaining_do_items[0].sku == "KEEP"
    assert do.total_qty == 5
    assert do.total_amount == 1000
    assert source.total_qty == 5
    assert source.amount == 1000
    assert result["updated_dos"][0]["removed_item_ids"]
    assert db.scalar(select(VinamilkOrderLineEdit)).action == "DELETE"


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

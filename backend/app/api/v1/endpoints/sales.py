from datetime import date, datetime
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from typing import Any, List

from app.core.database import get_db
from app.core.auth import ensure_entity_in_distributor_scope, get_current_user, resolve_distributor_scope
from app.models.customer import Customer
from app.models.user import User
from app.schemas.sales import CustomerProductSummary, SalesOrder, SalesOrderChangeCustomerRequest, SalesOrderCreate
from app.crud import sales_order as crud

router = APIRouter(prefix="/sales-orders", tags=["sales"])


@router.get("/unified")
def list_unified_orders_endpoint(
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    source_type: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    distributor_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict[str, Any]]:
    """Danh sách chứng từ đơn hàng thống nhất (hợp nhất DMS sync + đơn nội bộ) theo phạm vi NPP."""
    from app.services.unified_order_service import list_unified_orders

    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return list_unified_orders(
        db,
        distributor_id=effective_dist_id,
        from_date=from_date,
        to_date=to_date,
        source_type=source_type,
        search=search,
        limit=limit,
    )


@router.get("/unified/{order_number}")
def get_unified_order_endpoint(
    order_number: str,
    distributor_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Tra cứu 1 chứng từ đơn hàng thống nhất theo số đơn trong phạm vi NPP."""
    from app.services.unified_order_service import get_unified_order_by_number

    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    order = get_unified_order_by_number(db, order_number, distributor_id=effective_dist_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy chứng từ đơn hàng.")
    return order


@router.get("/", response_model=List[SalesOrder])
def list_orders(
    skip: int = 0,
    limit: int = 100,
    customer_id: int | None = None,
    status: str | None = None,
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return crud.list_(
        db,
        skip=skip,
        limit=limit,
        customer_id=customer_id,
        status=status,
        distributor_id=effective_dist_id,
    )


@router.post("/", response_model=SalesOrder, status_code=201)
def create_order(
    payload: SalesOrderCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, None)
    try:
        return crud.create(db, payload, distributor_id=effective_dist_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/reports/product-summary", response_model=List[CustomerProductSummary])
def product_summary_by_customer(
    from_date: datetime | None = None,
    to_date: datetime | None = None,
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Thống kê tổng hợp danh sách sản phẩm (số lượng, thành tiền) theo từng khách hàng.
    """
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return crud.get_product_summary_by_customer(
        db, from_date=from_date, to_date=to_date, distributor_id=effective_dist_id
    )


@router.get("/{order_id}", response_model=SalesOrder)
def get_order(
    order_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    obj = crud.get(db, order_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Order not found")
    ensure_entity_in_distributor_scope(current_user, obj.distributor_id)
    return obj


@router.patch("/{order_id}/customer", response_model=SalesOrder)
def change_order_customer(
    order_id: int,
    payload: SalesOrderChangeCustomerRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    obj = crud.get(db, order_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng.")
    ensure_entity_in_distributor_scope(current_user, obj.distributor_id)
    new_cust = db.get(Customer, payload.customer_id)
    if new_cust is not None:
        ensure_entity_in_distributor_scope(current_user, new_cust.distributor_id)
    try:
        return crud.change_customer(db, order_id=order_id, customer_id=payload.customer_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

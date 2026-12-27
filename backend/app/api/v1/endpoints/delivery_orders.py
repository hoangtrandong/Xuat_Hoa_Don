from datetime import date
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.auth import (
    ensure_entity_in_distributor_scope,
    get_current_user,
    require_screen_write_permission,
    resolve_distributor_scope,
)
from app.core.database import get_db
from app.models.inventory import DeliveryOrder, Warehouse
from app.models.user import User
from app.schemas.delivery_order import (
    ApproveVarianceDORequest,
    BulkAssignEmployeeRequest,
    BulkCancelDraftDOsRequest,
    CreateDOFromOrdersRequest,
    CreatePositiveAdvanceDORequest,
    DeliveryOrderOut,
    DispatchDOsResultOut,
    DispatchDOsToRequestPayload,
    DispatchPreviewOut,
    DispatchPreviewRequest,
    MergeDeliveryOrdersRequest,
    MergeSuggestionGroupOut,
    OffsetPositiveDORequest,
    OrderDOItemForNegativeOut,
    PendingOrderForDOOut,
    ReleaseNegativeHoldRequest,
    ReportNegativeByOrderRequest,
    SplitDeliveryOrderRequest,
    StockVarianceSummaryOut,
    UnregisteredDmsProductOut,
    UpdateDOStatusRequest,
)
from app.services import delivery_order_service as service

router = APIRouter(
    prefix="/delivery-orders",
    tags=["delivery-orders"],
    dependencies=[Depends(require_screen_write_permission("warehouse.delivery_orders"))],
)


def _ensure_do_in_scope(db: Session, do_id: int, current_user: User | None) -> None:
    if current_user is None or not hasattr(current_user, "distributor_id"):
        return
    do_obj = db.get(DeliveryOrder, do_id)
    if do_obj is not None:
        ensure_entity_in_distributor_scope(current_user, do_obj.distributor_id)


def _ensure_dos_in_scope(db: Session, do_ids: list[int] | None, current_user: User | None) -> None:
    if not do_ids or current_user is None or not hasattr(current_user, "distributor_id"):
        return
    for do_id in set(do_ids):
        do_obj = db.get(DeliveryOrder, do_id)
        if do_obj is not None:
            ensure_entity_in_distributor_scope(current_user, do_obj.distributor_id)


def _ensure_warehouse_in_scope(db: Session, warehouse_id: int | None, current_user: User | None) -> None:
    if not warehouse_id or current_user is None or not hasattr(current_user, "distributor_id"):
        return
    wh = db.get(Warehouse, warehouse_id)
    if wh is not None:
        ensure_entity_in_distributor_scope(current_user, wh.distributor_id)


@router.get("", response_model=List[DeliveryOrderOut])
def get_delivery_orders(
    status: Optional[str] = None,
    variance_type: Optional[str] = None,
    approval_status: Optional[str] = None,
    search: Optional[str] = None,
    order_number: Optional[str] = None,
    employee_id: Optional[int] = None,
    store_id: Optional[int] = None,
    route: Optional[str] = None,
    supplier: Optional[str] = None,
    is_master: Optional[bool] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    date_field: str = "planned_date",
    include_backlog: bool = True,
    limit: int = 500,
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return service.list_delivery_orders(
        db,
        status=status,
        variance_type=variance_type,
        approval_status=approval_status,
        search=search,
        order_number=order_number,
        employee_id=employee_id,
        store_id=store_id,
        route=route,
        supplier=supplier,
        is_master=is_master,
        date_from=date_from,
        date_to=date_to,
        date_field=date_field,
        include_backlog=include_backlog,
        limit=limit,
        distributor_id=effective_dist_id,
    )


@router.get("/pending-orders", response_model=List[PendingOrderForDOOut])
def get_pending_orders_for_do(
    search: Optional[str] = None,
    limit: int = 80,
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return service.list_pending_orders_for_do(
        db, search=search, limit=limit, distributor_id=effective_dist_id
    )


@router.get("/unregistered-products", response_model=List[UnregisteredDmsProductOut])
def get_unregistered_dms_products(
    days: int = Query(14, ge=1, le=90),
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return service.list_unregistered_dms_products(
        db, days=days, distributor_id=effective_dist_id
    )


@router.get("/merge-suggestions", response_model=List[MergeSuggestionGroupOut])
def get_merge_suggestions(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    date_field: str = "planned_date",
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return service.list_merge_suggestions(
        db,
        date_from=date_from,
        date_to=date_to,
        date_field=date_field,
        distributor_id=effective_dist_id,
    )


@router.post("/from-orders", response_model=List[DeliveryOrderOut])
def create_dos_from_orders(
    payload: CreateDOFromOrdersRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return service.create_dos_from_orders(
            db,
            order_numbers=payload.order_numbers,
            auto_merge_by_store=payload.auto_merge_by_store,
            planned_date=payload.planned_date,
            note=payload.note,
            created_by=current_user.username,
            distributor_id=getattr(current_user, "distributor_id", None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/merge", response_model=DeliveryOrderOut)
def merge_delivery_orders(
    payload: MergeDeliveryOrdersRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ensure_dos_in_scope(db, payload.delivery_order_ids, current_user)
    try:
        return service.merge_delivery_orders(
            db,
            delivery_order_ids=payload.delivery_order_ids,
            employee_id=payload.employee_id,
            note=payload.note,
            performed_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/merge-all-suggestions", response_model=List[DeliveryOrderOut])
def merge_all_suggested_dos(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    date_field: str = "planned_date",
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.merge_all_suggestions(
        db,
        performed_by=current_user.username,
        date_from=date_from,
        date_to=date_to,
        date_field=date_field,
    )


@router.post("/{do_id}/unmerge", response_model=List[DeliveryOrderOut])
def unmerge_delivery_order(
    do_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    do_obj = db.get(DeliveryOrder, do_id)
    if do_obj is not None:
        ensure_entity_in_distributor_scope(current_user, do_obj.distributor_id)
    try:
        return service.unmerge_delivery_order(
            db,
            do_id=do_id,
            performed_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{do_id}/split", response_model=List[DeliveryOrderOut])
def split_delivery_order(
    do_id: int,
    payload: SplitDeliveryOrderRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    do_obj = db.get(DeliveryOrder, do_id)
    if do_obj is not None:
        ensure_entity_in_distributor_scope(current_user, do_obj.distributor_id)
    try:
        return service.split_delivery_order(
            db,
            do_id=do_id,
            split_items=payload.items,
            variance_type=payload.variance_type,
            note=payload.note,
            performed_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/by-order/{order_number}", response_model=List[OrderDOItemForNegativeOut])
def get_do_items_by_order(
    order_number: str,
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return service.list_do_items_by_order_number(
        db, order_number=order_number, distributor_id=effective_dist_id
    )


@router.post("/report-negative-by-order", response_model=DeliveryOrderOut)
def report_negative_by_order(
    payload: ReportNegativeByOrderRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return service.report_negative_hold_by_order(
            db,
            order_number=payload.order_number,
            items=payload.items,
            sales_employee_id=payload.sales_employee_id,
            note=payload.note,
            performed_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _is_do_approver(user: User | None) -> bool:
    if user is None:
        return False
    username = (getattr(user, "username", None) or "").strip().lower()
    if username == "admin":
        return True
    allowed = {"admin", "superadmin", "accountant", "ketoan", "ke_toan", "manager"}
    roles = getattr(user, "roles", None) or []
    return any((getattr(r, "name", None) or "").strip().lower() in allowed for r in roles)


@router.get("/stock-variance-summary", response_model=StockVarianceSummaryOut)
def get_stock_variance_summary(
    employee_id: Optional[int] = None,
    distributor_id: Optional[int] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return service.get_stock_variance_summary(
        db, employee_id=employee_id, distributor_id=effective_dist_id
    )


@router.post("/positive-advance", response_model=DeliveryOrderOut)
def create_positive_advance_do(
    payload: CreatePositiveAdvanceDORequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        is_admin = _is_do_approver(current_user)
        return service.create_positive_advance_do(
            db,
            employee_id=payload.employee_id,
            items=payload.items,
            store_id=payload.store_id,
            customer_code=payload.customer_code,
            customer_name=payload.customer_name,
            customer_address=payload.customer_address,
            planned_date=payload.planned_date,
            note=payload.note,
            auto_approve=bool(payload.auto_approve and is_admin),
            created_by=current_user.username,
            distributor_id=getattr(current_user, "distributor_id", None),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{do_id}/release-negative-hold", response_model=DeliveryOrderOut)
def release_negative_hold_do(
    do_id: int,
    payload: ReleaseNegativeHoldRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not _is_do_approver(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Admin hoặc Kế toán mới được phép mở giao Lệnh Âm kho.",
        )
    _ensure_do_in_scope(db, do_id, current_user)
    try:
        return service.release_negative_hold_do(
            db,
            do_id=do_id,
            store_id=payload.store_id,
            customer_code=payload.customer_code,
            customer_name=payload.customer_name,
            customer_address=payload.customer_address,
            planned_date=payload.planned_date,
            note=payload.note,
            performed_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{do_id}/approve-variance", response_model=DeliveryOrderOut)
def approve_variance_do(
    do_id: int,
    payload: ApproveVarianceDORequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not _is_do_approver(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Admin hoặc Kế toán mới được duyệt/từ chối Lệnh Xuất Dương kho.",
        )
    _ensure_do_in_scope(db, do_id, current_user)
    try:
        return service.approve_variance_do(
            db,
            do_id=do_id,
            approve=payload.approve,
            note=payload.note,
            performed_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{do_id}/offset-positive", response_model=DeliveryOrderOut)
def offset_positive_advance_do(
    do_id: int,
    payload: OffsetPositiveDORequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not _is_do_approver(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Admin hoặc Kế toán mới được thực hiện Bù Dương kho.",
        )
    _ensure_dos_in_scope(db, [do_id, payload.advance_do_id], current_user)
    try:
        return service.offset_positive_advance_do(
            db,
            do_id=do_id,
            advance_do_id=payload.advance_do_id,
            note=payload.note,
            performed_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{do_id}/revert-offset", response_model=DeliveryOrderOut)
def revert_offset_positive_do(
    do_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not _is_do_approver(current_user):
        raise HTTPException(
            status_code=403,
            detail="Chỉ Admin hoặc Kế toán mới được hoàn tác Bù Dương kho.",
        )
    _ensure_do_in_scope(db, do_id, current_user)
    try:
        return service.revert_offset_positive_do(
            db,
            do_id=do_id,
            performed_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/preview-dispatch", response_model=DispatchPreviewOut)
def preview_dispatch_dos(
    payload: DispatchPreviewRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ensure_dos_in_scope(db, payload.delivery_order_ids, current_user)
    _ensure_warehouse_in_scope(db, payload.warehouse_id, current_user)
    try:
        return service.preview_dispatch_dos(
            db,
            delivery_order_ids=payload.delivery_order_ids,
            warehouse_id=payload.warehouse_id,
            employee_id=payload.employee_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/dispatch-to-request", response_model=DispatchDOsResultOut)
def dispatch_dos_to_request(
    payload: DispatchDOsToRequestPayload,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ensure_dos_in_scope(db, payload.delivery_order_ids, current_user)
    _ensure_warehouse_in_scope(db, payload.warehouse_id, current_user)
    try:
        return service.dispatch_dos_to_delivery_request(
            db,
            delivery_order_ids=payload.delivery_order_ids,
            warehouse_id=payload.warehouse_id,
            employee_id=payload.employee_id,
            vehicle_id=payload.vehicle_id,
            driver_id=payload.driver_id,
            route_code=payload.route_code,
            note=payload.note,
            created_by=current_user.username,
            submit_to_warehouse=payload.submit_to_warehouse,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/bulk-assign-employee")
def bulk_assign_employee_to_dos(
    payload: BulkAssignEmployeeRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ensure_dos_in_scope(db, payload.delivery_order_ids, current_user)
    try:
        return service.bulk_assign_employee_to_dos(
            db,
            delivery_order_ids=payload.delivery_order_ids,
            employee_id=payload.employee_id,
            performed_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/bulk-cancel-draft")
def bulk_cancel_draft_dos(
    payload: BulkCancelDraftDOsRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _ensure_dos_in_scope(db, payload.delivery_order_ids, current_user)
    try:
        return service.bulk_cancel_draft_dos(
            db,
            delivery_order_ids=payload.delivery_order_ids,
            before_date=payload.before_date,
            reason=payload.reason,
            performed_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/{do_id}/status", response_model=DeliveryOrderOut)
def update_delivery_order_status(
    do_id: int,
    payload: UpdateDOStatusRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    do_obj = db.get(DeliveryOrder, do_id)
    if do_obj is not None:
        ensure_entity_in_distributor_scope(current_user, do_obj.distributor_id)
    try:
        return service.update_delivery_order_status(
            db,
            do_id=do_id,
            status=payload.status,
            fail_reason=payload.fail_reason,
            pod_image_url=payload.pod_image_url,
            note=payload.note,
            performed_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

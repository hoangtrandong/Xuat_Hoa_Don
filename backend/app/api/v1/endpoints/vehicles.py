from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.auth import ensure_entity_in_distributor_scope, get_current_user, resolve_distributor_scope
from app.core.database import get_db
from app.crud import vehicle as crud
from app.models.inventory import Vehicle
from app.models.user import User
from app.schemas.vehicle import VehicleCreate, VehicleOut, VehicleUpdate

router = APIRouter(prefix="/vehicles", tags=["vehicles"])


@router.get("", response_model=List[VehicleOut])
def get_vehicles(
    active_only: bool = False,
    distributor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    return crud.list_vehicles(db, active_only=active_only, distributor_id=effective_dist_id)


@router.post("", response_model=VehicleOut)
def create_vehicle(
    payload: VehicleCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    effective_dist_id = resolve_distributor_scope(current_user, None)
    try:
        return crud.create_vehicle(db, payload, distributor_id=effective_dist_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/{vehicle_id}", response_model=VehicleOut)
def update_vehicle(
    vehicle_id: int,
    payload: VehicleUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    vehicle = db.get(Vehicle, vehicle_id)
    if not vehicle:
        raise HTTPException(status_code=404, detail="Không tìm thấy xe giao hàng.")
    ensure_entity_in_distributor_scope(current_user, vehicle.distributor_id)
    try:
        return crud.update_vehicle(db, vehicle_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{vehicle_id}")
def delete_vehicle(
    vehicle_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    vehicle = db.get(Vehicle, vehicle_id)
    if not vehicle:
        raise HTTPException(status_code=404, detail="Không tìm thấy xe giao hàng.")
    ensure_entity_in_distributor_scope(current_user, vehicle.distributor_id)
    try:
        crud.delete_vehicle(db, vehicle_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

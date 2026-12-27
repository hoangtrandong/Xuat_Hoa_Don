from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import select, func
from typing import List

from app.core.auth import (
    ensure_entity_in_distributor_scope,
    get_current_user,
    require_screen_write_permission,
    resolve_distributor_scope,
)
from app.core.database import get_db
from app.models.supplier_dictionary import SupplierDictionary
from app.models.product import DistributorProduct, InvoiceProduct, Product
from app.models.user import User
from app.schemas.supplier_dictionary import (
    SupplierDictionaryCreate,
    SupplierDictionaryUpdate,
    SupplierDictionaryResponse,
)

router = APIRouter(
    prefix="/supplier-dictionaries",
    tags=["supplier-dictionaries"],
    dependencies=[Depends(require_screen_write_permission("products.suppliers"))],
)


@router.get("/", response_model=List[SupplierDictionaryResponse])
def list_supplier_dictionaries(
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lấy danh sách từ điển nhà cung cấp theo phạm vi NPP đang active kèm số lượng SKU."""
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id)
    stmt = select(SupplierDictionary).order_by(SupplierDictionary.id.asc())
    if effective_dist_id is not None:
        stmt = stmt.where(SupplierDictionary.distributor_id == effective_dist_id)
    items = db.scalars(stmt).all()

    # Đếm số lượng SKU theo bảng distributor_products trong cùng phạm vi NPP
    count_stmt = select(DistributorProduct.supplier, func.count(DistributorProduct.id)).group_by(
        DistributorProduct.supplier
    )
    if effective_dist_id is not None:
        count_stmt = count_stmt.where(DistributorProduct.distributor_id == effective_dist_id)
    counts = dict(db.execute(count_stmt).all())

    results = []
    for item in items:
        resp = SupplierDictionaryResponse.model_validate(item)
        resp.sku_count = counts.get(item.standard_name, 0)
        results.append(resp)
    return results


@router.post("/", response_model=SupplierDictionaryResponse, status_code=status.HTTP_201_CREATED)
def create_supplier_dictionary(
    payload: SupplierDictionaryCreate,
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Thêm nhà cung cấp chuẩn mới vào từ điển của NPP đang active."""
    effective_dist_id = resolve_distributor_scope(
        current_user,
        payload.distributor_id if payload.distributor_id is not None else distributor_id,
        require_for_write=True,
    )
    name_clean = payload.standard_name.strip()
    if not name_clean:
        raise HTTPException(status_code=400, detail="Tên nhà cung cấp chuẩn không được để trống.")

    existing = db.scalar(
        select(SupplierDictionary).where(
            SupplierDictionary.distributor_id == effective_dist_id,
            func.lower(SupplierDictionary.standard_name) == name_clean.lower(),
        )
    )
    if existing:
        raise HTTPException(status_code=409, detail=f"Nhà cung cấp '{name_clean}' đã tồn tại trong từ điển.")

    obj = SupplierDictionary(
        distributor_id=effective_dist_id,
        standard_name=name_clean,
        short_code=(payload.short_code or "").strip() or None,
        tax_codes=[t.strip() for t in payload.tax_codes if t.strip()],
        keywords=[k.strip() for k in payload.keywords if k.strip()],
        notes=(payload.notes or "").strip() or None,
        is_active=payload.is_active,
    )
    db.add(obj)
    db.commit()
    db.refresh(obj)
    resp = SupplierDictionaryResponse.model_validate(obj)
    resp.sku_count = 0
    return resp


@router.put("/{dict_id}", response_model=SupplierDictionaryResponse)
def update_supplier_dictionary(
    dict_id: int,
    payload: SupplierDictionaryUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Cập nhật thông tin từ điển nhà cung cấp trong phạm vi NPP."""
    obj = db.get(SupplierDictionary, dict_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhà cung cấp trong từ điển.")
    ensure_entity_in_distributor_scope(current_user, obj.distributor_id)

    old_name = obj.standard_name

    if payload.standard_name is not None:
        name_clean = payload.standard_name.strip()
        if not name_clean:
            raise HTTPException(status_code=400, detail="Tên nhà cung cấp không được để trống.")
        dup_stmt = select(SupplierDictionary).where(
            func.lower(SupplierDictionary.standard_name) == name_clean.lower(),
            SupplierDictionary.id != dict_id,
        )
        if obj.distributor_id is not None:
            dup_stmt = dup_stmt.where(SupplierDictionary.distributor_id == obj.distributor_id)
        else:
            dup_stmt = dup_stmt.where(SupplierDictionary.distributor_id.is_(None))
        existing = db.scalar(dup_stmt)
        if existing:
            raise HTTPException(status_code=409, detail=f"Tên nhà cung cấp '{name_clean}' đã được dùng.")
        obj.standard_name = name_clean

    if payload.short_code is not None:
        obj.short_code = payload.short_code.strip() or None
    if payload.tax_codes is not None:
        obj.tax_codes = [t.strip() for t in payload.tax_codes if t.strip()]
    if payload.keywords is not None:
        obj.keywords = [k.strip() for k in payload.keywords if k.strip()]
    if payload.notes is not None:
        obj.notes = payload.notes.strip() or None
    if payload.is_active is not None:
        obj.is_active = payload.is_active

    # Nếu đổi standard_name, chỉ cập nhật các sản phẩm thuộc đúng NPP của bản ghi từ điển này
    if payload.standard_name is not None and payload.standard_name != old_name:
        dp_q = db.query(DistributorProduct).filter(DistributorProduct.supplier == old_name)
        ip_q = db.query(InvoiceProduct).filter(InvoiceProduct.supplier == old_name)
        if obj.distributor_id is not None:
            dp_q = dp_q.filter(DistributorProduct.distributor_id == obj.distributor_id)
            ip_q = ip_q.filter(InvoiceProduct.distributor_id == obj.distributor_id)
        dp_q.update({"supplier": obj.standard_name})
        ip_q.update({"supplier": obj.standard_name})
        if obj.distributor_id is None:
            db.query(Product).filter(Product.supplier == old_name).update({"supplier": obj.standard_name})

    db.commit()
    db.refresh(obj)

    count_stmt = select(func.count(DistributorProduct.id)).where(
        DistributorProduct.supplier == obj.standard_name
    )
    if obj.distributor_id is not None:
        count_stmt = count_stmt.where(DistributorProduct.distributor_id == obj.distributor_id)
    sku_count = db.scalar(count_stmt) or 0

    resp = SupplierDictionaryResponse.model_validate(obj)
    resp.sku_count = sku_count
    return resp


@router.delete("/{dict_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_supplier_dictionary(
    dict_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Xóa nhà cung cấp khỏi từ điển của NPP."""
    obj = db.get(SupplierDictionary, dict_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhà cung cấp trong từ điển.")
    ensure_entity_in_distributor_scope(current_user, obj.distributor_id)
    db.delete(obj)
    db.commit()
    return None


@router.post("/apply-to-products")
def apply_dictionary_to_products(
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Quét và chuẩn hóa lại nhà cung cấp của sản phẩm theo từ điển."""
    resolve_distributor_scope(current_user, distributor_id)
    from app.crud.product import normalize_all_products_suppliers
    updated_count = normalize_all_products_suppliers(db)
    return {"success": True, "updated_count": updated_count}

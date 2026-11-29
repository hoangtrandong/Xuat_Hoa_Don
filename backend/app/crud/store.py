from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from typing import List, Optional

from app.models.customer import Store
from app.schemas.store import StoreCreate, StoreUpdate


def get(db: Session, store_id: int) -> Optional[Store]:
    return db.scalar(
        select(Store)
        .options(selectinload(Store.distributor), selectinload(Store.customers))
        .where(Store.id == store_id)
    )


def get_by_code(
    db: Session, code: str, distributor_id: Optional[int] = None
) -> Optional[Store]:
    stmt = select(Store).where(Store.code == code)
    if distributor_id is not None:
        stmt = stmt.where(Store.distributor_id == distributor_id)
    return db.scalar(stmt)


def list_(
    db: Session,
    skip: int = 0,
    limit: int = 1000,
    status: Optional[str] = None,
    distributor_id: Optional[int] = None,
) -> List[Store]:
    stmt = (
        select(Store)
        .options(selectinload(Store.distributor), selectinload(Store.customers))
        .order_by(Store.code)
        .offset(skip)
        .limit(limit)
    )
    if status:
        stmt = stmt.where(Store.status == status)
    if distributor_id is not None:
        stmt = stmt.where(Store.distributor_id == distributor_id)
    return list(db.execute(stmt).scalars().all())


def create(db: Session, obj_in: StoreCreate) -> Store:
    store = Store(**obj_in.model_dump())
    db.add(store)
    db.commit()
    return get(db, store.id) or store


def update(db: Session, store: Store, obj_in: StoreUpdate) -> Store:
    for field, value in obj_in.model_dump(exclude_unset=True).items():
        setattr(store, field, value)
    db.commit()
    return get(db, store.id) or store


def delete(db: Session, store: Store) -> None:
    # SET NULL giữ nguyên mã KH; chỉ xóa hồ sơ cửa hàng.
    db.delete(store)
    db.commit()


class StoreCRUD:
    get = staticmethod(get)
    get_by_code = staticmethod(get_by_code)
    list_ = staticmethod(list_)
    create = staticmethod(create)
    update = staticmethod(update)
    delete = staticmethod(delete)


store = StoreCRUD()
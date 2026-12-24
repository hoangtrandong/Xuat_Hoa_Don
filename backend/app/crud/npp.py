"""Quy đổi mã sản phẩm DMS sang bản ghi đại diện (canonical distributor_product_id).

Tồn kho, giữ chỗ và xuất kho đều lưu theo 1 bản ghi đại diện (MIN id theo distributor_sku)
trong bảng `distributor_products` để tránh chia đôi tồn kho khi 1 SKU gắn nhiều công ty quản lý.
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models.product import DistributorProduct


def npp_eager_options():
    """Eager-load invoice_product trên DistributorProduct để tránh N+1."""
    return selectinload(DistributorProduct.invoice_product)


def canonical_product_id(db: Session, product_id: int) -> int:
    dp = db.get(DistributorProduct, product_id)
    if not dp:
        raise ValueError(f"Không tìm thấy sản phẩm {product_id}.")
    sku_upper = (dp.distributor_sku or "").strip().upper()
    if not sku_upper:
        return product_id
    stmt = select(func.min(DistributorProduct.id)).where(
        func.upper(func.trim(DistributorProduct.distributor_sku)) == sku_upper
    )
    if dp.distributor_id is not None:
        stmt = stmt.where(DistributorProduct.distributor_id == dp.distributor_id)
    else:
        stmt = stmt.where(DistributorProduct.distributor_id.is_(None))
    rep_id = db.scalar(stmt)
    return int(rep_id) if rep_id is not None else product_id


class NppDirectory:
    """Bảng tra cứu mã SP DMS đại diện (canonical) nạp bằng 1 truy vấn duy nhất."""

    def __init__(self, db: Session):
        self.rep_of: dict[int, int] = {}
        self.labels: dict[int, tuple[str, str]] = {}
        rows = db.execute(
            select(
                DistributorProduct.id,
                DistributorProduct.distributor_id,
                DistributorProduct.distributor_sku,
                DistributorProduct.distributor_product_name,
            ).order_by(DistributorProduct.id.asc())
        ).all()
        first_by_scope_sku: dict[tuple[int | None, str], tuple[int, str, str]] = {}
        for dp_id, dist_id, sku, name in rows:
            sku_clean = (sku or "").strip()
            sku_key = sku_clean.upper()
            scope_key = (dist_id, sku_key)
            name_clean = (name or "").strip() or sku_clean
            if scope_key not in first_by_scope_sku:
                first_by_scope_sku[scope_key] = (dp_id, sku_clean, name_clean)
            rep_id, rep_sku, rep_name = first_by_scope_sku[scope_key]
            self.rep_of[dp_id] = rep_id
            self.labels[rep_id] = (rep_sku, rep_name)

    def canonical(self, product_id: int) -> int | None:
        return self.rep_of.get(product_id)

    def is_secondary(self, product_id: int) -> bool:
        rep = self.rep_of.get(product_id)
        return rep is not None and rep != product_id

    def label(self, product_id: int, fallback_code: str, fallback_name: str) -> tuple[str, str]:
        rep = self.rep_of.get(product_id)
        return self.labels.get(rep, (fallback_code, fallback_name)) if rep else (fallback_code, fallback_name)

    def code(self, product_id: int, fallback_code: str) -> str:
        rep = self.rep_of.get(product_id)
        return self.labels.get(rep, (fallback_code, ""))[0] if rep else fallback_code

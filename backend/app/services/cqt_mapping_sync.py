"""Helper đồng bộ bảng `cqt_product_mappings` (Phase 3A dual-write & startup backfill).

Đảm bảo mọi thao tác cập nhật trên `products` / `product_companies` / đồng bộ hóa đơn CQT
đều tự động phản ánh sang `cqt_product_mappings` để các service Thuế (Tồn kho thuế,
Tổng hợp & Xuất HĐĐT) có thể đọc trực tiếp từ `cqt_product_mappings` mà không lệch dữ liệu.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models.product import CqtProductMapping, Product, ProductCompany


def upsert_cqt_mapping(
    db: Session,
    *,
    cqt_sku: str,
    company_id: int | None = None,
    distributor_id: int | None = None,
    cqt_name: str | None = None,
    cqt_unit: str | None = None,
    supplier: str | None = None,
    vat_rate: float | None = None,
    cost_price: float | None = None,
    invoice_product_id: int | None = None,
    set_invoice_product: bool = False,
    conversion_num: int | None = None,
    conversion_den: int | None = None,
    invoice_name_override: str | None = None,
    invoice_unit_name: str | None = None,
    is_primary: bool | None = None,
    last_purchased_at: datetime | None = None,
    total_purchased_qty: float | None = None,
    status: str | None = None,
) -> CqtProductMapping | None:
    clean_sku = (cqt_sku or "").strip().upper()
    if not clean_sku:
        return None

    stmt = select(CqtProductMapping).where(
        func.upper(func.trim(CqtProductMapping.cqt_sku)) == clean_sku
    )
    if company_id is not None:
        stmt = stmt.where(CqtProductMapping.company_id == company_id)
    else:
        stmt = stmt.where(CqtProductMapping.company_id.is_(None))

    row = db.scalar(stmt)
    now = datetime.utcnow()
    if row is None:
        row = CqtProductMapping(
            distributor_id=distributor_id,
            company_id=company_id,
            cqt_sku=clean_sku,
            cqt_name=(cqt_name or clean_sku).strip()[:255],
            cqt_unit=cqt_unit,
            supplier=supplier,
            vat_rate=vat_rate,
            cost_price=float(cost_price or 0),
            invoice_product_id=invoice_product_id,
            conversion_num=max(1, int(conversion_num or 1)),
            conversion_den=max(1, int(conversion_den or 1)),
            invoice_name_override=invoice_name_override,
            invoice_unit_name=invoice_unit_name,
            is_primary=bool(is_primary) if is_primary is not None else False,
            last_purchased_at=last_purchased_at,
            total_purchased_qty=float(total_purchased_qty or 0),
            status=status or "active",
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        return row

    if distributor_id is not None and row.distributor_id is None:
        row.distributor_id = distributor_id
    if cqt_name and cqt_name.strip():
        row.cqt_name = cqt_name.strip()[:255]
    if cqt_unit:
        row.cqt_unit = cqt_unit
    if supplier:
        row.supplier = supplier
    if vat_rate is not None:
        row.vat_rate = vat_rate
    if cost_price is not None and float(cost_price) > 0:
        row.cost_price = float(cost_price)
    if set_invoice_product or invoice_product_id is not None:
        row.invoice_product_id = invoice_product_id
    if conversion_num is not None:
        row.conversion_num = max(1, int(conversion_num))
    if conversion_den is not None:
        row.conversion_den = max(1, int(conversion_den))
    if invoice_name_override is not None:
        row.invoice_name_override = invoice_name_override
    if invoice_unit_name is not None:
        row.invoice_unit_name = invoice_unit_name
    if is_primary is not None:
        row.is_primary = bool(is_primary)
    if last_purchased_at is not None:
        row.last_purchased_at = last_purchased_at
    if total_purchased_qty is not None:
        row.total_purchased_qty = float(total_purchased_qty)
    if status:
        row.status = status
    row.updated_at = now
    return row


def sync_cqt_mapping_from_product_company(
    db: Session,
    product: Product,
    link: ProductCompany | None = None,
    distributor_id: int | None = None,
) -> CqtProductMapping | None:
    if not product or not (product.sku or "").strip():
        return None
    unit_name = None
    if getattr(product, "unit", None) is not None:
        unit_name = getattr(product.unit, "name", None)
    if link is not None:
        return upsert_cqt_mapping(
            db,
            cqt_sku=product.sku,
            company_id=link.company_id,
            distributor_id=distributor_id or (link.company.distributor_id if getattr(link, "company", None) else None),
            cqt_name=product.name,
            cqt_unit=unit_name,
            supplier=product.supplier,
            vat_rate=product.vat_rate,
            cost_price=float(product.cost_price or 0),
            invoice_product_id=link.invoice_product_id if link.invoice_product_id is not None else product.invoice_product_id,
            set_invoice_product=True,
            conversion_num=link.conversion_num,
            conversion_den=link.conversion_den,
            invoice_name_override=link.invoice_name_override,
            invoice_unit_name=link.invoice_unit_name,
            is_primary=link.is_primary,
            last_purchased_at=link.last_purchased_at,
            total_purchased_qty=link.total_purchased_qty,
            status=link.status or product.status,
        )
    return upsert_cqt_mapping(
        db,
        cqt_sku=product.sku,
        company_id=None,
        distributor_id=distributor_id,
        cqt_name=product.name,
        cqt_unit=unit_name,
        supplier=product.supplier,
        vat_rate=product.vat_rate,
        cost_price=float(product.cost_price or 0),
        invoice_product_id=product.invoice_product_id,
        set_invoice_product=True,
        status=product.status,
    )


def ensure_cqt_mappings_backfilled_pg(engine: Any) -> None:
    """Startup safety-net trên PostgreSQL: đảm bảo `cqt_product_mappings` luôn có index và được backfill 1 lần nếu đang rỗng."""
    if engine.dialect.name != "postgresql":
        return
    with engine.connect() as conn:
        conn.execute(text("SET lock_timeout = '5s'"))
        conn.execute(text("SET statement_timeout = '30s'"))
        conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_cqt_mappings_null_company_sku "
                "ON cqt_product_mappings (UPPER(TRIM(cqt_sku))) WHERE company_id IS NULL"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_cqt_mappings_sku_upper "
                "ON cqt_product_mappings (UPPER(TRIM(cqt_sku)))"
            )
        )
        existing_cnt = conn.execute(text("SELECT COUNT(*) FROM cqt_product_mappings")).scalar() or 0
        if existing_cnt > 0:
            conn.commit()
            return

        has_products = bool(
            conn.execute(
                text(
                    "SELECT 1 FROM pg_tables WHERE schemaname = current_schema() AND tablename = 'products'"
                )
            ).scalar()
        )
        if not has_products:
            conn.commit()
            return

        conn.execute(
            text(
                """
                INSERT INTO cqt_product_mappings (
                    distributor_id, company_id, cqt_sku, cqt_name, cqt_unit, supplier,
                    vat_rate, cost_price, invoice_product_id, conversion_num, conversion_den,
                    invoice_name_override, invoice_unit_name, is_primary, last_purchased_at,
                    total_purchased_qty, status, created_at, updated_at
                )
                SELECT DISTINCT ON (pc.company_id, UPPER(TRIM(p.sku)))
                    c.distributor_id,
                    pc.company_id,
                    UPPER(TRIM(p.sku)),
                    COALESCE(p.name, p.sku),
                    u.name,
                    p.supplier,
                    p.vat_rate,
                    COALESCE(p.cost_price, 0),
                    COALESCE(pc.invoice_product_id, p.invoice_product_id),
                    GREATEST(COALESCE(pc.conversion_num, 1), 1),
                    GREATEST(COALESCE(pc.conversion_den, 1), 1),
                    pc.invoice_name_override,
                    pc.invoice_unit_name,
                    COALESCE(pc.is_primary, FALSE),
                    pc.last_purchased_at,
                    COALESCE(pc.total_purchased_qty, 0),
                    COALESCE(pc.status, p.status, 'active'),
                    COALESCE(pc.created_at, p.created_at, NOW()),
                    NOW()
                FROM product_companies pc
                JOIN products p ON p.id = pc.product_id
                LEFT JOIN companies c ON c.id = pc.company_id
                LEFT JOIN product_units u ON u.id = p.unit_id
                WHERE p.sku IS NOT NULL AND TRIM(p.sku) <> ''
                ORDER BY pc.company_id, UPPER(TRIM(p.sku)), pc.is_primary DESC, pc.id ASC
                ON CONFLICT DO NOTHING
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO cqt_product_mappings (
                    distributor_id, company_id, cqt_sku, cqt_name, cqt_unit, supplier,
                    vat_rate, cost_price, invoice_product_id, conversion_num, conversion_den,
                    is_primary, total_purchased_qty, status, created_at, updated_at
                )
                SELECT DISTINCT ON (UPPER(TRIM(p.sku)))
                    NULL,
                    NULL,
                    UPPER(TRIM(p.sku)),
                    COALESCE(p.name, p.sku),
                    u.name,
                    p.supplier,
                    p.vat_rate,
                    COALESCE(p.cost_price, 0),
                    p.invoice_product_id,
                    1,
                    1,
                    FALSE,
                    0,
                    COALESCE(p.status, 'active'),
                    COALESCE(p.created_at, NOW()),
                    NOW()
                FROM products p
                LEFT JOIN product_units u ON u.id = p.unit_id
                WHERE p.sku IS NOT NULL AND TRIM(p.sku) <> ''
                  AND NOT EXISTS (
                      SELECT 1 FROM product_companies pc WHERE pc.product_id = p.id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM cqt_product_mappings m
                      WHERE m.company_id IS NULL AND UPPER(TRIM(m.cqt_sku)) = UPPER(TRIM(p.sku))
                  )
                ORDER BY UPPER(TRIM(p.sku)), p.id ASC
                ON CONFLICT DO NOTHING
                """
            )
        )
        conn.commit()

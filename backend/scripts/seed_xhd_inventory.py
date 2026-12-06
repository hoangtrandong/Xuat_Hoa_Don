"""Seed mock inventory stock (default: 10000 cartons per XHD / InvoiceProduct code)."""

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from app.core.database import SessionLocal, engine
from app.models.inventory import (
    InventoryLot,
    InventoryTransaction,
    Warehouse,
    WarehouseLocation,
)
from app.models.product import (
    InvoiceProduct,
    Product,
    ProductCategory,
    ProductUnit,
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--warehouse-id",
        type=int,
        default=None,
        help="Target warehouse ID (defaults to the first warehouse in DB)",
    )
    parser.add_argument(
        "--distributor-id",
        type=int,
        default=None,
        help="Optional filter by distributor_id on invoice_products",
    )
    parser.add_argument(
        "--cartons",
        type=int,
        default=10000,
        help="Number of cartons (thùng) to seed per XHD product (default: 10000)",
    )
    parser.add_argument(
        "--unit-mode",
        choices=("carton", "raw"),
        default="carton",
        help="'carton' multiplies by product.boxes_per_carton (default); 'raw' uses cartons value directly",
    )
    parser.add_argument(
        "--locations",
        type=str,
        default="A101,A102,B101,B102,C101",
        help="Comma-separated warehouse location codes to mock & distribute lots across (default: A101,A102,B101,B102,C101)",
    )
    parser.add_argument(
        "--lots-per-product",
        type=int,
        default=3,
        help="Number of FEFO lots (distinct locations & expiry dates) per product (default: 3)",
    )
    parser.add_argument(
        "--create-missing-products",
        action="store_true",
        default=True,
        help="Create a Product record linked to InvoiceProduct if none exists (default: True)",
    )
    parser.add_argument(
        "--no-create-missing-products",
        dest="create_missing_products",
        action="store_false",
        help="Skip InvoiceProducts that do not have a linked Product record",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow seeding even if a previous MOCK-XHD seed exists for that product",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write inventory lots and opening transactions (without this flag, runs in DRY RUN mode)",
    )
    parser.add_argument(
        "--allow-remote-db",
        action="store_true",
        help="Permit writes when the configured database host is not localhost",
    )
    return parser.parse_args()


def _get_or_create_default_category(db) -> ProductCategory:
    cat = db.scalar(select(ProductCategory).order_by(ProductCategory.id).limit(1))
    if cat:
        return cat
    cat = ProductCategory(code="GENERAL", name="Hàng hóa chung", description="Auto-created for mock XHD stock")
    db.add(cat)
    db.flush()
    return cat


def _get_or_create_default_unit(db) -> ProductUnit:
    unit = db.scalar(select(ProductUnit).where(ProductUnit.code == "THUNG").limit(1))
    if not unit:
        unit = db.scalar(select(ProductUnit).order_by(ProductUnit.id).limit(1))
    if unit:
        return unit
    unit = ProductUnit(code="THUNG", name="Thùng")
    db.add(unit)
    db.flush()
    return unit


def _split_quantity(total_qty: int, parts: int) -> list[int]:
    """Split total_qty into `parts` positive chunks (e.g. 30% / 30% / 40% for 3 lots)."""
    if parts <= 1 or total_qty <= 1:
        return [total_qty]
    if parts == 3:
        q1 = max(1, (total_qty * 3) // 10)
        q2 = max(1, (total_qty * 3) // 10)
        q3 = total_qty - q1 - q2
        return [q for q in (q1, q2, q3) if q > 0]
    base, rem = divmod(total_qty, parts)
    return [base + (1 if i < rem else 0) for i in range(parts) if base + (1 if i < rem else 0) > 0]


def _build_fefo_expiries(now: datetime, count: int, seed_idx: int) -> list[datetime]:
    """Generate distinct FEFO expiry dates (near, mid, far) with slight deterministic offset per product."""
    base_offsets = [45, 150, 330, 240, 90]
    jitter = (seed_idx % 7) * 3  # 0..18 days variation so SKUs don't all share the exact same date
    days_list = sorted(base_offsets[i % len(base_offsets)] + jitter + (i // len(base_offsets)) * 60 for i in range(count))
    return [(now + timedelta(days=d)).replace(hour=0, minute=0, second=0, microsecond=0) for d in days_list]


def main() -> None:
    args = _parse_args()
    if args.cartons <= 0:
        raise SystemExit("--cartons must be greater than 0.")
    if args.lots_per_product <= 0:
        raise SystemExit("--lots-per-product must be greater than 0.")

    location_codes = [c.strip().upper() for c in args.locations.split(",") if c.strip()]
    if not location_codes:
        raise SystemExit("--locations must contain at least one location code.")

    host = engine.url.host or ""
    if args.apply and host not in {"localhost", "127.0.0.1", "::1"} and not args.allow_remote_db:
        raise SystemExit(
            f"Refusing to write to remote database host '{host}'. "
            "Pass --allow-remote-db to confirm writing to this database."
        )

    ref_code = f"MOCK-XHD-{args.cartons}T"
    now = datetime.utcnow()

    with SessionLocal() as db:
        if args.warehouse_id is not None:
            warehouse = db.get(Warehouse, args.warehouse_id)
            if not warehouse:
                raise SystemExit(f"Warehouse id {args.warehouse_id} not found.")
        else:
            warehouse = db.scalar(select(Warehouse).order_by(Warehouse.id).limit(1))
            if not warehouse:
                raise SystemExit("No warehouse found in database.")

        ip_stmt = select(InvoiceProduct).where(InvoiceProduct.status == "active").order_by(InvoiceProduct.id)
        if args.distributor_id is not None:
            ip_stmt = ip_stmt.where(InvoiceProduct.distributor_id == args.distributor_id)
        invoice_products = db.scalars(ip_stmt).all()
        if not invoice_products:
            raise SystemExit("No active InvoiceProduct (mã sản phẩm XHD) records found.")

        all_products = db.scalars(select(Product)).all()
        by_ip_id: dict[int, Product] = {}
        by_sku_upper: dict[str, Product] = {}
        for p in all_products:
            if p.invoice_product_id and p.invoice_product_id not in by_ip_id:
                by_ip_id[p.invoice_product_id] = p
            if p.sku:
                by_sku_upper[p.sku.strip().upper()] = p

        existing_seeded_product_ids = set(
            db.scalars(
                select(InventoryTransaction.product_id).where(
                    InventoryTransaction.warehouse_id == warehouse.id,
                    InventoryTransaction.ref_code == ref_code,
                )
            ).all()
        )

        existing_locations = {
            loc.code.strip().upper(): loc
            for loc in db.scalars(
                select(WarehouseLocation).where(WarehouseLocation.warehouse_id == warehouse.id)
            ).all()
        }

        planned = []
        skipped_existing = 0
        skipped_missing_product = 0
        to_create_products = []

        for idx, ip in enumerate(invoice_products):
            code_upper = (ip.code or "").strip().upper()
            product = by_ip_id.get(ip.id) or by_sku_upper.get(code_upper)
            if product is None:
                if not args.create_missing_products:
                    skipped_missing_product += 1
                    continue
                to_create_products.append(ip)
                boxes_per_carton = 1
                total_qty = args.cartons if args.unit_mode == "raw" else args.cartons * boxes_per_carton
                sku = ip.code.strip()
            else:
                if not args.force and product.id in existing_seeded_product_ids:
                    skipped_existing += 1
                    continue
                boxes_per_carton = max(int(product.boxes_per_carton or 1), 1)
                total_qty = args.cartons if args.unit_mode == "raw" else args.cartons * boxes_per_carton
                sku = product.sku

            quantities = _split_quantity(total_qty, args.lots_per_product)
            expiries = _build_fefo_expiries(now, len(quantities), idx)
            lots_plan = []
            for lot_i, (q, exp) in enumerate(zip(quantities, expiries)):
                loc_code = location_codes[(idx + lot_i) % len(location_codes)]
                lots_plan.append({
                    "location_code": loc_code,
                    "expiry_date": exp,
                    "quantity": q,
                })

            planned.append({
                "invoice_product": ip,
                "product": product,
                "sku": sku,
                "boxes_per_carton": boxes_per_carton,
                "total_quantity": total_qty,
                "lots": lots_plan,
            })

        total_lots_planned = sum(len(item["lots"]) for item in planned)
        missing_locs = [c for c in location_codes if c not in existing_locations]

        print(f"Database : {engine.url.drivername}://{host}/{engine.url.database}")
        print(f"Warehouse: {warehouse.code} - {warehouse.name} (id={warehouse.id})")
        print(f"Locations: {', '.join(location_codes)}" + (f" (will create: {', '.join(missing_locs)})" if missing_locs else ""))
        print(f"Active XHD products: {len(invoice_products)}")
        print(
            f"To seed  : {len(planned)} products -> {total_lots_planned} FEFO lots "
            f"({args.cartons} cartons/product, {args.lots_per_product} lots/product, mode={args.unit_mode})"
        )
        if to_create_products:
            print(f"New Product rows to auto-create: {len(to_create_products)}")
        if skipped_existing:
            print(f"Skipped (already seeded with {ref_code}): {skipped_existing}")
        if skipped_missing_product:
            print(f"Skipped (no linked Product): {skipped_missing_product}")

        for item in planned[:10]:
            ip = item["invoice_product"]
            lots_summary = ", ".join(
                f"{l['location_code']}@{l['expiry_date'].strftime('%d/%m/%Y')}:{l['quantity']}"
                for l in item["lots"]
            )
            print(f"  {ip.code:>16} | bpc={item['boxes_per_carton']:>2} | {lots_summary}")
        if len(planned) > 10:
            print(f"  ... and {len(planned) - 10} more products")

        if not args.apply:
            print("\nDRY RUN — no data was written. Pass --apply (and --allow-remote-db if remote) to execute.")
            return

        if not planned:
            print("Nothing to seed.")
            return

        for code in location_codes:
            if code not in existing_locations:
                loc = WarehouseLocation(
                    warehouse_id=warehouse.id,
                    code=code,
                    name=f"Kệ {code}",
                )
                db.add(loc)
                db.flush()
                existing_locations[code] = loc

        default_cat = _get_or_create_default_category(db) if to_create_products else None
        default_unit = _get_or_create_default_unit(db) if to_create_products else None

        created_lots = 0
        updated_lots = 0
        for item in planned:
            ip: InvoiceProduct = item["invoice_product"]
            product: Product | None = item["product"]
            if product is None:
                product = Product(
                    sku=ip.code.strip()[:30],
                    name=ip.name[:200],
                    category_id=default_cat.id,
                    unit_id=default_unit.id,
                    supplier=ip.supplier or None,
                    vat_rate=ip.vat_rate,
                    boxes_per_carton=1,
                    status="active",
                    sync_source="MOCK_XHD",
                    invoice_product_id=ip.id,
                )
                db.add(product)
                db.flush()

            for lot_i, lot_spec in enumerate(item["lots"], start=1):
                loc = existing_locations[lot_spec["location_code"]]
                exp = lot_spec["expiry_date"]
                target_qty = lot_spec["quantity"]
                lot_number = f"MOCK-{product.sku}-{loc.code}-{exp.strftime('%y%m%d')}-{lot_i}"

                existing_lot = db.scalar(
                    select(InventoryLot).where(
                        InventoryLot.warehouse_id == warehouse.id,
                        InventoryLot.location_id == loc.id,
                        InventoryLot.product_id == product.id,
                        InventoryLot.lot_number == lot_number,
                        InventoryLot.expiry_date == exp,
                    )
                )

                if existing_lot is not None:
                    delta = target_qty - int(existing_lot.quantity_on_hand or 0)
                    if delta == 0:
                        continue
                    existing_lot.quantity_on_hand = target_qty
                    db.flush()
                    db.add(
                        InventoryTransaction(
                            code=f"MXHD-{uuid4().hex[:20].upper()}",
                            type="ADJUST",
                            warehouse_id=warehouse.id,
                            product_id=product.id,
                            quantity=delta,
                            unit_cost=product.cost_price or 0.0,
                            ref_type="ADJ",
                            ref_code=ref_code,
                            note=f"Cập nhật mock XHD {ip.code} @ {loc.code} HSD {exp.strftime('%d/%m/%Y')} -> {target_qty}",
                            created_by="seed-xhd-inventory",
                            lot_id=existing_lot.id,
                            location_id=loc.id,
                            expiry_date=exp,
                        )
                    )
                    updated_lots += 1
                    continue

                lot = InventoryLot(
                    warehouse_id=warehouse.id,
                    product_id=product.id,
                    location_id=loc.id,
                    lot_number=lot_number,
                    expiry_date=exp,
                    quantity_on_hand=target_qty,
                    unit_cost=product.cost_price or 0.0,
                )
                db.add(lot)
                db.flush()

                db.add(
                    InventoryTransaction(
                        code=f"MXHD-{uuid4().hex[:20].upper()}",
                        type="OPENING",
                        warehouse_id=warehouse.id,
                        product_id=product.id,
                        quantity=target_qty,
                        unit_cost=product.cost_price or 0.0,
                        ref_type="OPENING",
                        ref_code=ref_code,
                        note=f"Mock XHD {ip.code} @ {loc.code} HSD {exp.strftime('%d/%m/%Y')}",
                        created_by="seed-xhd-inventory",
                        lot_id=lot.id,
                        location_id=loc.id,
                        expiry_date=exp,
                    )
                )
                created_lots += 1

        db.commit()
        print(
            f"\nDone! Created {created_lots} and updated {updated_lots} FEFO lots "
            f"across {len(location_codes)} locations ({ref_code}) in warehouse {warehouse.code}."
        )


if __name__ == "__main__":
    main()

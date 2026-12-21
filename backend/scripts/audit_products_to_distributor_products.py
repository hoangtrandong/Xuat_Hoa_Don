"""Audit & stock reconciliation script before/after migrating FKs from `products` to `distributor_products`.

Usage:
    python -m scripts.audit_products_to_distributor_products --mode before --out stock_before.json
    alembic upgrade head
    python -m scripts.audit_products_to_distributor_products --mode after --compare stock_before.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from sqlalchemy import text

from app.core.database import SessionLocal


def _snapshot_stock_by_sku(db, mode: str) -> dict:
    if mode == "before":
        sql = text(
            """
            SELECT
                l.warehouse_id,
                UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku))) AS sku,
                COALESCE(SUM(l.quantity_on_hand), 0) AS qty_on_hand,
                COALESCE(SUM(l.locked_quantity), 0) AS qty_locked,
                COUNT(*) AS lot_count
            FROM inventory_lots l
            JOIN products p ON p.id = l.product_id
            GROUP BY l.warehouse_id, UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku)))
            ORDER BY l.warehouse_id, sku
            """
        )
    else:
        sql = text(
            """
            SELECT
                l.warehouse_id,
                UPPER(TRIM(dp.distributor_sku)) AS sku,
                COALESCE(SUM(l.quantity_on_hand), 0) AS qty_on_hand,
                COALESCE(SUM(l.locked_quantity), 0) AS qty_locked,
                COUNT(*) AS lot_count
            FROM inventory_lots l
            JOIN distributor_products dp ON dp.id = l.product_id
            GROUP BY l.warehouse_id, UPPER(TRIM(dp.distributor_sku))
            ORDER BY l.warehouse_id, sku
            """
        )

    rows = db.execute(sql).mappings().all()
    stock = {}
    for r in rows:
        key = f"{r['warehouse_id']}|{r['sku']}"
        stock[key] = {
            "warehouse_id": int(r["warehouse_id"]),
            "sku": r["sku"],
            "qty_on_hand": int(r["qty_on_hand"] or 0),
            "qty_locked": int(r["qty_locked"] or 0),
            "lot_count": int(r["lot_count"] or 0),
        }
    return stock


def _audit_missing_in_dp(db) -> list[dict]:
    sql = text(
        """
        SELECT
            p.id,
            p.sku,
            p.npp_code,
            p.name,
            COALESCE((SELECT SUM(quantity_on_hand) FROM inventory_lots l WHERE l.product_id = p.id), 0) AS lot_qty
        FROM products p
        WHERE NOT EXISTS (
            SELECT 1 FROM distributor_products dp
            WHERE UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku)))
               OR UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(p.sku))
        )
        ORDER BY lot_qty DESC, p.id ASC
        """
    )
    return [dict(r) for r in db.execute(sql).mappings().all()]


def _audit_duplicate_dp_skus(db) -> list[dict]:
    sql = text(
        """
        SELECT
            UPPER(TRIM(distributor_sku)) AS sku,
            COUNT(*) AS row_count,
            MIN(id) AS canonical_id
        FROM distributor_products
        GROUP BY UPPER(TRIM(distributor_sku))
        HAVING COUNT(*) > 1
        ORDER BY row_count DESC, sku ASC
        """
    )
    return [dict(r) for r in db.execute(sql).mappings().all()]


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit & compare stock before/after products -> distributor_products migration.")
    parser.add_argument("--mode", choices=("before", "after"), required=True)
    parser.add_argument("--out", type=Path, default=None, help="Write JSON snapshot to file")
    parser.add_argument("--compare", type=Path, default=None, help="Compare current snapshot against a previous JSON file")
    args = parser.parse_args()

    with SessionLocal() as db:
        stock = _snapshot_stock_by_sku(db, args.mode)
        result = {
            "mode": args.mode,
            "total_sku_buckets": len(stock),
            "total_qty_on_hand": sum(v["qty_on_hand"] for v in stock.values()),
            "total_qty_locked": sum(v["qty_locked"] for v in stock.values()),
            "stock": stock,
        }
        if args.mode == "before":
            missing = _audit_missing_in_dp(db)
            dups = _audit_duplicate_dp_skus(db)
            result["missing_in_distributor_products_count"] = len(missing)
            result["missing_in_distributor_products_sample"] = missing[:20]
            result["duplicate_distributor_skus_count"] = len(dups)
            result["duplicate_distributor_skus_sample"] = dups[:20]

    print(
        f"[{args.mode.upper()}] Buckets={result['total_sku_buckets']} | "
        f"TotalOnHand={result['total_qty_on_hand']} | TotalLocked={result['total_qty_locked']}"
    )
    if args.mode == "before":
        print(
            f"  Missing in distributor_products: {result['missing_in_distributor_products_count']} | "
            f"Duplicate SKUs across companies: {result['duplicate_distributor_skus_count']}"
        )

    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  Saved snapshot to {args.out}")

    if args.compare:
        prev = json.loads(args.compare.read_text(encoding="utf-8"))
        prev_stock = prev.get("stock", {})
        all_keys = sorted(set(prev_stock.keys()) | set(stock.keys()))
        diffs = []
        for k in all_keys:
            a = prev_stock.get(k, {"qty_on_hand": 0, "qty_locked": 0})
            b = stock.get(k, {"qty_on_hand": 0, "qty_locked": 0})
            if a["qty_on_hand"] != b["qty_on_hand"] or a["qty_locked"] != b["qty_locked"]:
                diffs.append({"key": k, "before": a, "after": b})
        if diffs:
            print(f"ERROR: Found {len(diffs)} stock discrepancies!")
            for d in diffs[:20]:
                print(" ", d)
            return 1
        print("OK: 0 stock discrepancies between before and after migration!")
    return 0


if __name__ == "__main__":
    sys.exit(main())

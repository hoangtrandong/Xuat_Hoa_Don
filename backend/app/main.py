import logging
import os
from pathlib import Path
import re
import time
import traceback
import asyncio
import uuid
from contextlib import asynccontextmanager

from alembic import command
from alembic.config import Config
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

if hasattr(asyncio, "WindowsProactorEventLoopPolicy"):
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
from app.core.config import settings
from app.core.auth import require_endpoint_permission
from app.core.audit import record_audit_log
from app.core.admin_bootstrap import bootstrap_administrator_from_environment, sync_default_roles
from app.api.v1.router import api_router
from app.api.v1.endpoints.auth import router as auth_router
from scripts.vinamilk_login import configure_playwright_browser_path

configure_playwright_browser_path()

logger = logging.getLogger(__name__)


def run_database_migrations() -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    alembic_config = Config(str(backend_dir / "alembic.ini"))
    alembic_config.set_main_option("script_location", str(backend_dir / "app" / "db" / "migrations"))
    alembic_config.set_main_option("sqlalchemy.url", settings.sqlalchemy_database_uri)
    try:
        command.upgrade(alembic_config, "head")
        logger.info("Database migration completed successfully.")
    except Exception as exc:
        if settings.ALLOW_MIGRATION_STAMP_FALLBACK:
            logger.warning(
                "Database migration upgrade encountered an issue: %s. "
                "ALLOW_MIGRATION_STAMP_FALLBACK=true -> attempting to stamp head...",
                exc,
            )
            try:
                command.stamp(alembic_config, "head")
                logger.info("Database schema stamped to head successfully.")
                return
            except Exception as stamp_exc:
                logger.error("Could not stamp alembic head: %s.", stamp_exc)
        logger.error("Database migration failed: %s", exc, exc_info=True)
        raise


def _ensure_business_product_fks_to_dp(engine) -> None:
    """Safety-net chạy lúc startup (không phụ thuộc alembic_version):
    đảm bảo toàn bộ 13 bảng nghiệp vụ trỏ FK sang `distributor_products(id)` thay vì bảng `products` cũ.
    """
    from sqlalchemy import text

    if engine.dialect.name != "postgresql":
        return

    business_fks: list[tuple[str, str, str | None]] = [
        ("inventory_lots", "product_id", None),
        ("inventory_transactions", "product_id", None),
        ("inventory_transfer_items", "product_id", None),
        ("supplier_goods_discrepancies", "product_id", None),
        ("employee_borrow_entries", "product_id", None),
        ("delivery_request_items", "product_id", None),
        ("delivery_request_order_items", "product_id", None),
        ("delivery_order_items", "product_id", None),
        ("delivery_return_items", "product_id", None),
        ("sales_order_items", "product_id", None),
        ("price_list_items", "product_id", None),
        ("promotion_items", "product_id", None),
        ("promotion_rules", "reward_product_id", None),
        ("promotion_rule_reward_products", "product_id", "CASCADE"),
    ]

    with engine.connect() as conn:
        conn.execute(text("SET lock_timeout = '15s'"))
        conn.execute(text("SET statement_timeout = '60s'"))

        # Kiểm tra nhanh trên pg_constraint xem có bảng nào còn FK trỏ sang `products` không
        legacy_fk_rows = conn.execute(
            text(
                """
                SELECT
                    c.conname,
                    t.relname AS table_name,
                    a.attname AS col_name,
                    rt.relname AS ref_table
                FROM pg_constraint c
                JOIN pg_class t ON t.oid = c.conrelid
                JOIN pg_class rt ON rt.oid = c.confrelid
                JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(c.conkey)
                WHERE c.contype = 'f'
                  AND rt.relname IN ('products', 'distributor_products')
                  AND t.relname = ANY(:tables)
                """
            ),
            {"tables": [t for t, _, _ in business_fks]},
        ).all()

        fks_by_tc: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for conname, tname, cname, rname in legacy_fk_rows:
            fks_by_tc.setdefault((tname, cname), []).append((conname, rname))

        existing_tables = {
            r[0]
            for r in conn.execute(
                text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
                )
            ).all()
        }
        if "distributor_products" not in existing_tables:
            return

        pending_targets = []
        for tname, cname, ondel in business_fks:
            if tname not in existing_tables:
                continue
            entries = fks_by_tc.get((tname, cname), [])
            has_prod_fk = any(ref == "products" for _, ref in entries)
            has_dp_fk = any(ref == "distributor_products" for _, ref in entries)
            if has_prod_fk or not has_dp_fk:
                pending_targets.append((tname, cname, ondel, entries, has_prod_fk))

        if not pending_targets:
            return

        logger.info(
            "Startup FK safety-net: migrating %d table(s) from legacy products -> distributor_products...",
            len(pending_targets),
        )
        has_legacy_products = "products" in existing_tables

        if has_legacy_products:
            with conn.begin_nested():
                conn.execute(
                    text(
                        """
                        INSERT INTO distributor_products (
                            distributor_id, distributor_name, distributor_sku, distributor_product_name,
                            invoice_product_id, conversion_num, conversion_den, supplier, unit,
                            unit_price, boxes_per_carton, company_id, status, created_at, updated_at
                        )
                        SELECT DISTINCT ON (UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku))))
                            NULL, '',
                            UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku))),
                            COALESCE(NULLIF(p.internal_name, ''), p.name, p.sku),
                            p.invoice_product_id, 1, 1,
                            COALESCE(p.supplier, ''),
                            COALESCE(NULLIF(p.internal_unit, ''), u.code, 'HOP'),
                            COALESCE(p.base_price, 0),
                            GREATEST(COALESCE(p.boxes_per_carton, 1), 1),
                            NULL, COALESCE(p.status, 'active'),
                            COALESCE(p.created_at, NOW()), NOW()
                        FROM products p
                        LEFT JOIN product_units u ON u.id = p.unit_id
                        WHERE COALESCE(NULLIF(TRIM(p.npp_code), ''), NULLIF(TRIM(p.sku), '')) IS NOT NULL
                          AND NOT EXISTS (
                            SELECT 1 FROM distributor_products dp
                            WHERE UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku)))
                               OR UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(p.sku))
                          )
                        ORDER BY UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku))), p.id ASC
                        ON CONFLICT DO NOTHING
                        """
                    )
                )
            conn.execute(text("DROP TABLE IF EXISTS _tmp_legacy_product_map"))
            conn.execute(
                text(
                    """
                    CREATE TEMP TABLE _tmp_legacy_product_map AS
                    SELECT
                        p.id AS old_id,
                        COALESCE(
                            (SELECT MIN(dp.id) FROM distributor_products dp
                             WHERE UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(COALESCE(NULLIF(p.npp_code, ''), p.sku)))),
                            (SELECT MIN(dp.id) FROM distributor_products dp
                             WHERE UPPER(TRIM(dp.distributor_sku)) = UPPER(TRIM(p.sku)))
                        ) AS new_id
                    FROM products p
                    """
                )
            )

        for tname, cname, ondel, entries, has_prod_fk in pending_targets:
            # Bước 1: Drop mọi FK cũ trỏ sang `products` (savepoint riêng -> không bao giờ bị rollback bởi bước UPDATE)
            try:
                with conn.begin_nested():
                    for conname, ref in entries:
                        if ref == "products":
                            conn.execute(
                                text(f'ALTER TABLE "{tname}" DROP CONSTRAINT IF EXISTS "{conname}"')
                            )
            except Exception as drop_exc:
                logger.error("Startup FK safety-net DROP legacy FK failed for %s.%s: %s", tname, cname, drop_exc)
                continue

            # Bước 2: Remap old_id -> distributor_products.id (savepoint riêng để nếu 1 dòng lịch sử vướng constraint cũng không hoàn tác bước DROP FK)
            if has_legacy_products and has_prod_fk:
                try:
                    with conn.begin_nested():
                        if tname == "promotion_rule_reward_products":
                            conn.execute(
                                text(
                                    """
                                    DELETE FROM promotion_rule_reward_products t
                                    USING _tmp_legacy_product_map m
                                    WHERE t.product_id = m.old_id
                                      AND m.new_id IS NOT NULL
                                      AND EXISTS (
                                          SELECT 1
                                          FROM promotion_rule_reward_products t2
                                          LEFT JOIN _tmp_legacy_product_map m2 ON m2.old_id = t2.product_id
                                          WHERE t2.promotion_rule_id = t.promotion_rule_id
                                            AND COALESCE(m2.new_id, t2.product_id) = m.new_id
                                            AND t2.product_id < t.product_id
                                      )
                                    """
                                )
                            )
                        conn.execute(
                            text(
                                f"""
                                UPDATE "{tname}" t
                                SET "{cname}" = m.new_id
                                FROM _tmp_legacy_product_map m
                                WHERE t."{cname}" = m.old_id
                                  AND m.new_id IS NOT NULL
                                """
                            )
                        )
                except Exception as upd_exc:
                    logger.warning("Startup FK safety-net UPDATE remap warning for %s.%s: %s", tname, cname, upd_exc)

            # Bước 3: Gắn FK mới trỏ sang `distributor_products(id)` với NOT VALID (và VALIDATE nếu không còn orphan)
            try:
                with conn.begin_nested():
                    is_nullable = conn.execute(
                        text(
                            """
                            SELECT is_nullable FROM information_schema.columns
                            WHERE table_schema = current_schema()
                              AND table_name = :t AND column_name = :c
                            """
                        ),
                        {"t": tname, "c": cname},
                    ).scalar()
                    if str(is_nullable or "").upper() == "YES":
                        conn.execute(
                            text(
                                f"""
                                UPDATE "{tname}" t
                                SET "{cname}" = NULL
                                WHERE t."{cname}" IS NOT NULL
                                  AND NOT EXISTS (SELECT 1 FROM distributor_products dp WHERE dp.id = t."{cname}")
                                """
                            )
                        )

                    has_dp_fk = any(ref == "distributor_products" for _, ref in entries)
                    if not has_dp_fk:
                        fk_name = f"fk_{tname}_{cname}_dp"
                        on_del_sql = f" ON DELETE {ondel}" if ondel else ""
                        conn.execute(
                            text(
                                f'ALTER TABLE "{tname}" ADD CONSTRAINT "{fk_name}" '
                                f'FOREIGN KEY ("{cname}") REFERENCES "distributor_products" ("id"){on_del_sql} NOT VALID'
                            )
                        )
                        orphan_cnt = conn.execute(
                            text(
                                f"""
                                SELECT COUNT(*) FROM "{tname}" t
                                WHERE t."{cname}" IS NOT NULL
                                  AND NOT EXISTS (SELECT 1 FROM distributor_products dp WHERE dp.id = t."{cname}")
                                """
                            )
                        ).scalar()
                        if not orphan_cnt:
                            conn.execute(
                                text(f'ALTER TABLE "{tname}" VALIDATE CONSTRAINT "{fk_name}"')
                            )
                    logger.info("Startup FK safety-net: %s.%s -> distributor_products.id OK", tname, cname)
            except Exception as fk_add_exc:
                logger.error("Startup FK safety-net ADD dp FK failed for %s.%s: %s", tname, cname, fk_add_exc)

        if has_legacy_products:
            conn.execute(text("DROP TABLE IF EXISTS _tmp_legacy_product_map"))
        conn.commit()


@asynccontextmanager
async def lifespan(_: FastAPI):
    from sqlalchemy import text
    from app.core.database import Base, engine, init_db
    import app.models.multi_tenant_invoice  # noqa: F401

    got_bootstrap_lock = True
    lock_conn = None
    if engine.dialect.name == "postgresql":
        try:
            lock_conn = engine.connect()
            got_bootstrap_lock = bool(
                lock_conn.execute(text("SELECT pg_try_advisory_lock(88421901)")).scalar()
            )
        except Exception as lock_exc:
            logger.warning("Could not acquire startup advisory lock: %s", lock_exc)
            got_bootstrap_lock = False

    if not got_bootstrap_lock:
        logger.info("Another worker is running startup bootstrap; skipping duplicate DDL/seed in this worker.")
        if lock_conn is not None:
            lock_conn.close()
    else:
        try:
            if os.getenv("SKIP_LIFESPAN_MIGRATIONS", "").strip().lower() not in {"1", "true", "yes"}:
                run_database_migrations()
            try:
                if settings.ENABLE_STARTUP_DDL_SAFETY_NET:
                    Base.metadata.create_all(bind=engine)
                    init_db()
                with engine.connect() as conn:
                    if not settings.ENABLE_STARTUP_DDL_SAFETY_NET:
                        raise StopIteration("Startup DDL safety-net disabled via config")
                    if engine.dialect.name == "postgresql":
                        conn.execute(text("SET lock_timeout = '3s'"))
                        conn.execute(text("SET statement_timeout = '15s'"))
                    conn.execute(text("ALTER TABLE vinamilk_order_snapshots ADD COLUMN IF NOT EXISTS processing_status VARCHAR(40)"))
                    conn.execute(text("ALTER TABLE vinamilk_order_snapshots ADD COLUMN IF NOT EXISTS performed_by VARCHAR(120)"))
                    conn.execute(text("ALTER TABLE vinamilk_order_snapshots ADD COLUMN IF NOT EXISTS distributor_code VARCHAR(60)"))
                    conn.execute(text("ALTER TABLE vinamilk_order_snapshots ADD COLUMN IF NOT EXISTS sync_source VARCHAR(60)"))
                    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vinamilk_snap_dist_code ON vinamilk_order_snapshots (distributor_code)"))
                    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vinamilk_snap_sync_source ON vinamilk_order_snapshots (sync_source)"))
                    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vinamilk_snap_date_dist_src ON vinamilk_order_snapshots (order_created_date, distributor_code, sync_source)"))
                    conn.execute(text("ALTER TABLE vinamilk_order_snapshots ADD COLUMN IF NOT EXISTS is_synthetic BOOLEAN DEFAULT FALSE NOT NULL"))
                    conn.execute(text("ALTER TABLE employees ADD COLUMN IF NOT EXISTS nickname VARCHAR(100)"))
                    conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS distributor_id INTEGER REFERENCES distributors(id) ON DELETE SET NULL"))
                    conn.execute(text("ALTER TABLE customers ADD COLUMN IF NOT EXISTS phone VARCHAR(30)"))
                    # Multi-tenant isolation cho Công ty quản lý, Khách hàng, Cửa hàng
                    conn.execute(text("ALTER TABLE companies ADD COLUMN IF NOT EXISTS distributor_id INTEGER REFERENCES distributors(id) ON DELETE SET NULL"))
                    conn.execute(text("ALTER TABLE customers ADD COLUMN IF NOT EXISTS distributor_id INTEGER REFERENCES distributors(id) ON DELETE SET NULL"))
                    conn.execute(text("ALTER TABLE stores ADD COLUMN IF NOT EXISTS distributor_id INTEGER REFERENCES distributors(id) ON DELETE SET NULL"))
                    conn.execute(text("ALTER TABLE stores ADD COLUMN IF NOT EXISTS credit_limit NUMERIC(14, 2)"))
                    conn.execute(text("ALTER TABLE distributor_products ADD COLUMN IF NOT EXISTS unit_price NUMERIC(14, 2) DEFAULT 0 NOT NULL"))
                    conn.execute(text("ALTER TABLE distributor_products ADD COLUMN IF NOT EXISTS boxes_per_carton INTEGER DEFAULT 1 NOT NULL"))
                    conn.execute(text("ALTER TABLE distributor_products ADD COLUMN IF NOT EXISTS sales_manager_codes TEXT"))
                    # O2C Phase 1 columns safety-net (in case alembic migration was skipped/stamped)
                    conn.execute(text("ALTER TABLE delivery_requests ADD COLUMN IF NOT EXISTS vehicle_id INTEGER"))
                    conn.execute(text("ALTER TABLE delivery_requests ADD COLUMN IF NOT EXISTS driver_id INTEGER"))
                    conn.execute(text("ALTER TABLE delivery_requests ADD COLUMN IF NOT EXISTS route_code VARCHAR(60)"))
                    conn.execute(text("ALTER TABLE delivery_requests ADD COLUMN IF NOT EXISTS planned_weight_kg NUMERIC(12, 2) DEFAULT 0 NOT NULL"))
                    conn.execute(text("ALTER TABLE delivery_requests ADD COLUMN IF NOT EXISTS settled_at TIMESTAMP"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS source_type VARCHAR(30)"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS source_order_id INTEGER"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS store_id INTEGER"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS returned_amount NUMERIC(14, 2) DEFAULT 0 NOT NULL"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS net_amount NUMERIC(14, 2)"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS delivery_status VARCHAR(30) DEFAULT 'PENDING' NOT NULL"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMP"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS pod_image_url VARCHAR(500)"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS einvoice_status VARCHAR(30) DEFAULT 'NOT_ISSUED' NOT NULL"))
                    conn.execute(text("ALTER TABLE debt_transfers ADD COLUMN IF NOT EXISTS delivery_request_order_id INTEGER"))
                    conn.execute(text("ALTER TABLE debt_transfers ADD COLUMN IF NOT EXISTS pod_image_url VARCHAR(500)"))
                    conn.execute(text("ALTER TABLE debt_transfers ADD COLUMN IF NOT EXISTS rejected_by VARCHAR(120)"))
                    conn.execute(text("ALTER TABLE debt_transfers ADD COLUMN IF NOT EXISTS rejected_at TIMESTAMP"))
                    conn.execute(text("ALTER TABLE debt_transfers ADD COLUMN IF NOT EXISTS reject_reason VARCHAR(255)"))
                    conn.execute(text("ALTER TABLE debt_transfers ADD COLUMN IF NOT EXISTS override_limit_by VARCHAR(120)"))
                    conn.execute(text("ALTER TABLE debt_transfers ADD COLUMN IF NOT EXISTS override_limit_reason VARCHAR(255)"))
                    conn.execute(text("ALTER TABLE delivery_returns ADD COLUMN IF NOT EXISTS settlement_party_type VARCHAR(20) DEFAULT 'EMPLOYEE' NOT NULL"))
                    conn.execute(text("ALTER TABLE delivery_returns ADD COLUMN IF NOT EXISTS settlement_party_id INTEGER"))
                    conn.execute(text("ALTER TABLE delivery_returns ADD COLUMN IF NOT EXISTS return_type VARCHAR(30) DEFAULT 'STANDARD' NOT NULL"))
                    conn.execute(text("ALTER TABLE delivery_returns ADD COLUMN IF NOT EXISTS replacement_order_number VARCHAR(500)"))
                    conn.execute(text("ALTER TABLE delivery_returns ALTER COLUMN replacement_order_number TYPE VARCHAR(500)"))
                    conn.execute(text("ALTER TABLE delivery_order_items ADD COLUMN IF NOT EXISTS sale_qty INTEGER DEFAULT 0 NOT NULL"))
                    conn.execute(text("ALTER TABLE delivery_order_items ADD COLUMN IF NOT EXISTS promo_qty INTEGER DEFAULT 0 NOT NULL"))
                    conn.execute(text("ALTER TABLE delivery_order_items ADD COLUMN IF NOT EXISTS discount_amount NUMERIC(14, 2) DEFAULT 0 NOT NULL"))
                    conn.execute(text("ALTER TABLE delivery_returns ADD COLUMN IF NOT EXISTS warehouse_received_by VARCHAR(120)"))
                    conn.execute(text("ALTER TABLE delivery_returns ADD COLUMN IF NOT EXISTS warehouse_received_at TIMESTAMP"))
                    conn.execute(text("ALTER TABLE delivery_returns ADD COLUMN IF NOT EXISTS rejected_by VARCHAR(120)"))
                    conn.execute(text("ALTER TABLE delivery_returns ADD COLUMN IF NOT EXISTS rejected_at TIMESTAMP"))
                    conn.execute(text("ALTER TABLE delivery_returns ADD COLUMN IF NOT EXISTS reject_reason VARCHAR(255)"))
                    conn.execute(text("ALTER TABLE delivery_return_items ADD COLUMN IF NOT EXISTS actual_received_qty INTEGER"))
                    conn.execute(text("ALTER TABLE delivery_return_items ADD COLUMN IF NOT EXISTS lot_id INTEGER"))
                    conn.execute(text("ALTER TABLE delivery_return_items ADD COLUMN IF NOT EXISTS expiry_date TIMESTAMP"))
                    conn.execute(text("ALTER TABLE delivery_return_items ADD COLUMN IF NOT EXISTS item_condition VARCHAR(20) DEFAULT 'GOOD' NOT NULL"))
                    conn.execute(text("ALTER TABLE delivery_return_items ADD COLUMN IF NOT EXISTS damage_resolution VARCHAR(30)"))
                    conn.execute(text("ALTER TABLE delivery_return_items ADD COLUMN IF NOT EXISTS resolved_by VARCHAR(120)"))
                    conn.execute(text("ALTER TABLE delivery_return_items ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMP"))
                    conn.execute(text("ALTER TABLE delivery_return_items ADD COLUMN IF NOT EXISTS resolution_note VARCHAR(255)"))
                    # O2C Phase 1+2 closed-loop columns safety-net
                    conn.execute(text("ALTER TABLE vinamilk_order_snapshots ADD COLUMN IF NOT EXISTS credit_approval_status VARCHAR(30) DEFAULT 'NONE' NOT NULL"))
                    conn.execute(text("ALTER TABLE vinamilk_order_snapshots ADD COLUMN IF NOT EXISTS credit_approval_note TEXT"))
                    conn.execute(text("ALTER TABLE vinamilk_order_snapshots ADD COLUMN IF NOT EXISTS credit_approved_by VARCHAR(120)"))
                    conn.execute(text("ALTER TABLE vinamilk_order_snapshots ADD COLUMN IF NOT EXISTS credit_approved_at TIMESTAMP"))
                    conn.execute(text("ALTER TABLE vinamilk_order_snapshots ADD COLUMN IF NOT EXISTS credit_excess_amount DOUBLE PRECISION"))
                    conn.execute(text("ALTER TABLE delivery_requests ADD COLUMN IF NOT EXISTS settled_by VARCHAR(120)"))
                    conn.execute(text("ALTER TABLE delivery_requests ADD COLUMN IF NOT EXISTS settlement_note TEXT"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS pod_signature_url VARCHAR(500)"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS pod_gps_lat DOUBLE PRECISION"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS pod_gps_lng DOUBLE PRECISION"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS pod_captured_at TIMESTAMP"))
                    conn.execute(text("ALTER TABLE delivery_request_orders ADD COLUMN IF NOT EXISTS issued_invoice_id INTEGER"))
                    conn.execute(text("ALTER TABLE distributor_invoice_configs ADD COLUMN IF NOT EXISTS invoice_qty_source VARCHAR(20) DEFAULT 'DELIVERED' NOT NULL"))
                    # DO Stock Variance (Âm kho / Dương kho) + NVBH columns safety-net
                    conn.execute(text("ALTER TABLE delivery_orders ADD COLUMN IF NOT EXISTS variance_type VARCHAR(30) DEFAULT 'NORMAL' NOT NULL"))
                    conn.execute(text("ALTER TABLE delivery_orders ADD COLUMN IF NOT EXISTS approval_status VARCHAR(30) DEFAULT 'APPROVED' NOT NULL"))
                    conn.execute(text("ALTER TABLE delivery_orders ADD COLUMN IF NOT EXISTS offset_target_do_id INTEGER"))
                    conn.execute(text("ALTER TABLE delivery_orders ADD COLUMN IF NOT EXISTS sales_employee_id INTEGER"))
                    conn.execute(text("ALTER TABLE delivery_orders ADD COLUMN IF NOT EXISTS sales_employee_code VARCHAR(30)"))
                    conn.execute(text("ALTER TABLE delivery_orders ADD COLUMN IF NOT EXISTS sales_employee_name VARCHAR(120)"))
                    # RBAC multi-tenant roles columns safety-net (tránh lỗi 500 nếu alembic chưa kịp chạy tới 20261227_role_rbac_dist)
                    conn.execute(text("ALTER TABLE roles ADD COLUMN IF NOT EXISTS distributor_id INTEGER REFERENCES distributors(id) ON DELETE CASCADE"))
                    conn.execute(text("ALTER TABLE roles ADD COLUMN IF NOT EXISTS is_system BOOLEAN DEFAULT FALSE NOT NULL"))
                    # Chuyển unique(code) toàn cục sang composite unique (distributor_id, code) trên PostgreSQL
                    if engine.dialect.name == "postgresql":
                        conn.execute(text("ALTER TABLE roles ALTER COLUMN name TYPE VARCHAR(80)"))
                        conn.execute(text("ALTER TABLE roles DROP CONSTRAINT IF EXISTS roles_name_key"))
                        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_roles_distributor_id ON roles (distributor_id)"))
                        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_roles_dist_name_lower ON roles (COALESCE(distributor_id, 0), LOWER(TRIM(name)))"))
                        conn.execute(text("UPDATE roles SET is_system = TRUE WHERE LOWER(TRIM(name)) IN ('admin', 'accountant', 'sales', 'warehouse', 'delivery')"))
                        conn.execute(text("ALTER TABLE companies DROP CONSTRAINT IF EXISTS companies_code_key"))
                        conn.execute(text("DROP INDEX IF EXISTS ix_companies_code"))
                        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_companies_code ON companies (code)"))
                        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_companies_distributor_id ON companies (distributor_id)"))
                        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_companies_dist_status ON companies (distributor_id, status)"))
                        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_companies_distributor_code_idx ON companies (distributor_id, code) WHERE distributor_id IS NOT NULL"))

                        conn.execute(text("ALTER TABLE customers DROP CONSTRAINT IF EXISTS customers_code_key"))
                        conn.execute(text("DROP INDEX IF EXISTS ix_customers_code"))
                        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_customers_code ON customers (code)"))
                        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_customers_distributor_id ON customers (distributor_id)"))
                        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_customers_dist_company ON customers (distributor_id, company_id)"))
                        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_customers_dist_status ON customers (distributor_id, status)"))
                        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_customers_distributor_code_idx ON customers (distributor_id, code) WHERE distributor_id IS NOT NULL"))

                        conn.execute(text("ALTER TABLE stores DROP CONSTRAINT IF EXISTS stores_code_key"))
                        conn.execute(text("DROP INDEX IF EXISTS ix_stores_code"))
                        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_stores_code ON stores (code)"))
                        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_stores_distributor_id ON stores (distributor_id)"))
                        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_stores_distributor_code_idx ON stores (distributor_id, code) WHERE distributor_id IS NOT NULL"))

                    conn.commit()
            except StopIteration:
                logger.info("Startup DDL safety-net skipped (ENABLE_STARTUP_DDL_SAFETY_NET=false).")
            except Exception as exc:
                logger.warning("Could not auto-create tables: %s", exc)
            if settings.ENABLE_STARTUP_DDL_SAFETY_NET:
                try:
                    _ensure_business_product_fks_to_dp(engine)
                except Exception as fk_exc:
                    logger.error("Startup FK safety-net error: %s", fk_exc, exc_info=True)
            try:
                from app.services.cqt_mapping_sync import ensure_cqt_mappings_backfilled_pg

                ensure_cqt_mappings_backfilled_pg(engine)
            except Exception as cqt_exc:
                logger.error("Startup cqt_product_mappings backfill error: %s", cqt_exc, exc_info=True)
            try:
                from app.db.tenant_backfill import backfill_do_and_employee_distributors

                with engine.begin() as backfill_conn:
                    if engine.dialect.name == "postgresql":
                        backfill_conn.execute(text("SET lock_timeout = '5s'"))
                        backfill_conn.execute(text("SET statement_timeout = '30s'"))
                    backfill_do_and_employee_distributors(backfill_conn)
            except Exception as dist_exc:
                logger.error("Startup tenant distributor_id backfill error: %s", dist_exc, exc_info=True)
            try:
                sync_default_roles()
                admin_status = bootstrap_administrator_from_environment()
                logger.info("Initial administrator bootstrap: %s.", admin_status)
                from app.core.job_queue import job_manager

                recovered_jobs = job_manager.fail_orphaned_jobs_on_startup()
                if recovered_jobs > 0:
                    logger.info("Recovered %d orphaned background sync jobs on startup.", recovered_jobs)
            except Exception as role_exc:
                logger.warning("Startup role/admin bootstrap warning: %s", role_exc)
        finally:
            if lock_conn is not None:
                try:
                    lock_conn.execute(text("SELECT pg_advisory_unlock(88421901)"))
                except Exception:
                    pass
                lock_conn.close()
    yield


app = FastAPI(
    title=settings.PROJECT_NAME,
    version="0.1.0",
    openapi_url=f"{settings.API_V1_PREFIX}/openapi.json",
    lifespan=lifespan,
)


def _is_allowed_origin(origin: str | None) -> bool:
    if not origin:
        return False
    clean = origin.strip().rstrip("/")
    if clean in settings.cors_origins:
        return True
    if settings.ALLOWED_ORIGIN_REGEX:
        try:
            if re.fullmatch(settings.ALLOWED_ORIGIN_REGEX, clean):
                return True
        except re.error:
            pass
    if settings.DEBUG and (
        clean.startswith("http://localhost:")
        or clean.startswith("http://127.0.0.1:")
    ):
        return True
    return False


# Custom middleware to catch unhandled errors safely, attach X-Request-ID correlation & CORS headers
@app.middleware("http")
async def add_cors_headers(request: Request, call_next):
    origin = request.headers.get("origin")
    request_id = (request.headers.get("x-request-id") or "").strip()[:64] or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    started_at = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        duration_ms = round((time.perf_counter() - started_at) * 1000, 1)
        logger.error(
            '{"event":"unhandled_exception","request_id":"%s","method":"%s","path":"%s","duration_ms":%s,"error":"%s"}\n%s',
            request_id,
            request.method,
            request.url.path,
            duration_ms,
            str(exc).replace('"', "'"),
            traceback.format_exc(),
        )
        detail = str(exc) if settings.DEBUG else "Lỗi hệ thống nội bộ. Vui lòng thử lại hoặc liên hệ quản trị viên."
        response = JSONResponse(
            status_code=500,
            content={"detail": detail, "request_id": request_id},
        )

    duration_ms = round((time.perf_counter() - started_at) * 1000, 1)
    response.headers["X-Request-ID"] = request_id
    if response.status_code >= 500 or duration_ms >= 2000:
        logger.warning(
            '{"event":"http_slow_or_error","request_id":"%s","method":"%s","path":"%s","status":%s,"duration_ms":%s}',
            request_id,
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
        )

    if _is_allowed_origin(origin):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Allow-Methods"] = "DELETE, GET, HEAD, OPTIONS, PATCH, POST, PUT"
        response.headers["Access-Control-Allow-Headers"] = "*"
        response.headers["Access-Control-Expose-Headers"] = "X-Request-ID, Content-Disposition"

    return response

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=settings.ALLOWED_ORIGIN_REGEX or None,
    allow_credentials=True,
    allow_methods=["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"],
    allow_headers=["*"],
)


# Ghi audit log & nạp phạm vi NPP từ header X-Distributor-Id cho suốt vòng đời request.
@app.middleware("http")
async def audit_log_middleware(request: Request, call_next):
    from app.core.auth import (
        reset_request_distributor_id_header,
        set_request_distributor_id_header,
    )

    raw_dist_hdr = (request.headers.get("x-distributor-id") or "").strip()
    parsed_dist_id: int | None = None
    if raw_dist_hdr.isdigit():
        val = int(raw_dist_hdr)
        if val > 0:
            parsed_dist_id = val

    ctx_token = set_request_distributor_id_header(parsed_dist_id)
    try:
        response = await call_next(request)
    finally:
        reset_request_distributor_id_header(ctx_token)
    path = request.url.path
    api_prefix = f"{settings.API_V1_PREFIX}/"
    if path.startswith(api_prefix) and not path.startswith(f"{settings.API_V1_PREFIX}/auth"):
        actor = getattr(request.state, "user", None)
        ip_address = request.client.host if request.client else None
        record_audit_log(
            actor=actor,
            method=request.method,
            path=path,
            api_prefix=settings.API_V1_PREFIX,
            status_code=response.status_code,
            ip_address=ip_address,
        )
    return response

@app.get("/health", tags=["system"])
def health():
    return {"status": "ok", "service": settings.PROJECT_NAME}


@app.get("/health/live", tags=["system"])
def health_live():
    return {"status": "alive", "service": settings.PROJECT_NAME}


@app.get("/health/ready", tags=["system"])
def health_ready():
    from sqlalchemy import text
    from app.core.database import engine
    from app.core.storage import object_storage

    db_ok = False
    db_error: str | None = None
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_ok = True
    except Exception as exc:
        db_error = str(exc)

    storage_status = object_storage.health_check()
    ready = db_ok and bool(storage_status.get("ok"))
    payload = {
        "status": "ready" if ready else "degraded",
        "service": settings.PROJECT_NAME,
        "checks": {
            "database": {"ok": db_ok, **({"error": db_error} if db_error else {})},
            "storage": storage_status,
        },
    }
    return JSONResponse(status_code=200 if ready else 503, content=payload)

app.include_router(auth_router, prefix=settings.API_V1_PREFIX)
app.include_router(
    api_router,
    prefix=settings.API_V1_PREFIX,
    dependencies=[Depends(require_endpoint_permission)],
)

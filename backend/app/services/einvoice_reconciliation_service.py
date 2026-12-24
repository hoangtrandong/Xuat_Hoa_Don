"""Auto-reconciliation service for pending/stale e-invoices (IntrustDSS / CQT)."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.multi_tenant_invoice import (
    DistributorInvoiceConfig,
    IssuedInvoice,
)


STALE_PENDING_STATUSES = ("DRAFT", "PENDING", "ISSUING", "PROCESSING")


def find_stale_pending_invoices(
    db: Session,
    *,
    distributor_id: int | None = None,
    older_than_minutes: int = 10,
    limit: int = 100,
) -> list[IssuedInvoice]:
    """Liệt kê các hóa đơn điện tử đang ở trạng thái trung gian / chưa cấp số quá `older_than_minutes` phút."""
    cutoff = datetime.utcnow() - timedelta(minutes=max(0, int(older_than_minutes)))
    stmt = (
        select(IssuedInvoice)
        .where(
            IssuedInvoice.created_at <= cutoff,
            or_(
                IssuedInvoice.status.in_(STALE_PENDING_STATUSES),
                IssuedInvoice.invoice_number.is_(None),
                IssuedInvoice.invoice_number == "",
            ),
            IssuedInvoice.status.notin_(("CANCELLED", "REPLACED", "FAILED")),
        )
        .order_by(IssuedInvoice.created_at.asc(), IssuedInvoice.id.asc())
        .limit(min(max(1, int(limit)), 500))
    )
    if distributor_id is not None:
        stmt = stmt.where(IssuedInvoice.distributor_id == distributor_id)
    return list(db.scalars(stmt).all())


def serialize_stale_invoice(inv: IssuedInvoice) -> dict[str, Any]:
    age_minutes = 0
    if inv.created_at:
        age_minutes = max(0, int((datetime.utcnow() - inv.created_at).total_seconds() // 60))
    return {
        "id": inv.id,
        "distributor_id": inv.distributor_id,
        "provider": inv.provider,
        "invoice_config_id": inv.invoice_config_id,
        "invoice_series": inv.invoice_series,
        "invoice_number": inv.invoice_number,
        "status": inv.status,
        "provider_status": inv.provider_status,
        "transaction_id": inv.transaction_id,
        "buyer_name": inv.buyer_name,
        "total_payment": float(inv.total_payment or 0),
        "created_at": inv.created_at.isoformat() if inv.created_at else None,
        "age_minutes": age_minutes,
    }


def reconcile_intrust_pending_invoices(
    db: Session,
    *,
    distributor_id: int | None = None,
    older_than_minutes: int = 10,
    limit: int = 50,
) -> dict[str, Any]:
    """Tự động đối soát trạng thái các hóa đơn IntrustDSS bị treo/chưa cấp số với cổng IntrustDSS."""
    from app.services.einvoice_gateway import IntrustEInvoiceError, IntrustEInvoiceProvider

    stale = find_stale_pending_invoices(
        db,
        distributor_id=distributor_id,
        older_than_minutes=older_than_minutes,
        limit=limit,
    )
    intrust_by_cfg: dict[int, list[IssuedInvoice]] = defaultdict(list)
    skipped_non_intrust = 0
    for inv in stale:
        if (inv.provider or "").strip().upper() == "INTRUST" and inv.invoice_config_id and inv.transaction_id:
            intrust_by_cfg[int(inv.invoice_config_id)].append(inv)
        else:
            skipped_non_intrust += 1

    checked = 0
    updated = 0
    errors: list[dict[str, Any]] = []

    for cfg_id, invs in intrust_by_cfg.items():
        cfg = db.get(DistributorInvoiceConfig, cfg_id)
        if cfg is None:
            continue
        provider = IntrustEInvoiceProvider(cfg)
        for inv in invs:
            checked += 1
            try:
                info = provider.query_invoice_status(inv.transaction_id)
                changed = False
                new_num = (info.get("invoice_number") or "").strip()
                new_cqt = (info.get("tax_authority_code") or "").strip()
                new_pdf = (info.get("link_pdf_file") or "").strip()
                new_status = (info.get("status") or "").strip().upper()
                if new_num and new_num != (inv.invoice_number or ""):
                    inv.invoice_number = new_num
                    changed = True
                if new_cqt and new_cqt != (inv.tax_authority_code or ""):
                    inv.tax_authority_code = new_cqt
                    changed = True
                if new_pdf and new_pdf != (inv.link_pdf_file or ""):
                    inv.link_pdf_file = new_pdf
                    changed = True
                if new_status and new_status != (inv.status or ""):
                    inv.status = new_status
                    changed = True
                if info.get("provider_status") and info["provider_status"] != inv.provider_status:
                    inv.provider_status = str(info["provider_status"])
                    changed = True
                if changed:
                    updated += 1
            except (IntrustEInvoiceError, AttributeError, Exception) as exc:
                errors.append({"invoice_id": inv.id, "transaction_id": inv.transaction_id, "error": str(exc)})

    if updated > 0:
        db.commit()

    return {
        "total_stale": len(stale),
        "checked_intrust": checked,
        "updated": updated,
        "skipped_non_intrust": skipped_non_intrust,
        "errors": errors[:20],
    }

"""Service quản lý Khóa kỳ kế toán (Period Lock) và bảo vệ chứng từ trong kỳ đã chốt thuế."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models.accounting_period import AccountingPeriod
from app.models.user import AuditLog, User


def _extract_year_month(doc_date: date | datetime | str | None) -> tuple[int, int] | None:
    if doc_date is None:
        return None
    if isinstance(doc_date, datetime):
        return doc_date.year, doc_date.month
    if isinstance(doc_date, date):
        return doc_date.year, doc_date.month
    raw = str(doc_date).strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(raw[:10], fmt)
            return dt.year, dt.month
        except ValueError:
            continue
    return None


def ensure_period_not_locked(
    db: Session,
    doc_date: date | datetime | str | None,
    *,
    distributor_id: int | None = None,
    company_id: int | None = None,
    action_label: str = "thao tác chứng từ",
) -> None:
    """Chặn mọi sửa/xóa/tách/gộp/nhập-xuất kho/phát hành-hủy HĐĐT nếu ngày chứng từ rơi vào kỳ đã khóa."""
    ym = _extract_year_month(doc_date)
    if ym is None:
        return
    year, month = ym

    stmt = (
        select(AccountingPeriod)
        .options(selectinload(AccountingPeriod.company), selectinload(AccountingPeriod.distributor))
        .where(
            AccountingPeriod.year == year,
            AccountingPeriod.month == month,
            AccountingPeriod.is_locked.is_(True),
        )
    )
    if distributor_id is not None:
        stmt = stmt.where(AccountingPeriod.distributor_id == distributor_id)
    if company_id is not None:
        # Khóa toàn NPP (company_id IS NULL) HOẶC khóa đúng Công ty/MST này đều chặn
        stmt = stmt.where(
            or_(
                AccountingPeriod.company_id.is_(None),
                AccountingPeriod.company_id == company_id,
            )
        )
    else:
        stmt = stmt.where(AccountingPeriod.company_id.is_(None))

    locked = db.scalar(stmt)
    if locked is not None:
        scope_label = (
            f"Công ty {locked.company.name}"
            if locked.company is not None
            else (
                f"NPP {locked.distributor.name}"
                if locked.distributor is not None
                else f"NPP #{locked.distributor_id}"
            )
        )
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail=(
                f"Kỳ kế toán tháng {month:02d}/{year} ({scope_label}) đã bị KHÓA SỔ "
                f"(bởi {locked.locked_by or 'Quản trị'}). Không thể {action_label}. "
                "Vui lòng liên hệ Super Admin mở khóa kỳ trước nếu cần điều chỉnh."
            ),
        )


def list_periods_for_year(
    db: Session,
    *,
    year: int,
    distributor_id: int,
    company_id: int | None = None,
) -> dict[str, Any]:
    stmt = (
        select(AccountingPeriod)
        .options(selectinload(AccountingPeriod.company), selectinload(AccountingPeriod.distributor))
        .where(
            AccountingPeriod.year == year,
            AccountingPeriod.distributor_id == distributor_id,
        )
    )
    if company_id is not None:
        stmt = stmt.where(AccountingPeriod.company_id == company_id)
    else:
        stmt = stmt.where(AccountingPeriod.company_id.is_(None))

    existing_by_month = {p.month: p for p in db.scalars(stmt).all()}
    months: list[dict[str, Any]] = []
    for m in range(1, 13):
        p = existing_by_month.get(m)
        months.append({
            "id": p.id if p else None,
            "distributor_id": distributor_id,
            "company_id": company_id,
            "year": year,
            "month": m,
            "is_locked": bool(p.is_locked) if p else False,
            "note": p.note if p else None,
            "locked_at": p.locked_at.isoformat() if p and p.locked_at else None,
            "locked_by": p.locked_by if p else None,
            "unlocked_at": p.unlocked_at.isoformat() if p and p.unlocked_at else None,
            "unlocked_by": p.unlocked_by if p else None,
            "unlock_reason": p.unlock_reason if p else None,
        })

    # Lịch sử khóa/mở khóa gần nhất của NPP này từ AuditLog
    history_rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.resource == "accounting-periods")
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(30)
    ).all()
    history = [
        {
            "id": h.id,
            "action": h.action,
            "actor_username": h.actor_username,
            "path": h.path,
            "detail": h.path,
            "created_at": h.created_at.isoformat() if h.created_at else None,
        }
        for h in history_rows
    ]
    return {"year": year, "distributor_id": distributor_id, "company_id": company_id, "months": months, "history": history}


def lock_period(
    db: Session,
    *,
    year: int,
    month: int,
    distributor_id: int,
    company_id: int | None,
    actor: User,
    note: str | None = None,
) -> AccountingPeriod:
    stmt = select(AccountingPeriod).where(
        AccountingPeriod.distributor_id == distributor_id,
        AccountingPeriod.year == year,
        AccountingPeriod.month == month,
        AccountingPeriod.company_id == company_id if company_id is not None else AccountingPeriod.company_id.is_(None),
    )
    period = db.scalar(stmt)
    now = datetime.utcnow()
    actor_name = getattr(actor, "username", None) or "admin"
    if period is None:
        period = AccountingPeriod(
            distributor_id=distributor_id,
            company_id=company_id,
            year=year,
            month=month,
            is_locked=True,
            note=(note or "").strip() or None,
            locked_at=now,
            locked_by=actor_name,
        )
        db.add(period)
    else:
        period.is_locked = True
        period.locked_at = now
        period.locked_by = actor_name
        if note is not None:
            period.note = note.strip() or None
        period.updated_at = now

    summary_text = (
        f"Khóa kỳ {month:02d}/{year} (NPP #{distributor_id}"
        + (f", CTy #{company_id}" if company_id else "")
        + f"){f' — {note.strip()}' if note and note.strip() else ''}"
    )[:255]
    db.add(AuditLog(
        actor_user_id=getattr(actor, "id", None),
        actor_username=actor_name,
        action="lock_period",
        resource="accounting-periods",
        resource_id=f"{distributor_id}:{year}-{month:02d}",
        path=summary_text,
        status_code=200,
    ))
    db.commit()
    db.refresh(period)
    return period


def unlock_period(
    db: Session,
    *,
    year: int,
    month: int,
    distributor_id: int,
    company_id: int | None,
    actor: User,
    unlock_reason: str,
) -> AccountingPeriod:
    reason = (unlock_reason or "").strip()
    if len(reason) < 5:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Vui lòng nhập lý do mở khóa kỳ kế toán (tối thiểu 5 ký tự).",
        )
    stmt = select(AccountingPeriod).where(
        AccountingPeriod.distributor_id == distributor_id,
        AccountingPeriod.year == year,
        AccountingPeriod.month == month,
        AccountingPeriod.company_id == company_id if company_id is not None else AccountingPeriod.company_id.is_(None),
    )
    period = db.scalar(stmt)
    if period is None or not period.is_locked:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Kỳ tháng {month:02d}/{year} hiện không ở trạng thái khóa.",
        )
    now = datetime.utcnow()
    actor_name = getattr(actor, "username", None) or "admin"
    period.is_locked = False
    period.unlocked_at = now
    period.unlocked_by = actor_name
    period.unlock_reason = reason
    period.updated_at = now

    summary_text = (
        f"Mở khóa kỳ {month:02d}/{year} (NPP #{distributor_id}"
        + (f", CTy #{company_id}" if company_id else "")
        + f") — Lý do: {reason}"
    )[:255]
    db.add(AuditLog(
        actor_user_id=getattr(actor, "id", None),
        actor_username=actor_name,
        action="unlock_period",
        resource="accounting-periods",
        resource_id=f"{distributor_id}:{year}-{month:02d}",
        path=summary_text,
        status_code=200,
    ))
    db.commit()
    db.refresh(period)
    return period

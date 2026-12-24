"""Canonical Vietnam (UTC+7) date/time helpers for accounting & period-lock calculations.

Database `DateTime` columns in this codebase store naive UTC timestamps (`utc_now_naive()`).
Business calendar dates (document dates, accounting periods, daily sequences, settlement days)
MUST always follow Vietnam local time (Asia/Ho_Chi_Minh, UTC+7) so transactions recorded
between 00:00 and 06:59 VN time never shift to the previous calendar day.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

VN_TZ = timezone(timedelta(hours=7))


def utc_now() -> datetime:
    """Timezone-aware current UTC datetime."""
    return datetime.now(timezone.utc)


def utc_now_naive() -> datetime:
    """Naive UTC datetime for legacy SQLAlchemy DateTime columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def vn_now() -> datetime:
    """Timezone-aware current Vietnam (UTC+7) datetime."""
    return datetime.now(VN_TZ)


def vn_today() -> date:
    """Current calendar date in Vietnam (UTC+7)."""
    return datetime.now(VN_TZ).date()


def to_vn_date(value: date | datetime | str | None) -> date | None:
    """Convert a date, datetime (naive UTC or tz-aware), or date string to Vietnam business date."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc).astimezone(VN_TZ).date()
        return value.astimezone(VN_TZ).date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    if "T" in raw or " " in raw:
        try:
            iso = raw.replace("Z", "+00:00")
            parsed_dt = datetime.fromisoformat(iso)
            if parsed_dt.tzinfo is not None:
                return parsed_dt.astimezone(VN_TZ).date()
            return parsed_dt.date()
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw[:10], fmt).date()
        except ValueError:
            continue
    return None

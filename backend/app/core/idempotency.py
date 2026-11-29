from datetime import datetime, timedelta
import hashlib
import json
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.system_ops import IdempotencyKey


DEFAULT_IDEMPOTENCY_TTL_HOURS = 24


def compute_payload_hash(payload: Any) -> str:
    """Compute a deterministic SHA-256 hash of a JSON-serializable payload."""
    try:
        serialized = json.dumps(payload, sort_keys=True, default=str, ensure_ascii=False)
    except Exception:
        serialized = str(payload)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def check_idempotency(
    db: Session,
    idempotency_key: str | None,
    endpoint: str,
    payload: Any,
    user_id: int | None = None,
) -> tuple[bool, Any | None, str]:
    """Check if an Idempotency-Key has already been processed for this endpoint.

    Returns `(is_replayed, cached_response_body, request_hash)`.
    Raises HTTP 409 if the same key is reused with a different request payload.
    """
    clean_key = (idempotency_key or "").strip()
    req_hash = compute_payload_hash(payload)
    if not clean_key:
        return False, None, req_hash

    now = datetime.utcnow()
    existing = db.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.idempotency_key == clean_key,
            IdempotencyKey.endpoint == endpoint,
        )
    )
    if existing is None:
        return False, None, req_hash

    if existing.expires_at < now:
        db.delete(existing)
        db.flush()
        return False, None, req_hash

    if existing.request_hash != req_hash:
        raise HTTPException(
            status_code=409,
            detail="Idempotency-Key đã được sử dụng với nội dung yêu cầu khác.",
        )

    return True, existing.response_body, req_hash


def store_idempotency(
    db: Session,
    idempotency_key: str | None,
    endpoint: str,
    request_hash: str,
    response_body: Any,
    status_code: int = 200,
    user_id: int | None = None,
    ttl_hours: int = DEFAULT_IDEMPOTENCY_TTL_HOURS,
) -> None:
    """Persist the response for an Idempotency-Key so retries return the exact same result."""
    clean_key = (idempotency_key or "").strip()
    if not clean_key:
        return

    now = datetime.utcnow()
    existing = db.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.idempotency_key == clean_key,
            IdempotencyKey.endpoint == endpoint,
        )
    )
    if existing is not None:
        existing.response_body = response_body
        existing.status_code = status_code
        existing.expires_at = now + timedelta(hours=ttl_hours)
        db.commit()
        return

    record = IdempotencyKey(
        idempotency_key=clean_key,
        endpoint=endpoint,
        user_id=user_id,
        request_hash=request_hash,
        status_code=status_code,
        response_body=response_body,
        created_at=now,
        expires_at=now + timedelta(hours=ttl_hours),
    )
    db.add(record)
    db.commit()

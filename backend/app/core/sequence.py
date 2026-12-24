from datetime import date

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.timezone import utc_now_naive, vn_today
from app.models.system_ops import DocumentSequence


def next_document_code(
    db: Session,
    prefix: str,
    ref_date: date | None = None,
    width: int = 4,
    distributor_id: int | None = None,
) -> str:
    """Generate a collision-free document code partitioned by distributor_id.

    Uses row-level locking (`FOR UPDATE`) on `document_sequences` (PostgreSQL)
    and safe retry on initial row creation so concurrent requests never collide.
    Works identically on PostgreSQL and SQLite.
    """
    clean_prefix = (prefix or "DOC").strip().upper()
    d = ref_date or vn_today()
    date_key = d.strftime("%y%m%d")
    scope_id = int(distributor_id) if distributor_id is not None else 0
    code_prefix = f"{clean_prefix}-D{scope_id}" if scope_id > 0 else clean_prefix

    for _ in range(3):
        stmt = select(DocumentSequence).where(
            DocumentSequence.distributor_id == scope_id,
            DocumentSequence.prefix == clean_prefix,
            DocumentSequence.date_key == date_key,
        )
        if db.bind is not None and db.bind.dialect.name != "sqlite":
            stmt = stmt.with_for_update()

        row = db.scalar(stmt)
        if row is not None:
            row.last_value += 1
            row.updated_at = utc_now_naive()
            db.flush()
            return f"{code_prefix}-{date_key}-{row.last_value:0{width}d}"

        try:
            with db.begin_nested():
                new_row = DocumentSequence(
                    distributor_id=scope_id,
                    prefix=clean_prefix,
                    date_key=date_key,
                    last_value=1,
                )
                db.add(new_row)
                db.flush()
            return f"{code_prefix}-{date_key}-{1:0{width}d}"
        except IntegrityError:
            # Another transaction inserted the first counter row concurrently; retry with lock.
            continue

    raise RuntimeError(f"Could not allocate document sequence for {code_prefix}-{date_key}")

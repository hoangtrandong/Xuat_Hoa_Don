"""Phase 3 & 4 tests: Persistent ObjectStorage for export batches, Job DLQ, and Health probes."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.v1.endpoints.multi_tenant_einvoice import (
    _EXPORT_BATCH_FILE_CACHE,
    _store_export_batch_file,
    download_dms_export_batch_file,
)
from app.core.job_queue import JobQueueManager
from app.core.storage import ObjectStorage
from app.main import health_live


def _make_user(username: str, dist_id: int | None):
    return SimpleNamespace(
        id=1,
        username=username,
        distributor_id=dist_id,
        roles=[SimpleNamespace(name="staff")],
    )


def test_export_batch_survives_ram_cache_eviction_and_enforces_tenant(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")

    batch_id = "BATCH-PERSIST-01"
    payload = b"PK\x03\x04dummy-xlsx-content"
    _store_export_batch_file(
        batch_id=batch_id,
        content=payload,
        filename="xuat-hddt.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        distributor_id=1,
    )

    # Mô phỏng restart process / worker khác: xóa sạch RAM cache
    _EXPORT_BATCH_FILE_CACHE.clear()

    # NPP1 tải lại từ ObjectStorage bền vững thành công
    u1 = _make_user("u1", 1)
    resp = download_dms_export_batch_file(batch_id=batch_id, current_user=u1)
    assert resp.body == payload

    # NPP2 bị chặn 403 dù file nằm trên ObjectStorage
    u2 = _make_user("u2", 2)
    with pytest.raises(HTTPException) as exc:
        download_dms_export_batch_file(batch_id=batch_id, current_user=u2)
    assert exc.value.status_code == 403


def test_job_queue_dead_letter_and_requeue(tmp_path):
    mgr = JobQueueManager(session_factory=None)
    mgr._store_dir = tmp_path

    job = mgr.create_job(job_type="SYNC_DMS", title="Sync NPP1", total_steps=3)
    dlq = mgr.mark_dead_letter(job.id, "Cổng NCC timeout 3 lần liên tiếp")
    assert dlq is not None
    assert dlq.status == "DEAD_LETTER"

    dlq_list = mgr.list_dead_letter_jobs(limit=10)
    assert any(j.id == job.id for j in dlq_list)

    requeued = mgr.requeue_dead_letter_job(job.id)
    assert requeued is not None
    assert requeued.status == "PENDING"
    assert requeued.error_detail is None


def test_storage_health_check_and_liveness_probe(tmp_path, monkeypatch):
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    st = ObjectStorage()
    chk = st.health_check()
    assert chk["ok"] is True
    assert chk["backend"] == "local"

    live = health_live()
    assert live["status"] == "alive"

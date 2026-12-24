"""Persistent Object Storage Abstraction (Local disk / S3 / Cloudflare R2).

Thay thế cache trong RAM cho file xuất Excel HĐĐT và thống nhất lưu trữ ảnh POD,
giúp an toàn khi restart container hoặc scale nhiều worker song song.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class ObjectStorage:
    def __init__(self) -> None:
        self.backend = (os.getenv("STORAGE_BACKEND", "local") or "local").strip().lower()
        self.s3_bucket = (os.getenv("S3_BUCKET", "") or "").strip()
        self.s3_endpoint = (os.getenv("S3_ENDPOINT_URL", "") or "").strip() or None
        self.s3_region = (os.getenv("S3_REGION", "auto") or "auto").strip()
        self._s3_client: Any = None

    def _local_root(self) -> Path:
        configured = os.getenv("UPLOAD_DIR", "").strip()
        if configured:
            root = Path(configured).resolve()
        else:
            root = (Path(__file__).resolve().parents[2] / "uploads").resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _safe_local_path(self, key: str) -> Path:
        clean_key = key.strip().lstrip("/").replace("\\", "/")
        if not clean_key or ".." in clean_key.split("/"):
            raise ValueError(f"Invalid storage key: {key}")
        root = self._local_root()
        target = (root / clean_key).resolve()
        if not str(target).startswith(str(root)):
            raise ValueError(f"Storage key escapes root: {key}")
        return target

    def _get_s3_client(self) -> Any:
        if self._s3_client is not None:
            return self._s3_client
        import boto3  # type: ignore

        self._s3_client = boto3.client(
            "s3",
            endpoint_url=self.s3_endpoint,
            region_name=self.s3_region,
            aws_access_key_id=os.getenv("S3_ACCESS_KEY_ID"),
            aws_secret_access_key=os.getenv("S3_SECRET_ACCESS_KEY"),
        )
        return self._s3_client

    def put_bytes(self, key: str, data: bytes, *, content_type: str | None = None) -> str:
        if self.backend == "s3" and self.s3_bucket:
            client = self._get_s3_client()
            extra: dict[str, Any] = {}
            if content_type:
                extra["ContentType"] = content_type
            client.put_object(Bucket=self.s3_bucket, Key=key.lstrip("/"), Body=data, **extra)
            return key.lstrip("/")
        path = self._safe_local_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return key.lstrip("/")

    def get_bytes(self, key: str) -> bytes | None:
        if self.backend == "s3" and self.s3_bucket:
            try:
                client = self._get_s3_client()
                obj = client.get_object(Bucket=self.s3_bucket, Key=key.lstrip("/"))
                return obj["Body"].read()
            except Exception:
                return None
        try:
            path = self._safe_local_path(key)
            if not path.is_file():
                return None
            return path.read_bytes()
        except ValueError:
            return None

    def put_json(self, key: str, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return self.put_bytes(key, raw, content_type="application/json")

    def get_json(self, key: str) -> dict[str, Any] | None:
        raw = self.get_bytes(key)
        if raw is None:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return None

    def delete_object(self, key: str) -> bool:
        if self.backend == "s3" and self.s3_bucket:
            try:
                client = self._get_s3_client()
                client.delete_object(Bucket=self.s3_bucket, Key=key.lstrip("/"))
                return True
            except Exception:
                return False
        try:
            path = self._safe_local_path(key)
            if path.is_file():
                path.unlink()
                return True
            return False
        except ValueError:
            return False

    def health_check(self) -> dict[str, Any]:
        if self.backend == "s3" and self.s3_bucket:
            try:
                client = self._get_s3_client()
                client.head_bucket(Bucket=self.s3_bucket)
                return {"ok": True, "backend": "s3", "bucket": self.s3_bucket}
            except Exception as exc:
                return {"ok": False, "backend": "s3", "error": str(exc)}
        try:
            root = self._local_root()
            writable = os.access(root, os.W_OK)
            return {"ok": writable, "backend": "local", "path": str(root)}
        except Exception as exc:
            return {"ok": False, "backend": "local", "error": str(exc)}


object_storage = ObjectStorage()

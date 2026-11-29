from datetime import datetime
import os
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from app.core.auth import get_current_user
from app.models.user import User

router = APIRouter(prefix="/uploads", tags=["Uploads"])

MAX_POD_BYTES = 2 * 1024 * 1024  # 2 MB hard cap (client compresses < 300 KB)

ALLOWED_IMAGE_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    ".jpg": (b"\xff\xd8\xff",),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".webp": (b"RIFF",),
}


def get_upload_root() -> Path:
    configured = os.getenv("UPLOAD_DIR", "").strip()
    if configured:
        root = Path(configured).resolve()
    else:
        root = (Path(__file__).resolve().parents[3] / "uploads").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _detect_extension(content: bytes) -> str | None:
    for ext, sigs in ALLOWED_IMAGE_SIGNATURES.items():
        for sig in sigs:
            if content.startswith(sig):
                if ext == ".webp" and content[8:12] != b"WEBP":
                    continue
                return ext
    return None


@router.post("/pod")
async def upload_pod_image(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
):
    """Upload a POD photo or customer signature image to local backend storage."""
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="File ảnh trống.")
    if len(content) > MAX_POD_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Ảnh vượt quá dung lượng tối đa 2MB. Vui lòng chụp lại hoặc nén ảnh.",
        )

    ext = _detect_extension(content)
    if not ext:
        raise HTTPException(
            status_code=400,
            detail="Định dạng ảnh không hợp lệ. Chỉ chấp nhận JPEG, PNG hoặc WebP.",
        )

    now = datetime.utcnow()
    rel_dir = Path("pod") / f"{now:%Y}" / f"{now:%m}"
    target_dir = (get_upload_root() / rel_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    filename = f"{now:%Y%m%d_%H%M%S}_{uuid4().hex[:10]}{ext}"
    target_path = target_dir / filename
    target_path.write_bytes(content)

    return {
        "url": f"/api/v1/uploads/pod/{now:%Y}/{now:%m}/{filename}",
        "filename": filename,
        "size_bytes": len(content),
        "uploaded_by": getattr(current_user, "username", None),
        "uploaded_at": now.isoformat(),
    }


@router.get("/pod/{year}/{month}/{filename}")
def get_pod_image(
    year: str,
    month: str,
    filename: str,
    current_user: User = Depends(get_current_user),
):
    """Serve a previously uploaded POD image with path-traversal protection."""
    if not (year.isdigit() and len(year) == 4 and month.isdigit() and len(month) == 2):
        raise HTTPException(status_code=400, detail="Đường dẫn không hợp lệ.")
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Tên file không hợp lệ.")

    root = get_upload_root()
    file_path = (root / "pod" / year / month / filename).resolve()
    if not str(file_path).startswith(str(root)) or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Không tìm thấy ảnh POD.")

    media_type = "image/jpeg"
    lower = filename.lower()
    if lower.endswith(".png"):
        media_type = "image/png"
    elif lower.endswith(".webp"):
        media_type = "image/webp"

    return FileResponse(path=str(file_path), media_type=media_type)

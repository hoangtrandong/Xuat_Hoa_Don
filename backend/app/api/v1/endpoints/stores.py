from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File, Response
from pydantic import BaseModel
from io import BytesIO
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from zipfile import BadZipFile
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from typing import List

from app.core.auth import (
    ensure_entity_in_distributor_scope,
    get_current_user,
    require_admin_or_accountant,
    require_screen_write_permission,
    resolve_distributor_scope,
)
from app.core.database import get_db
from app.schemas.store import Store, StoreCreate, StoreUpdate
from app.crud import store as store_crud
from app.models.customer import Store as StoreModel
from app.models.multi_tenant_invoice import Distributor
from app.models.user import User

router = APIRouter(
    prefix="/stores",
    tags=["stores"],
    dependencies=[Depends(require_screen_write_permission("customers.stores"))],
)


STORE_HEADER_ALIASES = {
    "Mã cửa hàng": "code",
    "Mã CH": "code",
    "Tên cửa hàng": "name",
    "Tên CH": "name",
    "Điện thoại": "phone",
    "Chủ hộ": "owner_name",
    "Chủ cửa hàng": "owner_name",
    "Địa chỉ": "address",
    "Quận": "district",
    "Quận/Huyện": "district",
    "Tỉnh/TP": "city",
    "Thành phố": "city",
    "Tuyến": "route",
    "Tuyến bán hàng": "route",
    "Mã tuyến": "route",
    "Nhà phân phối": "distributor",
    "Mã NPP": "distributor",
    "NPP": "distributor",
    "Mã nhà phân phối": "distributor",
    "Tên nhà phân phối": "distributor",
    "Trạng thái": "status",
}


def _canonical_headers(headers: list[str], aliases: dict[str, str]) -> list[str]:
    return [aliases.get(header, header) for header in headers]


@router.get("/template")
def download_store_template():
    from app.core.excel_templates import create_smart_template

    output = create_smart_template(
        sheet_title="Cửa hàng",
        headers=[
            "Mã cửa hàng",
            "Tên cửa hàng",
            "Điện thoại",
            "Chủ hộ",
            "Địa chỉ",
            "Tuyến",
            "Nhà phân phối",
            "Trạng thái",
        ],
        sub_guides=[
            "Bắt buộc. VD: CH-0001 (Không trùng lặp trong cùng NPP)",
            "Bắt buộc. Tên cửa hàng / điểm bán",
            "Tùy chọn. Số điện thoại liên hệ",
            "Tùy chọn. Họ tên người đứng tên / chủ hộ",
            "Tùy chọn. Địa chỉ đầy đủ điểm bán",
            "Tùy chọn. Tuyến bán hàng / giao hàng",
            "Mã hoặc Tên NPP (VD: NPP-MAIGOLD). Để trống sẽ lấy NPP đã chọn khi upload",
            "Chọn: active / inactive",
        ],
        sample_rows=[
            [
                "CH-0001",
                "Tạp Hóa Mai Linh",
                "0912345678",
                "Nguyễn Thị Mai",
                "123 Đường 3/2, Quận Ninh Kiều, Cần Thơ",
                "Tuyến 1",
                "NPP-MAIGOLD",
                "active",
            ],
            [
                "CH-0002",
                "Đại Lý Sữa Hưng Thịnh",
                "0987654321",
                "Trần Văn Hưng",
                "45 Nguyễn Trãi, TP Vinh, Nghệ An",
                "Tuyến 2",
                "NPP-MAIGOLD",
                "active",
            ],
        ],
        col_widths=[18, 28, 18, 22, 40, 20, 22, 16],
        guide_title="HƯỚNG DẪN NHẬP DANH SÁCH CỬA HÀNG / ĐIỂM BÁN",
        guide_sections=[
            ("1. Quy tắc chung:", [
                "• Dòng 1: Tiêu đề cột. Dòng 2: Hướng dẫn mờ. Dữ liệu bắt đầu từ dòng 3.",
                "• Cột Nhà phân phối: nhập Mã NPP hoặc Tên NPP. Nếu để trống, hệ thống lấy theo Nhà phân phối đang chọn trên màn hình Upload.",
                "• Nếu Mã cửa hàng đã tồn tại trong cùng Nhà phân phối, hệ thống sẽ tự động cập nhật thông tin.",
                "• Nếu Mã cửa hàng chưa có, hệ thống sẽ thêm mới cửa hàng.",
            ]),
            ("2. Vai trò của Cửa hàng trong hệ sinh thái DMS:", [
                "• Cửa hàng là điểm nhận hàng thực tế và là đơn vị đối soát công nợ cuối cùng.",
                "• Một cửa hàng có thể có nhiều Khách hàng (mã hóa đơn) gắn kèm theo.",
            ]),
        ],
        validations=[("H3:H500", '"active,inactive"', "Chọn trạng thái", "Chỉ chọn active hoặc inactive")],
    )
    return Response(
        content=output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="mau-cua-hang.xlsx"'},
    )


@router.post("/upload")
def upload_stores(
    file: UploadFile = File(...),
    distributor_id: int | None = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="Vui lòng tải lên file Excel .xlsx hoặc .xlsm.")
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id, require_for_write=False)
    try:
        workbook = load_workbook(BytesIO(file.file.read()), read_only=True, data_only=True)
        rows = list(workbook.active.iter_rows(values_only=True))
        if not rows:
            raise HTTPException(status_code=400, detail="File Excel không có dữ liệu.")
        headers = _canonical_headers([
            str(value).strip() if value is not None else "" for value in rows[0]
        ], STORE_HEADER_ALIASES)
        if "code" not in headers or "name" not in headers:
            raise HTTPException(status_code=400, detail="Thiếu cột bắt buộc: Mã cửa hàng / Tên cửa hàng.")

        all_distributors = list(db.scalars(select(Distributor)).all())
        dist_by_key: dict[str, Distributor] = {}
        for d in all_distributors:
            if d.code:
                dist_by_key[d.code.strip().upper()] = d
            if d.name:
                dist_by_key[d.name.strip().upper()] = d

        existing_stmt = select(StoreModel)
        if current_user.distributor_id is not None:
            existing_stmt = existing_stmt.where(StoreModel.distributor_id == current_user.distributor_id)
        existing_by_key = {
            (s.distributor_id, (s.code or "").strip().upper()): s
            for s in db.scalars(existing_stmt).all()
        }
        file_keys: set[tuple[int | None, str]] = set()
        imported = 0
        updated = 0
        for row_number, values in enumerate(rows[1:], start=2):
            data = dict(zip(headers, values))
            if not any(value is not None and str(value).strip() for value in values):
                continue
            code = str(data.get("code") or "").strip()
            name = str(data.get("name") or "").strip()
            # Bỏ qua dòng hướng dẫn phụ nếu giữ nguyên dòng 2 mẫu
            if "Bắt buộc" in code or "VD: CH-0001" in code or "Tên cửa hàng" in name:
                continue
            if not code:
                raise HTTPException(status_code=400, detail=f"Dòng {row_number}: mã cửa hàng không được để trống.")
            if not name:
                raise HTTPException(status_code=400, detail=f"Dòng {row_number}: tên cửa hàng không được để trống.")

            raw_dist = str(data.get("distributor") or "").strip()
            if raw_dist:
                matched_dist = dist_by_key.get(raw_dist.upper())
                if matched_dist is None:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Dòng {row_number}: không tìm thấy Nhà phân phối '{raw_dist}'.",
                    )
                if current_user.distributor_id is not None and matched_dist.id != current_user.distributor_id:
                    raise HTTPException(
                        status_code=403,
                        detail=f"Dòng {row_number}: bạn không có quyền upload cửa hàng sang Nhà phân phối '{raw_dist}'.",
                    )
                row_dist_id = matched_dist.id
            else:
                if effective_dist_id is None:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Dòng {row_number}: thiếu Nhà phân phối (vui lòng điền cột Nhà phân phối trong Excel hoặc chọn Nhà phân phối khi upload).",
                    )
                row_dist_id = effective_dist_id

            code_key = code.upper()
            pair_key = (row_dist_id, code_key)
            if pair_key in file_keys:
                raise HTTPException(status_code=409, detail=f"Dòng {row_number}: mã cửa hàng {code} lặp trong file.")
            file_keys.add(pair_key)

            existing_store = existing_by_key.get(pair_key)
            if existing_store is not None:
                for field in ("name", "phone", "owner_name", "address", "district", "city", "route", "status"):
                    value = str(data.get(field) or "").strip()
                    if value:
                        setattr(existing_store, field, value)
                updated += 1
            else:
                store = StoreModel(
                    distributor_id=row_dist_id,
                    code=code,
                    name=name,
                    phone=str(data.get("phone") or "").strip() or None,
                    owner_name=str(data.get("owner_name") or "").strip() or None,
                    address=str(data.get("address") or "").strip() or None,
                    district=str(data.get("district") or "").strip() or None,
                    city=str(data.get("city") or "").strip() or None,
                    route=str(data.get("route") or "").strip() or None,
                    status=str(data.get("status") or "active").strip(),
                )
                db.add(store)
                existing_by_key[pair_key] = store
                imported += 1
        db.commit()
        return {"imported": imported + updated, "created": imported, "updated": updated}
    except HTTPException:
        db.rollback()
        raise
    except (ValueError, TypeError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Dữ liệu Excel không hợp lệ: {exc}") from exc
    except (InvalidFileException, BadZipFile, OSError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Không thể đọc file Excel: {exc}") from exc


class BulkDeleteStoresPayload(BaseModel):
    store_ids: List[int]


class BulkAssignRoutePayload(BaseModel):
    store_ids: List[int]
    route: str | None = None


@router.post("/bulk-assign-route")
def bulk_assign_route(
    payload: BulkAssignRoutePayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Đăng ký / cập nhật tuyến giao hàng hàng loạt cho danh sách Cửa hàng."""
    unique_ids = list(dict.fromkeys(payload.store_ids))
    if not unique_ids:
        raise HTTPException(status_code=400, detail="Vui lòng chọn ít nhất 1 cửa hàng để đăng ký tuyến.")

    clean_route = (payload.route or "").strip() or None
    stores = db.scalars(select(StoreModel).where(StoreModel.id.in_(unique_ids))).all()
    updated_ids: list[int] = []
    for st in stores:
        ensure_entity_in_distributor_scope(current_user, st.distributor_id)
        st.route = clean_route
        updated_ids.append(st.id)
    db.commit()
    return {
        "ok": True,
        "updated": len(updated_ids),
        "updated_ids": updated_ids,
        "route": clean_route,
    }


@router.post("/bulk-delete")
def bulk_delete_stores(
    payload: BulkDeleteStoresPayload,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_or_accountant),
):
    """Xóa hàng loạt Cửa hàng theo danh sách ID. Các mã KH đang gắn sẽ tự động gỡ liên kết (SET NULL)."""
    unique_ids = list(dict.fromkeys(payload.store_ids))
    if not unique_ids:
        raise HTTPException(status_code=400, detail="Vui lòng chọn ít nhất 1 cửa hàng để xóa.")

    stores = db.scalars(select(StoreModel).where(StoreModel.id.in_(unique_ids))).all()
    deleted_ids: list[int] = []
    skipped: list[dict[str, object]] = []
    for st in stores:
        ensure_entity_in_distributor_scope(current_user, st.distributor_id)
        try:
            with db.begin_nested():
                db.delete(st)
                db.flush()
            deleted_ids.append(st.id)
        except IntegrityError:
            skipped.append(
                {
                    "id": st.id,
                    "code": st.code,
                    "name": st.name,
                    "reason": "Đang có dữ liệu liên kết",
                }
            )
    db.commit()
    return {
        "ok": True,
        "deleted": len(deleted_ids),
        "deleted_ids": deleted_ids,
        "skipped": skipped,
    }


@router.get("/", response_model=List[Store])
def list_stores(
    skip: int = 0,
    limit: int = 5000,
    status: str | None = None,
    distributor_id: int | None = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(current_user, distributor_id, require_for_write=False)
    return store_crud.list_(db, skip=skip, limit=limit, status=status, distributor_id=effective_dist_id)


@router.post("/", response_model=Store, status_code=201)
def create_store(
    payload: StoreCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    effective_dist_id = resolve_distributor_scope(
        current_user, payload.distributor_id, require_for_write=True
    )
    scoped_payload = payload.model_copy(update={"distributor_id": effective_dist_id})
    existing = store_crud.get_by_code(db, scoped_payload.code, distributor_id=effective_dist_id)
    if existing:
        raise HTTPException(status_code=409, detail="Mã cửa hàng đã tồn tại trong Nhà phân phối này.")
    return store_crud.create(db, scoped_payload)


@router.get("/{store_id}", response_model=Store)
def get_store(
    store_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    store = store_crud.get(db, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="Cửa hàng không tồn tại.")
    ensure_entity_in_distributor_scope(current_user, store.distributor_id)
    return store


@router.patch("/{store_id}", response_model=Store)
def update_store(
    store_id: int,
    payload: StoreUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    store = store_crud.get(db, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="Cửa hàng không tồn tại.")
    ensure_entity_in_distributor_scope(current_user, store.distributor_id)
    if current_user.distributor_id is not None and payload.distributor_id is not None:
        if payload.distributor_id != current_user.distributor_id:
            raise HTTPException(status_code=403, detail="Không thể chuyển cửa hàng sang Nhà phân phối khác.")
    return store_crud.update(db, store, payload)


@router.delete("/{store_id}", status_code=204)
def delete_store(
    store_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    store = store_crud.get(db, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="Cửa hàng không tồn tại.")
    ensure_entity_in_distributor_scope(current_user, store.distributor_id)
    store_crud.delete(db, store)
    return Response(status_code=204)

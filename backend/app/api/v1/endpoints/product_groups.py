import re
from sqlalchemy import text
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Response
from io import BytesIO
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from zipfile import BadZipFile
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, joinedload

from app.core.auth import (
    ensure_entity_in_distributor_scope,
    get_current_user,
    resolve_distributor_scope,
)
from app.core.database import get_db
from app.models.customer import Company
from app.models.employee import Employee
from app.models.multi_tenant_invoice import Distributor
from app.models.user import User
from app.models.product import (
    Product, ProductCompany, ProductGroup, ProductGroupCompany, ProductGroupItem,
    DistributorProduct, InvoiceProduct,
)
from app.schemas.product_group import (
    ProductCompanyAssignmentView,
    ProductCompanyLinkView,
    ProductCompanyManagementView,
    ProductGroupCompanyLinkCreate,
    ProductGroupCompanyLinkView,
    ProductGroupDistributorCodeUpdate,
    ProductGroupCreate,
    ProductGroupItemAdd,
    ProductGroupItemView,
    ProductGroupRepresentativeUpdate,
    ProductGroupView,
    SalesManagerInfo,
    DistributorProductItem,
    DistributorProductCreate,
    DistributorProductUpdate,
    DistributorProductInvoiceMappingUpdate,
    DistributorProductManagersUpdate,
    DistributorProductBulkDelete,
)

router = APIRouter(prefix="/product-groups", tags=["product-groups"])


@router.get("/products/companies/template")
def download_product_company_template():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "SKU-Cong ty"
    sheet.append(["sku", "company_code", "distributor_sku", "distributor_name", "role"])
    sheet.append(["01CX01", "001", "NPP-01CX01-A", "Sản phẩm NPP A", "MANAGER"])
    output = BytesIO()
    workbook.save(output)
    return Response(
        content=output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="mau-sku-cong-ty.xlsx"'},
    )


@router.post("/products/companies/upload")
def upload_product_company_links(file: UploadFile = File(...), db: Session = Depends(get_db)):
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="Vui lòng tải lên file Excel .xlsx hoặc .xlsm.")
    try:
        workbook = load_workbook(BytesIO(file.file.read()), read_only=True, data_only=True)
        rows = list(workbook.active.iter_rows(values_only=True))
        if not rows:
            raise HTTPException(status_code=400, detail="File Excel không có dữ liệu.")
        headers = [str(value).strip().lower() if value is not None else "" for value in rows[0]]
        required = {"sku", "company_code", "distributor_sku"}
        if not required.issubset(headers):
            raise HTTPException(status_code=400, detail="File cần có cột sku và company_code.")
        products = {product.sku: product for product in db.scalars(select(Product)).all()}
        companies = {company.code: company for company in db.scalars(select(Company)).all()}
        group_items = db.scalars(select(ProductGroupItem).options(selectinload(ProductGroupItem.product), selectinload(ProductGroupItem.group))).all()
        groups = {item.product.sku: item.group for item in group_items}
        groups_by_name = {item.group.name.strip().casefold(): item.group for item in group_items}
        group_company_links = db.execute(
            select(ProductGroupCompany, Company)
            .join(Company, Company.id == ProductGroupCompany.company_id)
        ).all()
        groups_by_npp = {
            f"{company.code.casefold()}|{link.distributor_sku.strip().casefold()}": link.product_group_id
            for link, company in group_company_links
            if link.distributor_sku and company.code
        }
        existing = {(link.product_group_id, link.company_id) for link in db.scalars(select(ProductGroupCompany)).all()}
        added = 0
        skipped = 0
        errors: list[str] = []
        for row_number, values in enumerate(rows[1:], start=2):
            data = dict(zip(headers, values))
            sku = str(data.get("sku") or "").strip().upper()
            company_code = str(data.get("company_code") or "").strip()
            role = str(data.get("role") or "MANAGER").strip().upper()
            group_name = str(data.get("group_name") or "").strip()
            distributor_sku = str(data.get("distributor_sku") or "").strip()
            distributor_name = str(data.get("distributor_name") or "").strip() or None
            if not sku and not company_code:
                continue
            product = products.get(sku)
            company = companies.get(company_code)
            if not product or not company:
                errors.append(f"Dòng {row_number}: không tìm thấy SKU {sku} hoặc công ty {company_code}.")
                continue
            group_key = group_name.casefold() if group_name else f"{company_code.casefold()}|{distributor_sku.casefold()}"
            group = groups_by_name.get(group_key)
            if not group and not group_name:
                existing_group_id = groups_by_npp.get(group_key)
                group = db.get(ProductGroup, existing_group_id) if existing_group_id else None
            group = group or groups.get(sku)
            if not group:
                group = ProductGroup(name=group_name or f"SKU dùng chung {distributor_sku}", representative_product_id=product.id)
                db.add(group)
                db.flush()
                db.add(ProductGroupItem(product_group_id=group.id, product_id=product.id))
                groups[sku] = group
                groups_by_name[group_key] = group
            elif not db.scalar(select(ProductGroupItem).where(ProductGroupItem.product_group_id == group.id, ProductGroupItem.product_id == product.id)):
                if product.id in groups and groups[product.sku].id != group.id:
                    old_group = groups[product.sku]
                    old_items = db.scalars(select(ProductGroupItem).where(ProductGroupItem.product_group_id == old_group.id)).all()
                    old_links = db.scalars(select(ProductGroupCompany).where(ProductGroupCompany.product_group_id == old_group.id)).all()
                    if len(old_items) != 1 or old_links:
                        errors.append(f"Dòng {row_number}: SKU {sku} đã thuộc nhóm khác.")
                        continue
                    db.delete(old_items[0])
                db.add(ProductGroupItem(product_group_id=group.id, product_id=product.id))
                db.flush()
                groups[sku] = group
            if not group_name:
                groups_by_npp[group_key] = group.id
            key = (group.id, company.id)
            if key in existing:
                skipped += 1
                continue
            db.add(ProductGroupCompany(product_group_id=group.id, company_id=company.id, role=role, distributor_sku=distributor_sku, distributor_name=distributor_name))
            existing.add(key)
            added += 1
        if errors:
            db.rollback()
            raise HTTPException(status_code=400, detail="; ".join(errors[:10]))
        db.commit()
        return {"added": added, "skipped": skipped}
    except HTTPException:
        db.rollback()
        raise
    except (ValueError, TypeError, InvalidFileException, BadZipFile, OSError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Không thể đọc file Excel: {exc}") from exc


@router.post("/products/companies/assign-all")
def assign_companies_to_all_products(company_ids: list[int], db: Session = Depends(get_db)):
    if not company_ids:
        raise HTTPException(status_code=400, detail="Cần chọn ít nhất một công ty.")
    companies = db.scalars(select(Company).where(Company.id.in_(set(company_ids)))).all()
    if len(companies) != len(set(company_ids)):
        raise HTTPException(status_code=400, detail="Một hoặc nhiều công ty không tồn tại.")
    products = db.scalars(select(Product)).all()
    existing = {(link.product_id, link.company_id) for link in db.scalars(select(ProductCompany)).all()}
    added = 0
    for product in products:
        for company in companies:
            if (product.id, company.id) not in existing:
                db.add(ProductCompany(product_id=product.id, company_id=company.id, role="MANAGER"))
                added += 1
    db.commit()
    return {"products": len(products), "companies": len(companies), "added": added}


@router.post("/companies/assign-all")
def assign_companies_to_all_groups(company_ids: list[int], db: Session = Depends(get_db)):
    if not company_ids:
        raise HTTPException(status_code=400, detail="Cần chọn ít nhất một công ty.")
    companies = db.scalars(select(Company).where(Company.id.in_(set(company_ids)))).all()
    if len(companies) != len(set(company_ids)):
        raise HTTPException(status_code=400, detail="Một hoặc nhiều công ty không tồn tại.")
    products = db.scalars(select(Product).order_by(Product.sku)).all()
    grouped_product_ids = set(db.scalars(select(ProductGroupItem.product_id)).all())
    groups = db.scalars(select(ProductGroup)).all()
    for product in products:
        if product.id in grouped_product_ids:
            continue
        group = ProductGroup(name=f"Nhóm {product.sku}", representative_product_id=product.id)
        db.add(group)
        db.flush()
        db.add(ProductGroupItem(product_group_id=group.id, product_id=product.id))
        groups.append(group)
    existing = {(link.product_group_id, link.company_id) for link in db.scalars(select(ProductGroupCompany)).all()}
    added = 0
    for group in groups:
        for company in companies:
            if (group.id, company.id) not in existing:
                db.add(ProductGroupCompany(product_group_id=group.id, company_id=company.id, role="MANAGER"))
                added += 1
    db.commit()
    return {"groups": len(groups), "companies": len(companies), "added": added}


def _load_group(db: Session, group_id: int) -> ProductGroup:
    group = db.scalar(
        select(ProductGroup)
        .options(selectinload(ProductGroup.items))
        .where(ProductGroup.id == group_id)
    )
    if not group:
        raise HTTPException(status_code=404, detail="Product group not found")
    return group


@router.get("/", response_model=list[ProductGroupView])
def list_groups(db: Session = Depends(get_db)):
    return db.scalars(
        select(ProductGroup).options(selectinload(ProductGroup.items)).order_by(ProductGroup.name)
    ).all()


@router.post("/", response_model=ProductGroupView, status_code=201)
def create_group(payload: ProductGroupCreate, db: Session = Depends(get_db)):
    product_ids = set(payload.product_ids)
    product_ids.add(payload.representative_product_id)
    products = db.scalars(select(Product).where(Product.id.in_(product_ids))).all()
    if len(products) != len(product_ids):
        raise HTTPException(status_code=400, detail="Một hoặc nhiều SKU không tồn tại.")
    existing = db.scalars(select(ProductGroupItem.product_id).where(ProductGroupItem.product_id.in_(product_ids))).all()
    if existing:
        raise HTTPException(status_code=409, detail=f"SKU đã thuộc nhóm khác: {', '.join(map(str, existing))}")

    group = ProductGroup(name=payload.name.strip(), representative_product_id=payload.representative_product_id)
    db.add(group)
    db.flush()
    db.add_all([
        ProductGroupItem(product_group_id=group.id, product_id=product_id)
        for product_id in product_ids
    ])
    db.commit()
    return _load_group(db, group.id)


@router.patch("/{group_id}/representative", response_model=ProductGroupView)
def change_representative(group_id: int, payload: ProductGroupRepresentativeUpdate, db: Session = Depends(get_db)):
    group = _load_group(db, group_id)
    if not any(item.product_id == payload.product_id for item in group.items):
        raise HTTPException(status_code=400, detail="SKU đại diện mới phải là thành viên của nhóm.")
    group.representative_product_id = payload.product_id
    db.commit()
    return _load_group(db, group_id)


@router.post("/{group_id}/items", response_model=ProductGroupItemView, status_code=201)
def add_group_item(group_id: int, payload: ProductGroupItemAdd, db: Session = Depends(get_db)):
    _load_group(db, group_id)
    if not db.get(Product, payload.product_id):
        raise HTTPException(status_code=404, detail="SKU not found")
    if db.scalar(select(ProductGroupItem).where(ProductGroupItem.product_id == payload.product_id)):
        raise HTTPException(status_code=409, detail="SKU đã thuộc một nhóm sản phẩm khác.")
    item = ProductGroupItem(product_group_id=group_id, product_id=payload.product_id, conversion_factor=payload.conversion_factor)
    db.add(item)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="SKU đã thuộc một nhóm sản phẩm khác.") from None
    db.refresh(item)
    return item


@router.delete("/{group_id}/items/{product_id}")
def remove_group_item(group_id: int, product_id: int, db: Session = Depends(get_db)):
    group = _load_group(db, group_id)
    if group.representative_product_id == product_id:
        raise HTTPException(status_code=400, detail="Hãy chọn SKU đại diện khác trước khi gỡ SKU này.")
    item = db.scalar(select(ProductGroupItem).where(ProductGroupItem.product_group_id == group_id, ProductGroupItem.product_id == product_id))
    if not item:
        raise HTTPException(status_code=404, detail="SKU không thuộc nhóm này.")
    db.delete(item)
    db.commit()
    return {"success": True}


@router.post("/{group_id}/companies", response_model=ProductGroupCompanyLinkView, status_code=201)
def link_group_company(group_id: int, payload: ProductGroupCompanyLinkCreate, db: Session = Depends(get_db)):
    _load_group(db, group_id)
    if not db.get(Company, payload.company_id):
        raise HTTPException(status_code=404, detail="Company not found")
    npp_code = (payload.distributor_sku or '').strip()
    if not npp_code:
        npp_code = db.execute(text("SELECT MIN(distributor_sku) FROM product_group_companies WHERE product_group_id = :g AND distributor_sku <> ''"), {'g': group_id}).scalar()
    if not npp_code:
        top = db.execute(text("SELECT MAX(CAST(distributor_sku AS INTEGER)) FROM product_group_companies WHERE distributor_sku ~ '^[0-9]{4}$'")).scalar()
        npp_code = f'{(top or 0) + 1:04d}'
    link = ProductGroupCompany(product_group_id=group_id, company_id=payload.company_id, role=payload.role.strip().upper(), distributor_sku=npp_code, distributor_name=payload.distributor_name)
    db.add(link)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Công ty đã được gán vào nhóm này.") from None
    db.refresh(link)
    return link


@router.delete("/{group_id}/companies/{company_id}")
def unlink_group_company(group_id: int, company_id: int, db: Session = Depends(get_db)):
    link = db.scalar(select(ProductGroupCompany).where(ProductGroupCompany.product_group_id == group_id, ProductGroupCompany.company_id == company_id))
    if not link:
        raise HTTPException(status_code=404, detail="Company is not linked to this group")
    db.delete(link)
    db.commit()
    return {"success": True}


@router.patch("/{group_id}/companies/distributor-code")
def update_group_distributor_code(
    group_id: int,
    payload: ProductGroupDistributorCodeUpdate,
    db: Session = Depends(get_db),
):
    group = _load_group(db, group_id)
    code = payload.distributor_sku.strip()
    name = payload.distributor_name.strip() if payload.distributor_name else None
    if not code:
        raise HTTPException(status_code=422, detail="Mã NPP không được để trống.")
    if code.isdigit() and len(code) != 4:
        raise HTTPException(status_code=422, detail="Mã NPP số phải gồm đúng 4 chữ số.")

    duplicate = db.scalar(
        select(ProductGroupCompany.product_group_id)
        .where(
            ProductGroupCompany.distributor_sku == code,
            ProductGroupCompany.product_group_id != group_id,
        )
        .limit(1)
    )
    if duplicate is not None:
        raise HTTPException(status_code=409, detail=f"Mã NPP {code} đã được gán cho nhóm SKU khác.")

    links = db.scalars(
        select(ProductGroupCompany).where(ProductGroupCompany.product_group_id == group_id)
    ).all()
    if not links:
        raise HTTPException(status_code=400, detail="Nhóm SKU chưa được gán công ty; hãy gán công ty trước khi sửa mã NPP.")
    for link in links:
        link.distributor_sku = code
        link.distributor_name = name
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"Mã NPP {code} không thể lưu do bị trùng.") from None
    return {
        "product_group_id": group_id,
        "distributor_sku": code,
        "distributor_name": name,
        "companies_updated": len(links),
    }


@router.post("/products/{product_id}/companies", response_model=ProductCompanyLinkView, status_code=201)
def link_product_company(product_id: int, payload: ProductGroupCompanyLinkCreate, db: Session = Depends(get_db)):
    if not db.get(Product, product_id):
        raise HTTPException(status_code=404, detail="SKU not found")
    if not db.get(Company, payload.company_id):
        raise HTTPException(status_code=404, detail="Company not found")
    link = ProductCompany(product_id=product_id, company_id=payload.company_id, role=payload.role.strip().upper())
    db.add(link)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Công ty đã được gán vào SKU này.") from None
    db.refresh(link)
    return link


@router.get("/products/{product_id}/companies", response_model=list[ProductCompanyLinkView])
def list_product_companies(product_id: int, db: Session = Depends(get_db)):
    if not db.get(Product, product_id):
        raise HTTPException(status_code=404, detail="SKU not found")
    return db.scalars(
        select(ProductCompany)
        .where(ProductCompany.product_id == product_id)
        .order_by(ProductCompany.role, ProductCompany.company_id)
    ).all()


def _parse_sales_manager_codes(raw: list[str] | str | None) -> list[str]:
    if raw is None:
        return []
    tokens: list[str] = []
    if isinstance(raw, str):
        tokens = re.split(r"[,;\n\r]+", raw)
    else:
        for entry in raw:
            if entry is None:
                continue
            tokens.extend(re.split(r"[,;\n\r]+", str(entry)))
    result: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        code = tok.strip().upper()
        if code and code not in seen:
            seen.add(code)
            result.append(code)
    return result


def _serialize_sales_manager_codes(codes: list[str]) -> str | None:
    cleaned = _parse_sales_manager_codes(codes)
    return ",".join(cleaned) if cleaned else None


def _load_employee_lookup(db: Session) -> dict[str, Employee]:
    lookup: dict[str, Employee] = {}
    employees = db.scalars(select(Employee)).all()
    for emp in employees:
        if emp.code:
            lookup[emp.code.strip().upper()] = emp
    for emp in employees:
        if emp.vinamilk_code:
            vk = emp.vinamilk_code.strip().upper()
            if vk and vk not in lookup:
                lookup[vk] = emp
    return lookup


def _resolve_sales_managers(
    codes: list[str],
    emp_lookup: dict[str, Employee] | None = None,
) -> list[SalesManagerInfo]:
    lookup = emp_lookup or {}
    managers: list[SalesManagerInfo] = []
    for code in codes:
        emp = lookup.get(code.upper())
        if emp is not None:
            managers.append(
                SalesManagerInfo(
                    code=code,
                    employee_id=emp.id,
                    employee_code=emp.code,
                    vinamilk_code=emp.vinamilk_code,
                    name=emp.name,
                    nickname=emp.nickname,
                    position=emp.position,
                    phone=emp.phone,
                    email=emp.email,
                    status=emp.status,
                    matched=True,
                )
            )
        else:
            managers.append(SalesManagerInfo(code=code, matched=False))
    return managers


def _sync_dms_spec_to_products(db: Session, dp: DistributorProduct) -> None:
    """Đồng bộ quy cách thùng (boxes_per_carton) từ SP DMS sang các SP CQT/Kho liên kết."""
    bpc = max(1, int(dp.boxes_per_carton or 1))
    sku_u = (dp.distributor_sku or "").strip().upper()
    conditions = []
    if dp.invoice_product_id:
        conditions.append(Product.invoice_product_id == dp.invoice_product_id)
    if sku_u:
        conditions.append(func.upper(Product.sku) == sku_u)
        conditions.append(func.upper(Product._npp_code) == sku_u)
    if not conditions:
        return
    stmt = select(Product).where(or_(*conditions))
    for prod in db.scalars(stmt).all():
        prod.boxes_per_carton = bpc


def _serialize_distributor_product(
    item: DistributorProduct,
    *,
    fallback_price: float = 0.0,
    fallback_boxes_per_carton: int = 1,
    emp_lookup: dict[str, Employee] | None = None,
) -> DistributorProductItem:
    ip = item.invoice_product
    stored_price = float(item.unit_price or 0.0)
    eff_price = stored_price if stored_price > 0 else float(fallback_price or 0.0)
    stored_spec = int(item.boxes_per_carton or 1)
    eff_spec = stored_spec if stored_spec > 1 else max(1, int(fallback_boxes_per_carton or 1))
    mgr_codes = _parse_sales_manager_codes(item.sales_manager_codes)
    mgr_infos = _resolve_sales_managers(mgr_codes, emp_lookup)
    return DistributorProductItem(
        id=item.id,
        distributor_id=item.distributor_id,
        distributor_name=item.distributor_name or "",
        distributor_sku=item.distributor_sku,
        distributor_product_name=item.distributor_product_name,
        invoice_product_id=item.invoice_product_id,
        invoice_product_code=(ip.code if ip else item.invoice_product_code),
        invoice_product_name=(ip.name if ip else item.invoice_product_name),
        invoice_product_unit=(ip.unit_name if ip else None),
        invoice_product_vat_rate=(ip.vat_rate if ip else None),
        conversion_num=max(1, int(item.conversion_num or 1)),
        conversion_den=max(1, int(item.conversion_den or 1)),
        supplier=item.supplier or "",
        unit=item.unit or "HOP",
        unit_price=round(eff_price, 4),
        boxes_per_carton=eff_spec,
        sales_manager_codes=mgr_codes,
        sales_managers=mgr_infos,
        company_id=item.company_id,
        company_code=item.company.code if item.company else None,
        company_name=item.company.name if item.company else None,
        status=item.status or "active",
    )


@router.get("/distributor-products/options")
def list_distributor_product_options(
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Danh sách mã sản phẩm DMS gọn nhẹ phục vụ dropdown tạo đơn (1 câu SQL phẳng, Single Source of Truth từ distributor_products)."""
    scoped_dist_id = resolve_distributor_scope(current_user, distributor_id)
    stmt = (
        select(
            DistributorProduct.id,
            DistributorProduct.distributor_sku,
            DistributorProduct.distributor_product_name,
            DistributorProduct.unit,
            DistributorProduct.supplier,
            DistributorProduct.unit_price,
            DistributorProduct.boxes_per_carton,
            DistributorProduct.sales_manager_codes,
            DistributorProduct.status,
        )
        .where((DistributorProduct.status.is_(None)) | (DistributorProduct.status != "inactive"))
        .order_by(DistributorProduct.id.desc())
    )
    if scoped_dist_id is not None:
        stmt = stmt.where(
            (DistributorProduct.distributor_id == scoped_dist_id)
            | (DistributorProduct.distributor_id.is_(None))
        )
    rows = db.execute(stmt).all()
    from app.core.auth import resolve_staff_order_scope_codes

    staff_codes = resolve_staff_order_scope_codes(db, current_user)
    if staff_codes:
        rows = [
            r
            for r in rows
            if set(_parse_sales_manager_codes(r.sales_manager_codes)) & staff_codes
        ]
    return [
        {
            "id": r.id,
            "distributor_sku": r.distributor_sku or "",
            "distributor_product_name": r.distributor_product_name or "",
            "unit": r.unit or "HOP",
            "supplier": r.supplier or "",
            "unit_price": round(float(r.unit_price or 0.0), 4),
            "boxes_per_carton": max(1, int(r.boxes_per_carton or 1)),
            "status": r.status or "active",
        }
        for r in rows
    ]


@router.get("/distributor-products", response_model=list[DistributorProductItem])
def list_distributor_products(
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Danh sách mã sản phẩm DMS (cô lập theo Nhà phân phối)."""
    scoped_dist_id = resolve_distributor_scope(current_user, distributor_id)
    stmt = (
        select(DistributorProduct)
        .options(
            joinedload(DistributorProduct.company),
            joinedload(DistributorProduct.invoice_product),
        )
        .order_by(DistributorProduct.id.desc())
    )
    if scoped_dist_id is not None:
        stmt = stmt.where(
            (DistributorProduct.distributor_id == scoped_dist_id)
            | (DistributorProduct.distributor_id.is_(None))
        )
    items = db.scalars(stmt).all()
    from app.core.auth import resolve_staff_order_scope_codes

    staff_codes = resolve_staff_order_scope_codes(db, current_user)
    if staff_codes:
        items = [
            it
            for it in items
            if set(_parse_sales_manager_codes(it.sales_manager_codes)) & staff_codes
        ]
    emp_lookup = _load_employee_lookup(db)

    # Batch-enrich đơn giá & quy cách từ bảng Product (nếu DistributorProduct chưa lưu tay)
    skus = {it.distributor_sku.strip().upper() for it in items if it.distributor_sku}
    prod_info_by_code: dict[str, tuple[float, int]] = {}
    if skus:
        prod_rows = db.execute(
            select(Product.sku, Product._npp_code, Product.base_price, Product.boxes_per_carton).where(
                func.upper(Product.sku).in_(skus) | func.upper(Product._npp_code).in_(skus)
            )
        ).all()
        for p_sku, p_npp, p_price, p_bpc in prod_rows:
            val = (float(p_price or 0.0), max(1, int(p_bpc or 1)))
            if p_sku:
                k = p_sku.strip().upper()
                prev = prod_info_by_code.get(k)
                if prev is None or (val[0] > 0 and prev[0] <= 0):
                    prod_info_by_code[k] = val
            if p_npp:
                k = p_npp.strip().upper()
                prev = prod_info_by_code.get(k)
                if prev is None or (val[0] > 0 and prev[0] <= 0):
                    prod_info_by_code[k] = val

    result: list[DistributorProductItem] = []
    for item in items:
        sku_u = (item.distributor_sku or "").strip().upper()
        fb_price, fb_spec = prod_info_by_code.get(sku_u, (0.0, 1))
        result.append(
            _serialize_distributor_product(
                item,
                fallback_price=fb_price,
                fallback_boxes_per_carton=fb_spec,
                emp_lookup=emp_lookup,
            )
        )
    return result


@router.get("/products/company-links", response_model=list[ProductCompanyManagementView])
def list_product_company_links(
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Lấy danh sách mã sản phẩm NPP nội bộ (cô lập theo NPP) để hiển thị và chọn SKU trong dropdown."""
    scoped_dist_id = resolve_distributor_scope(current_user, distributor_id)
    stmt = (
        select(DistributorProduct)
        .options(joinedload(DistributorProduct.company))
        .order_by(DistributorProduct.id.desc())
    )
    if scoped_dist_id is not None:
        stmt = stmt.where(
            (DistributorProduct.distributor_id == scoped_dist_id)
            | (DistributorProduct.distributor_id.is_(None))
        )
    items = db.scalars(stmt).all()
    all_products = db.scalars(select(Product)).all()
    prod_by_npp = {p.npp_code.strip().upper(): p for p in all_products if p.npp_code}

    result: list[ProductCompanyManagementView] = []
    for item in items:
        clean_code = item.distributor_sku.strip().upper()
        # Chỉ liên kết khi có Product trong hệ thống thực sự được gán mã npp_code này
        matched_prod = prod_by_npp.get(clean_code)
        rep_sku = matched_prod.sku if matched_prod else ""
        rep_name = matched_prod.name if matched_prod else item.distributor_product_name

        companies = []
        if item.company:
            companies.append(ProductCompanyAssignmentView(
                id=item.id,
                company_id=item.company.id,
                company_code=item.company.code,
                company_name=item.company.name,
                role="MANAGER",
                status=item.status or "active",
                distributor_sku=item.distributor_sku,
                distributor_name=item.distributor_product_name,
            ))

        result.append(ProductCompanyManagementView(
            product_group_id=item.id,
            group_name=item.distributor_product_name,
            representative_sku=rep_sku,
            representative_name=rep_name,
            member_skus=[item.distributor_sku],
            member_names=[item.distributor_product_name],
            companies=companies,
            supplier=item.supplier or "Vinamilk",
            order_count=0,
            total_ordered_qty=0.0,
            unit_price=0.0,
            unit=item.unit or "HOP",
        ))

    return result


@router.delete("/products/{product_id}/companies/{company_id}")
def unlink_product_company(product_id: int, company_id: int, db: Session = Depends(get_db)):
    link = db.scalar(
        select(ProductCompany).where(
            ProductCompany.product_id == product_id,
            ProductCompany.company_id == company_id,
        )
    )
    if not link:
        raise HTTPException(status_code=404, detail="Company is not linked to this SKU")
    db.delete(link)
    db.commit()
    return {"success": True}


from pydantic import BaseModel

class DistributorSkuMappingPayload(BaseModel):
    distributor_sku: str
    target_sku: str | None = None
    distributor_name: str | None = None


@router.post("/distributor-mapping")
def map_distributor_sku(payload: DistributorSkuMappingPayload, db: Session = Depends(get_db)):
    """Ghép hoặc cập nhật ánh xạ giữa Mã sản phẩm web NCC (Mã NPP) và Mã SKU CQT."""
    dms_code = payload.distributor_sku.strip().upper()
    target_sku = payload.target_sku.strip().upper() if payload.target_sku else None

    # Tìm sản phẩm CQT đích
    target_prod = None
    if target_sku:
        target_prod = db.scalar(select(Product).where(Product.sku == target_sku))
        if not target_prod:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy mã SKU CQT '{target_sku}'.")

    # Cập nhật Product nếu có
    if target_prod:
        target_prod.npp_code = dms_code
        db.commit()

    return {
        "success": True,
        "distributor_sku": dms_code,
        "mapped_sku": target_prod.sku if target_prod else None,
        "message": f"Đã ghép mã NPP '{dms_code}' với SKU CQT '{target_prod.sku}'." if target_prod else f"Đã lưu mã NPP '{dms_code}'."
    }


@router.post("/distributor-products", response_model=DistributorProductItem)
def create_distributor_product(
    payload: DistributorProductCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Thêm mới 1 dòng mã sản phẩm NPP nội bộ (cô lập theo distributor_id và hỗ trợ nhiều Công ty QL)."""
    scoped_dist_id = resolve_distributor_scope(current_user, payload.distributor_id)
    clean_sku = payload.distributor_sku.strip().upper()
    if not clean_sku or not payload.distributor_product_name.strip():
        raise HTTPException(status_code=400, detail="Mã SP NPP và Tên sản phẩm không được để trống.")

    target_company_id = payload.company_id if (payload.company_id and payload.company_id > 0) else None

    # Kiểm tra company_id nếu có (đồng thời kiểm tra quyền tenant và suy ra distributor_id)
    if target_company_id is not None:
        comp = db.get(Company, target_company_id)
        if not comp:
            raise HTTPException(status_code=400, detail="Công ty quản lý không tồn tại.")
        ensure_entity_in_distributor_scope(current_user, comp.distributor_id)
        if scoped_dist_id is None and comp.distributor_id is not None:
            scoped_dist_id = comp.distributor_id

    # Kiểm tra trùng theo bộ (distributor_id, distributor_sku, company_id)
    dup_stmt = select(DistributorProduct).where(DistributorProduct.distributor_sku == clean_sku)
    if scoped_dist_id is not None:
        dup_stmt = dup_stmt.where(DistributorProduct.distributor_id == scoped_dist_id)
    else:
        dup_stmt = dup_stmt.where(DistributorProduct.distributor_id.is_(None))
    if target_company_id is not None:
        dup_stmt = dup_stmt.where(DistributorProduct.company_id == target_company_id)
    else:
        dup_stmt = dup_stmt.where(DistributorProduct.company_id.is_(None))
    existing = db.scalar(dup_stmt)
    if existing:
        if target_company_id is not None:
            raise HTTPException(
                status_code=400,
                detail=f"Mã SP NPP '{clean_sku}' đã được đăng ký cho Công ty quản lý này rồi.",
            )
        raise HTTPException(
            status_code=400,
            detail=f"Mã SP NPP '{clean_sku}' (chưa gán Công ty QL) đã tồn tại trong hệ thống.",
        )

    resolved_dist_name = (payload.distributor_name or "").strip()
    if not resolved_dist_name and scoped_dist_id is not None:
        dist_obj = db.get(Distributor, scoped_dist_id)
        if dist_obj:
            resolved_dist_name = dist_obj.name

    clean_inv_code = (payload.invoice_product_code or "").strip().upper() or None
    clean_inv_name = (payload.invoice_product_name or "").strip() or None
    target_ip_id: int | None = None
    if payload.invoice_product_id:
        ip_obj = db.get(InvoiceProduct, payload.invoice_product_id)
        if not ip_obj:
            raise HTTPException(status_code=400, detail="Sản phẩm xuất hóa đơn không tồn tại.")
        target_ip_id = ip_obj.id
        clean_inv_code = ip_obj.code
        clean_inv_name = ip_obj.name
    elif clean_inv_code:
        ip_q = select(InvoiceProduct).where(InvoiceProduct.code == clean_inv_code)
        if scoped_dist_id is not None:
            ip_q = ip_q.where(
                (InvoiceProduct.distributor_id == scoped_dist_id) | (InvoiceProduct.distributor_id.is_(None))
            )
        ip_obj = db.scalar(ip_q)
        if ip_obj:
            target_ip_id = ip_obj.id
            clean_inv_code = ip_obj.code
            clean_inv_name = ip_obj.name

    explicit_spec = max(1, int(payload.boxes_per_carton or 1))
    new_prod = DistributorProduct(
        distributor_id=scoped_dist_id,
        distributor_name=resolved_dist_name,
        distributor_sku=clean_sku,
        distributor_product_name=payload.distributor_product_name.strip(),
        invoice_product_id=target_ip_id,
        invoice_product_code=clean_inv_code,
        invoice_product_name=clean_inv_name,
        conversion_num=max(1, int(payload.conversion_num or 1)),
        conversion_den=max(1, int(payload.conversion_den or 1)),
        supplier=(payload.supplier or "").strip(),
        unit=(payload.unit or "HOP").strip().upper(),
        unit_price=max(0.0, float(payload.unit_price or 0.0)),
        boxes_per_carton=explicit_spec,
        sales_manager_codes=_serialize_sales_manager_codes(
            _parse_sales_manager_codes(payload.sales_manager_codes)
        ),
        company_id=target_company_id,
        status="active",
    )
    db.add(new_prod)
    db.flush()
    if explicit_spec > 1:
        _sync_dms_spec_to_products(db, new_prod)
    db.commit()
    db.refresh(new_prod)

    return _serialize_distributor_product(new_prod, emp_lookup=_load_employee_lookup(db))


@router.put("/distributor-products")
def update_distributor_product(
    payload: DistributorProductUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Chỉnh sửa thông tin mã sản phẩm NPP nội bộ, Mã/Tên SP xuất hóa đơn & gán/gỡ công ty quản lý."""
    orig_sku = (payload.original_code or payload.distributor_sku).strip().upper()
    target_sku = payload.distributor_sku.strip().upper()

    item: DistributorProduct | None = None
    if payload.id:
        item = db.get(DistributorProduct, payload.id)
    if not item and orig_sku:
        q = select(DistributorProduct).where(DistributorProduct.distributor_sku == orig_sku)
        if current_user.distributor_id is not None:
            q = q.where(DistributorProduct.distributor_id == current_user.distributor_id)
        item = db.scalar(q)
    if not item and target_sku:
        q = select(DistributorProduct).where(DistributorProduct.distributor_sku == target_sku)
        if current_user.distributor_id is not None:
            q = q.where(DistributorProduct.distributor_id == current_user.distributor_id)
        item = db.scalar(q)

    if not item:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã sản phẩm NPP để cập nhật.")

    ensure_entity_in_distributor_scope(current_user, item.distributor_id)

    # Xác định company_id đích trước khi kiểm tra trùng
    target_company_id: int | None = None
    if payload.company_id and payload.company_id > 0:
        comp = db.get(Company, payload.company_id)
        if comp:
            ensure_entity_in_distributor_scope(current_user, comp.distributor_id)
            target_company_id = comp.id

    target_dist_id = item.distributor_id
    if target_dist_id is None and current_user.distributor_id is not None:
        target_dist_id = current_user.distributor_id

    dup_stmt = select(DistributorProduct).where(
        DistributorProduct.distributor_sku == target_sku,
        DistributorProduct.id != item.id,
    )
    if target_dist_id is not None:
        dup_stmt = dup_stmt.where(DistributorProduct.distributor_id == target_dist_id)
    else:
        dup_stmt = dup_stmt.where(DistributorProduct.distributor_id.is_(None))
    if target_company_id is not None:
        dup_stmt = dup_stmt.where(DistributorProduct.company_id == target_company_id)
    else:
        dup_stmt = dup_stmt.where(DistributorProduct.company_id.is_(None))
    dup = db.scalar(dup_stmt)
    if dup:
        raise HTTPException(
            status_code=400,
            detail=f"Mã SP NPP '{target_sku}' đã tồn tại cho cùng Công ty quản lý này.",
        )

    old_sku = item.distributor_sku
    item.distributor_id = target_dist_id
    item.distributor_sku = target_sku

    if payload.distributor_product_name.strip():
        item.distributor_product_name = payload.distributor_product_name.strip()

    if "invoice_product_id" in payload.model_fields_set:
        if payload.invoice_product_id:
            ip_obj = db.get(InvoiceProduct, payload.invoice_product_id)
            if not ip_obj:
                raise HTTPException(status_code=400, detail="Sản phẩm xuất hóa đơn không tồn tại.")
            item.invoice_product_id = ip_obj.id
            item.invoice_product_code = ip_obj.code
            item.invoice_product_name = ip_obj.name
        else:
            item.invoice_product_id = None
            item.invoice_product_code = (payload.invoice_product_code or "").strip().upper() or None
            item.invoice_product_name = (payload.invoice_product_name or "").strip() or None
    else:
        item.invoice_product_code = (payload.invoice_product_code or "").strip().upper() or None
        item.invoice_product_name = (payload.invoice_product_name or "").strip() or None

    item.conversion_num = max(1, int(payload.conversion_num or 1))
    item.conversion_den = max(1, int(payload.conversion_den or 1))
    if payload.distributor_name:
        item.distributor_name = payload.distributor_name.strip()
    if payload.supplier:
        item.supplier = payload.supplier.strip()
    if payload.unit:
        item.unit = payload.unit.strip().upper()
    if payload.unit_price is not None:
        item.unit_price = max(0.0, float(payload.unit_price))
    if payload.boxes_per_carton is not None:
        item.boxes_per_carton = max(1, int(payload.boxes_per_carton))
        _sync_dms_spec_to_products(db, item)
    if "sales_manager_codes" in payload.model_fields_set:
        item.sales_manager_codes = _serialize_sales_manager_codes(
            _parse_sales_manager_codes(payload.sales_manager_codes)
        )
    item.company_id = target_company_id

    # Chỉ đổi npp_code trên Product nếu không còn dòng DistributorProduct nào khác dùng old_sku
    if old_sku and old_sku != target_sku:
        remaining_old = db.scalar(
            select(DistributorProduct.id).where(
                DistributorProduct.distributor_sku == old_sku,
                DistributorProduct.id != item.id,
            )
        )
        if not remaining_old:
            prods = db.scalars(select(Product).where(Product._npp_code == old_sku)).all()
            for p in prods:
                p.npp_code = target_sku

    db.commit()
    db.refresh(item)
    mgr_codes = _parse_sales_manager_codes(item.sales_manager_codes)
    mgr_infos = _resolve_sales_managers(mgr_codes, _load_employee_lookup(db))

    return {
        "success": True,
        "message": f"Đã cập nhật mã sản phẩm DMS '{item.distributor_sku}' thành công.",
        "id": item.id,
        "distributor_id": item.distributor_id,
        "distributor_sku": item.distributor_sku,
        "distributor_product_name": item.distributor_product_name,
        "invoice_product_id": item.invoice_product_id,
        "invoice_product_code": item.invoice_product_code,
        "invoice_product_name": item.invoice_product_name,
        "conversion_num": item.conversion_num,
        "conversion_den": item.conversion_den,
        "unit_price": float(item.unit_price or 0.0),
        "boxes_per_carton": max(1, int(item.boxes_per_carton or 1)),
        "sales_manager_codes": mgr_codes,
        "sales_managers": [m.model_dump() for m in mgr_infos],
        "company_id": item.company_id,
        "company_code": item.company.code if item.company else None,
        "company_name": item.company.name if item.company else None,
    }


@router.patch("/distributor-products/{item_id}/invoice-product", response_model=DistributorProductItem)
def assign_dms_product_invoice_product(
    item_id: int,
    payload: DistributorProductInvoiceMappingUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Gán hoặc gỡ nhanh Sản phẩm xuất hóa đơn và tỷ lệ quy đổi cho 1 Mã SP DMS."""
    item = db.scalar(
        select(DistributorProduct)
        .options(
            joinedload(DistributorProduct.company),
            joinedload(DistributorProduct.invoice_product),
        )
        .where(DistributorProduct.id == item_id)
    )
    if not item:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã sản phẩm DMS.")
    ensure_entity_in_distributor_scope(current_user, item.distributor_id)

    if "invoice_product_id" in payload.model_fields_set:
        if payload.invoice_product_id:
            ip_obj = db.get(InvoiceProduct, payload.invoice_product_id)
            if not ip_obj:
                raise HTTPException(status_code=404, detail="Không tìm thấy Sản phẩm xuất hóa đơn.")
            item.invoice_product_id = ip_obj.id
            item.invoice_product_code = ip_obj.code
            item.invoice_product_name = ip_obj.name
        else:
            item.invoice_product_id = None
            item.invoice_product_code = None
            item.invoice_product_name = None

    if payload.conversion_num is not None:
        item.conversion_num = max(1, int(payload.conversion_num))
    if payload.conversion_den is not None:
        item.conversion_den = max(1, int(payload.conversion_den))

    db.commit()
    db.refresh(item)
    return _serialize_distributor_product(item, emp_lookup=_load_employee_lookup(db))


@router.patch("/distributor-products/{item_id}/sales-managers", response_model=DistributorProductItem)
def update_dms_product_sales_managers(
    item_id: int,
    payload: DistributorProductManagersUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Cập nhật nhanh danh sách Mã nhân viên quản lý bán hàng cho 1 Mã SP DMS."""
    item = db.scalar(
        select(DistributorProduct)
        .options(
            joinedload(DistributorProduct.company),
            joinedload(DistributorProduct.invoice_product),
        )
        .where(DistributorProduct.id == item_id)
    )
    if not item:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã sản phẩm DMS.")
    ensure_entity_in_distributor_scope(current_user, item.distributor_id)

    codes = _parse_sales_manager_codes(payload.sales_manager_codes)
    item.sales_manager_codes = _serialize_sales_manager_codes(codes)
    db.commit()
    db.refresh(item)
    return _serialize_distributor_product(item, emp_lookup=_load_employee_lookup(db))


@router.delete("/distributor-products/{id_or_code}")
def delete_distributor_product(
    id_or_code: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Xóa mã sản phẩm NPP nội bộ khỏi danh mục (có kiểm tra quyền tenant)."""
    clean_val = id_or_code.strip()
    if not clean_val:
        raise HTTPException(status_code=400, detail="Mã sản phẩm không hợp lệ.")

    item: DistributorProduct | None = None
    if clean_val.isdigit():
        item = db.get(DistributorProduct, int(clean_val))
    if not item:
        q = select(DistributorProduct).where(DistributorProduct.distributor_sku == clean_val.upper())
        if current_user.distributor_id is not None:
            q = q.where(DistributorProduct.distributor_id == current_user.distributor_id)
        item = db.scalar(q)

    if not item:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã sản phẩm NPP cần xóa.")

    ensure_entity_in_distributor_scope(current_user, item.distributor_id)

    sku_to_remove = item.distributor_sku
    item_id = item.id
    db.delete(item)
    db.flush()

    # Chỉ gỡ npp_code trong Product nếu không còn dòng DistributorProduct nào khác giữ mã này
    still_exists = db.scalar(
        select(DistributorProduct.id).where(
            DistributorProduct.distributor_sku == sku_to_remove,
            DistributorProduct.id != item_id,
        )
    )
    if not still_exists:
        prods = db.scalars(select(Product).where(Product._npp_code == sku_to_remove)).all()
        for p in prods:
            p.npp_code = None

    db.commit()
    return {
        "success": True,
        "message": f"Đã xóa mã sản phẩm NPP '{sku_to_remove}' thành công.",
        "deleted_code": sku_to_remove,
    }


@router.post("/distributor-products/bulk-delete")
def bulk_delete_distributor_products(
    payload: DistributorProductBulkDelete,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Xóa hàng loạt nhiều mã SP DMS theo IDs hoặc Codes (cô lập theo tenant)."""
    items: list[DistributorProduct] = []
    if payload.ids:
        stmt = select(DistributorProduct).where(DistributorProduct.id.in_(payload.ids))
        if current_user.distributor_id is not None:
            stmt = stmt.where(DistributorProduct.distributor_id == current_user.distributor_id)
        items = list(db.scalars(stmt).all())
    elif payload.codes:
        clean_codes = [c.strip().upper() for c in payload.codes if c.strip()]
        if clean_codes:
            stmt = select(DistributorProduct).where(DistributorProduct.distributor_sku.in_(clean_codes))
            if current_user.distributor_id is not None:
                stmt = stmt.where(DistributorProduct.distributor_id == current_user.distributor_id)
            items = list(db.scalars(stmt).all())

    deleted_ids = [it.id for it in items]
    affected_skus = {it.distributor_sku for it in items if it.distributor_sku}

    for it in items:
        db.delete(it)
    db.flush()

    # Chỉ gỡ npp_code trên Product đối với những mã không còn dòng DistributorProduct nào giữ lại
    if affected_skus:
        still_used_skus = set(
            db.scalars(
                select(DistributorProduct.distributor_sku).where(
                    DistributorProduct.distributor_sku.in_(affected_skus)
                )
            ).all()
        )
        orphaned_skus = affected_skus - still_used_skus
        if orphaned_skus:
            prods = db.scalars(select(Product).where(Product._npp_code.in_(orphaned_skus))).all()
            for p in prods:
                p.npp_code = None

    db.commit()
    return {
        "success": True,
        "message": f"Đã xóa thành công {len(deleted_ids)} mã sản phẩm DMS.",
        "deleted_count": len(deleted_ids),
        "deleted_ids": deleted_ids,
    }


@router.get("/distributor-products/template")
def download_distributor_product_template():
    """Tải file Excel mẫu để thêm / cập nhật Danh sách mã sản phẩm DMS (hỗ trợ gán Mã SP Xuất HĐ & Tỷ lệ quy đổi)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "DS_Ma_SP_DMS"

    headers = [
        "STT",
        "Nhà phân phối",
        "Mã SP DMS",
        "Tên Sản Phẩm DMS",
        "Mã SP Xuất Hóa Đơn",
        "Tên Sản Phẩm Xuất Hóa Đơn",
        "Tỷ lệ quy đổi",
        "Quy cách (SL/Thùng)",
        "Nhà cung cấp",
        "Mã Công ty QL",
        "Tên Công ty QL",
        "Mã NV Quản Lý",
    ]
    ws.append(headers)

    sample_rows = [
        [1, "Nhà Phân Phối ABC", "01TD03-THUNG", "Sữa tươi tiệt trùng có đường 180ml (Thùng 48 hộp)", "01TD03", "Sữa tươi tiệt trùng có đường 180ml", "48/1", 48, "Vinamilk", "CT01", "Công ty TNHH Phân Phối A", "NV001, NV002, NV003"],
        [2, "Nhà Phân Phối ABC", "07KD12", "Sữa chua ăn lựu đỏ 100g", "07KD12", "Sữa chua ăn 100g", "1/1", 48, "Vinamilk", "", "", "NV001"],
        [3, "Nhà Phân Phối ABC", "900000173", "Mì Gấu Đỏ 30 gói Gà SP", "900000173", "Mì Gấu Đỏ 30 gói Gà SP", "1/1", 30, "Gấu Đỏ", "", "", ""],
    ]
    for row in sample_rows:
        ws.append(row)

    ws.column_dimensions["A"].width = 8
    ws.column_dimensions["B"].width = 24
    ws.column_dimensions["C"].width = 18
    ws.column_dimensions["D"].width = 40
    ws.column_dimensions["E"].width = 20
    ws.column_dimensions["F"].width = 40
    ws.column_dimensions["G"].width = 16
    ws.column_dimensions["H"].width = 20
    ws.column_dimensions["I"].width = 16
    ws.column_dimensions["J"].width = 16
    ws.column_dimensions["K"].width = 32
    ws.column_dimensions["L"].width = 28

    output = BytesIO()
    wb.save(output)
    return Response(
        content=output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="mau-danh-sach-ma-sp-dms.xlsx"'},
    )


def _parse_conversion_ratio(raw_val) -> tuple[int, int]:
    if raw_val is None:
        return 1, 1
    s = str(raw_val).strip()
    if not s:
        return 1, 1
    if "/" in s or ":" in s:
        sep = "/" if "/" in s else ":"
        parts = s.split(sep, 1)
        try:
            num = max(1, int(float(parts[0].strip())))
            den = max(1, int(float(parts[1].strip())))
            return num, den
        except ValueError:
            return 1, 1
    try:
        num = max(1, int(float(s.replace(",", "."))))
        return num, 1
    except ValueError:
        return 1, 1


@router.post("/distributor-products/upload")
def upload_distributor_products(
    file: UploadFile = File(...),
    distributor_id: int | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Upload file Excel để thêm mới và chỉnh sửa hàng loạt Danh sách mã sản phẩm DMS.
    - Hỗ trợ tự động nối với Danh sách SP xuất hóa đơn (`invoice_products`) theo `Mã SP Xuất Hóa Đơn`.
    - Hỗ trợ cột `Tỷ lệ quy đổi` (VD: `48/1` hoặc `48`).
    """
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm", ".xls")):
        raise HTTPException(status_code=400, detail="Vui lòng tải lên file Excel định dạng .xlsx hoặc .xls.")

    from datetime import datetime

    scoped_dist_id = resolve_distributor_scope(current_user, distributor_id)

    try:
        content = file.file.read()
        wb = load_workbook(BytesIO(content), read_only=True, data_only=True)
        sheet = wb.active
        rows = list(sheet.iter_rows(values_only=True))
        if not rows or len(rows) < 2:
            raise HTTPException(status_code=400, detail="File Excel không có dữ liệu để xử lý.")

        raw_headers = [str(c or "").strip().lower() for c in rows[0]]

        sku_idx = -1
        name_idx = -1
        invoice_code_idx = -1
        invoice_name_idx = -1
        ratio_idx = -1
        bpc_idx = -1
        dist_idx = -1
        supplier_idx = -1
        company_code_idx = -1
        manager_codes_idx = -1

        for idx, h in enumerate(raw_headers):
            if any(k in h for k in ["mã sp xuất hóa đơn", "mã sản phẩm xuất hóa đơn", "mã xuất hóa đơn", "mã xuất hđ", "mã sp xuất hđ", "invoice_product_code", "invoice_code"]):
                invoice_code_idx = idx
            elif any(k in h for k in ["mã sp dms", "mã sp npp", "mã sp", "distributor_sku", "sku", "ma_sp", "mã sản phẩm"]):
                sku_idx = idx
            elif any(k in h for k in ["tên sản phẩm xuất hóa đơn", "tên sp xuất hóa đơn", "tên hóa đơn", "invoice_product_name", "invoice_name"]):
                invoice_name_idx = idx
            elif any(k in h for k in ["tên sản phẩm dms", "tên sản phẩm npp", "tên sản phẩm", "tên sp", "distributor_name", "distributor_product_name", "ten_sp"]):
                name_idx = idx
            elif any(k in h for k in ["tỷ lệ quy đổi", "ty le quy doi", "quy đổi", "conversion", "ratio"]):
                ratio_idx = idx
            elif any(k in h for k in ["quy cách", "sl/thùng", "hộp/thùng", "gói/thùng", "boxes_per_carton", "quy cach"]):
                bpc_idx = idx
            elif any(k in h for k in ["nhà phân phối", "distributor", "npp"]):
                dist_idx = idx
            elif any(k in h for k in ["nhà cung cấp", "supplier", "ncc"]):
                supplier_idx = idx
            elif any(k in h for k in ["mã công ty ql", "mã công ty", "company_code", "ma_cty", "mã cty"]):
                company_code_idx = idx
            elif any(k in h for k in ["mã nv quản lý", "mã nhân viên quản lý", "nv quản lý", "nhân viên quản lý", "nhân viên bán hàng", "nvbh", "sales_manager_codes", "manager_codes", "ma_nv_ql", "ma_nv"]):
                manager_codes_idx = idx

        if sku_idx == -1:
            sku_idx = 2 if len(raw_headers) > 2 else 0
        if name_idx == -1:
            name_idx = 3 if len(raw_headers) > 3 else 1

        all_companies = db.scalars(select(Company)).all()
        companies_by_code: dict[str, Company] = {
            c.code.strip().upper(): c for c in all_companies if c.code
        }

        ip_stmt = select(InvoiceProduct)
        if scoped_dist_id is not None:
            ip_stmt = ip_stmt.where(
                (InvoiceProduct.distributor_id == scoped_dist_id)
                | (InvoiceProduct.distributor_id.is_(None))
            )
        invoice_products_by_code: dict[str, InvoiceProduct] = {}
        for ip in db.scalars(ip_stmt).all():
            code_u = ip.code.strip().upper()
            if code_u not in invoice_products_by_code or (scoped_dist_id is not None and ip.distributor_id == scoped_dist_id):
                invoice_products_by_code[code_u] = ip

        dp_stmt = select(DistributorProduct)
        if scoped_dist_id is not None:
            dp_stmt = dp_stmt.where(
                (DistributorProduct.distributor_id == scoped_dist_id)
                | (DistributorProduct.distributor_id.is_(None))
            )
        existing_products: dict[tuple[str, int | None], DistributorProduct] = {
            (p.distributor_sku.strip().upper(), p.company_id): p
            for p in db.scalars(dp_stmt).all()
        }

        added = 0
        updated = 0
        now = datetime.utcnow()

        for row in rows[1:]:
            if not row or all(v is None or str(v).strip() == "" for v in row):
                continue

            sku_val = str(row[sku_idx] or "").strip().upper() if sku_idx < len(row) and row[sku_idx] is not None else ""
            if not sku_val or "BẮT BUỘC" in sku_val or "MÃ SP" in sku_val:
                continue

            name_val = str(row[name_idx] or "").strip() if name_idx < len(row) and row[name_idx] is not None else ""
            if not name_val:
                name_val = f"Sản phẩm {sku_val}"

            invoice_code_val = (
                str(row[invoice_code_idx] or "").strip().upper()
                if invoice_code_idx != -1 and invoice_code_idx < len(row) and row[invoice_code_idx] is not None
                else ""
            )

            invoice_name_val = (
                str(row[invoice_name_idx] or "").strip()
                if invoice_name_idx != -1 and invoice_name_idx < len(row) and row[invoice_name_idx] is not None
                else ""
            )

            matched_ip = invoice_products_by_code.get(invoice_code_val) if invoice_code_val else None
            if matched_ip is not None:
                invoice_code_val = matched_ip.code
                invoice_name_val = matched_ip.name

            conv_num, conv_den = (
                _parse_conversion_ratio(row[ratio_idx])
                if ratio_idx != -1 and ratio_idx < len(row)
                else (1, 1)
            )

            bpc_val: int | None = None
            if bpc_idx != -1 and bpc_idx < len(row) and row[bpc_idx] is not None:
                raw_bpc = str(row[bpc_idx]).strip().replace(",", ".")
                if raw_bpc:
                    try:
                        parsed_bpc = int(float(raw_bpc))
                        if parsed_bpc >= 1:
                            bpc_val = parsed_bpc
                    except ValueError:
                        pass

            dist_val = (
                str(row[dist_idx] or "").strip()
                if dist_idx != -1 and dist_idx < len(row) and row[dist_idx] is not None
                else ""
            )

            supplier_val = (
                str(row[supplier_idx] or "").strip()
                if supplier_idx != -1 and supplier_idx < len(row) and row[supplier_idx] is not None
                else "Vinamilk"
            ) or "Vinamilk"

            company_id = None
            if company_code_idx != -1 and company_code_idx < len(row) and row[company_code_idx] is not None:
                raw_code = str(row[company_code_idx] or "").strip().upper()
                if raw_code and raw_code in companies_by_code:
                    company_id = companies_by_code[raw_code].id

            manager_codes_serialized: str | None = None
            if manager_codes_idx != -1 and manager_codes_idx < len(row) and row[manager_codes_idx] is not None:
                manager_codes_serialized = _serialize_sales_manager_codes(
                    _parse_sales_manager_codes(str(row[manager_codes_idx]))
                )

            upsert_key = (sku_val, company_id)

            if upsert_key in existing_products:
                item = existing_products[upsert_key]
                item.distributor_product_name = name_val
                if invoice_code_idx != -1:
                    item.invoice_product_id = matched_ip.id if matched_ip else None
                    item.invoice_product_code = invoice_code_val or None
                if invoice_name_idx != -1 or matched_ip is not None:
                    item.invoice_product_name = invoice_name_val or None
                if ratio_idx != -1:
                    item.conversion_num = conv_num
                    item.conversion_den = conv_den
                if bpc_val is not None:
                    item.boxes_per_carton = bpc_val
                    _sync_dms_spec_to_products(db, item)
                if dist_val:
                    item.distributor_name = dist_val
                if manager_codes_idx != -1:
                    item.sales_manager_codes = manager_codes_serialized
                item.supplier = supplier_val
                item.company_id = company_id
                item.updated_at = now
                updated += 1
            else:
                new_item = DistributorProduct(
                    distributor_id=scoped_dist_id,
                    distributor_name=dist_val,
                    distributor_sku=sku_val,
                    distributor_product_name=name_val,
                    invoice_product_id=matched_ip.id if matched_ip else None,
                    invoice_product_code=invoice_code_val or None,
                    invoice_product_name=invoice_name_val or None,
                    conversion_num=conv_num,
                    conversion_den=conv_den,
                    boxes_per_carton=bpc_val or 1,
                    supplier=supplier_val,
                    unit="HOP",
                    sales_manager_codes=manager_codes_serialized,
                    company_id=company_id,
                    status="active",
                    created_at=now,
                    updated_at=now,
                )
                db.add(new_item)
                db.flush()
                if bpc_val and bpc_val > 1:
                    _sync_dms_spec_to_products(db, new_item)
                existing_products[upsert_key] = new_item
                added += 1

        db.commit()
        return {
            "success": True,
            "message": f"Tải lên thành công: Đã thêm mới {added} mã và cập nhật {updated} mã sản phẩm DMS.",
            "added": added,
            "updated": updated,
            "total_processed": added + updated,
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Lỗi khi đọc file Excel: {str(e)}")

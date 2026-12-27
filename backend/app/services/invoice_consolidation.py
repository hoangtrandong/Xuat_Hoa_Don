from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from typing import Any
import zipfile

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload
import xlrd
from xlutils.copy import copy as xl_copy

from app.models.customer import Company, Customer, CustomerCompany
from app.models.multi_tenant_invoice import (
    Distributor,
    IssuedInvoice,
    ManualInvoiceRequest,
    ManualInvoiceRequestItem,
)
from app.models.product import (
    CqtProductMapping,
    DistributorProduct,
    DmsNonInvoiceProduct,
    InvoiceProduct,
    Product,
    ProductCompany,
)
from app.models.vinamilk import VinamilkOrderSnapshot
from app.services.vinamilk_customer_code import is_vinamilk_supplier, normalize_vinamilk_customer_code

VIETTEL_TEMPLATE_PATH = (
    Path(__file__).resolve().parents[1] / "templates" / "viettel_sinvoice_template.xls"
)

SUPPORTED_PROVIDERS = {
    "VIETTEL": {
        "code": "VIETTEL",
        "name": "Viettel S-Invoice (Mẫu C26TTD .xls)",
        "ext": "xls",
        "media_type": "application/vnd.ms-excel",
    },
    "MISA": {
        "code": "MISA",
        "name": "MISA meInvoice (Mẫu nhập khẩu .xlsx)",
        "ext": "xlsx",
        "media_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    },
    "VNPT": {
        "code": "VNPT",
        "name": "VNPT Invoice (Mẫu nhập khẩu .xlsx)",
        "ext": "xlsx",
        "media_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    },
    "EASYINVOICE": {
        "code": "EASYINVOICE",
        "name": "EasyInvoice (Mẫu nhập khẩu .xlsx)",
        "ext": "xlsx",
        "media_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    },
}


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        return default


def _clean_identifier(value: str | None) -> str:
    if not value:
        return ""
    return "".join(ch for ch in str(value).strip() if ch.isalnum() or ch == "-").upper()


def resolve_invoice_item_presentation(
    *,
    prod: Product | None,
    comp: Company | None,
    link: ProductCompany | None,
    raw_code: str,
    raw_name: str,
    raw_unit: str,
    distributor_invoice_code: str | None = None,
    distributor_invoice_name: str | None = None,
) -> dict[str, Any]:
    """Phân giải Mã hàng, Tên hàng, ĐVT xuất hóa đơn và Tỷ lệ quy đổi quy cách.

    Thứ tự ưu tiên:
    1. Ghi đè riêng trên ProductCompany (mã/tên/ĐVT xuất HĐ & tỷ lệ conversion_num/conversion_den).
    2. Chính sách của Công ty quản lý (Company.invoice_item_mode):
       - INTERNAL : ưu tiên Mã nội bộ (npp_code), Tên nội bộ (internal_name), ĐVT nội bộ (internal_unit).
       - TAX_INPUT: ưu tiên Mã & Tên đầu vào CQT (sku, name, unit).
    """
    warning: str | None = None
    mode = (comp.invoice_item_mode or "TAX_INPUT").upper() if comp else "TAX_INPUT"

    base_code = prod.sku if prod else raw_code
    base_name = prod.name if prod else (raw_name or "Hàng hóa chưa đăng ký")
    base_unit = (prod.unit.name if (prod and prod.unit) else None) or raw_unit or "THUNG"

    if prod is not None and mode == "INTERNAL":
        internal_code = (
            (link.npp_code or "").strip() if (link is not None and (link.npp_code or "").strip()) else (prod._npp_code or "").strip()
        )
        if internal_code:
            resolved_code = internal_code
        else:
            resolved_code = base_code
            warning = (
                f"Công ty {comp.code if comp else ''} xuất theo Mã nội bộ nhưng SKU {prod.sku} chưa gán Mã nội bộ (tạm dùng mã đầu vào)."
            )
        resolved_name = (prod.internal_name or "").strip() or base_name
        resolved_unit = (prod.internal_unit or "").strip() or base_unit
    else:
        resolved_code = base_code
        resolved_name = base_name
        resolved_unit = base_unit

    conv_num = 1
    conv_den = 1
    if link is not None:
        if (link.company_product_code or "").strip():
            resolved_code = link.company_product_code.strip()
        if (link.invoice_name_override or "").strip():
            resolved_name = link.invoice_name_override.strip()
        if (link.invoice_unit_name or "").strip():
            resolved_unit = link.invoice_unit_name.strip()

    manual_invoice_code = (distributor_invoice_code or "").strip().upper()
    if manual_invoice_code:
        resolved_code = manual_invoice_code

    manual_invoice_name = (distributor_invoice_name or "").strip()
    if manual_invoice_name:
        resolved_name = manual_invoice_name

    return {
        "product_code": resolved_code,
        "product_name": resolved_name,
        "unit_name": resolved_unit,
        "source_unit": base_unit,
        "conversion_num": conv_num,
        "conversion_den": conv_den,
        "conversion_ratio": None,
        "is_converted": False,
        "naming_mode": mode,
        "warning": warning,
    }


def resolve_retail_m_invoice_config(
    db: Session,
    distributor_id: int | None,
    provider: str | None = None,
) -> Any | None:
    """Tìm cấu hình Hóa đơn điện tử dành riêng cho Mẫu bán lẻ Mẫu M (KH thiếu thông tin).

    Quy tắc nhận diện (ưu tiên theo thứ tự):
    1. `form_layout_config.is_retail_m_template == True`
    2. Ký hiệu hóa đơn (`invoice_series`) mang ký tự loại Mẫu M (TT78: VD `1C26MAA`, `C26MAA`, `K26M...`)
    3. Tên cấu hình (`config_name`) có chứa "MẪU M" / "MAU M"
    """
    import re
    from app.models.multi_tenant_invoice import DistributorInvoiceConfig

    stmt = select(DistributorInvoiceConfig).where(DistributorInvoiceConfig.status == "active")
    if distributor_id is not None:
        stmt = stmt.where(DistributorInvoiceConfig.distributor_id == distributor_id)
    configs = list(db.scalars(stmt.order_by(DistributorInvoiceConfig.id.asc())).all())
    if not configs:
        return None

    prov_upper = (provider or "").strip().upper()
    retail_m_series_re = re.compile(r"^[1-6]?[CK]\d{2}M", re.IGNORECASE)

    def _is_retail_m(cfg: DistributorInvoiceConfig) -> tuple[bool, int]:
        layout = cfg.form_layout_config if isinstance(cfg.form_layout_config, dict) else {}
        if layout.get("is_retail_m_template") is True:
            return True, 1
        series = (cfg.invoice_series or "").strip()
        if series and retail_m_series_re.match(series):
            return True, 2
        name_upper = (cfg.config_name or "").strip().upper()
        if "MẪU M" in name_upper or "MAU M" in name_upper:
            return True, 3
        return False, 99

    candidates: list[tuple[int, int, DistributorInvoiceConfig]] = []
    for cfg in configs:
        matched, prio = _is_retail_m(cfg)
        if not matched:
            continue
        prov_rank = 0 if (prov_upper and (cfg.provider or "").strip().upper() == prov_upper) else 1
        candidates.append((prov_rank, prio, cfg))

    if not candidates:
        return None
    candidates.sort(key=lambda x: (x[0], x[1], x[2].id))
    return candidates[0][2]


def consolidate_dms_orders_for_invoicing(
    db: Session,
    *,
    from_date: date,
    to_date: date,
    date_field: str = "order_created_date",
    distributor_id: int | None = None,
    company_id: int | None = None,
    supplier_code: str | None = None,
    default_vat_rate: float = 8.0,
    exclude_invoiced: bool = True,
    only_delivered: bool | None = None,
    allow_missing_tax_as_retail: bool = False,
    exclude_shortage_items: bool = False,
) -> dict[str, Any]:
    """Tổng hợp & gom đơn hàng DMS theo ngày thành các nhóm hóa đơn dự kiến.

    Quy tắc gom:
    - Cùng Công ty quản lý (`company_id`) VÀ chung MST (ưu tiên 1) hoặc chung CCCD (ưu tiên 2)
      -> gom thành 1 hóa đơn hợp nhất, cộng gộp dòng hàng theo mã SKU CQT.
    - Kiểm tra điều kiện bắt buộc (Pre-flight Validation):
      + Khách hàng phải đã đăng ký trong danh mục `customers`
      + Khách hàng phải có MST hoặc CCCD
      + Khách hàng phải đã gán Công ty quản lý (`company_id`)
      + Sản phẩm trên đơn phải đã đăng ký trong danh mục `products`
      Nếu thiếu bất kỳ thông tin nào -> đánh dấu `is_valid = False` kèm danh sách cảnh báo cụ thể
      và không cho phép xuất file cho đến khi đăng ký đầy đủ.
    """
    target_dist_code: str | None = None
    allocation_mode = "BY_CUSTOMER"
    invoice_source_mode = "DMS_ORDER"
    if distributor_id is not None:
        dist_obj = db.get(Distributor, distributor_id)
        if dist_obj:
            target_dist_code = (dist_obj.code or "").strip().upper()
            allocation_mode = (dist_obj.company_allocation_mode or "BY_CUSTOMER").upper()
            raw_src_mode = (getattr(dist_obj, "invoice_source_mode", None) or "DMS_ORDER").strip().upper()
            invoice_source_mode = "ACTUAL_DELIVERY" if raw_src_mode == "ACTUAL_DELIVERY" else "DMS_ORDER"

    apply_delivered_filter = (
        only_delivered if only_delivered is not None else (invoice_source_mode == "ACTUAL_DELIVERY")
    )

    # 1. Truy vấn đơn hàng DMS trong khoảng ngày đã chọn
    date_expr = (
        func.coalesce(
            VinamilkOrderSnapshot.delivery_date,
            VinamilkOrderSnapshot.order_created_date,
            VinamilkOrderSnapshot.synced_from,
        )
        if date_field == "delivery_date"
        else func.coalesce(
            VinamilkOrderSnapshot.order_created_date,
            VinamilkOrderSnapshot.synced_from,
        )
    )

    stmt = (
        select(VinamilkOrderSnapshot)
        .where(
            VinamilkOrderSnapshot.order_number.is_not(None),
            VinamilkOrderSnapshot.product_code.is_not(None),
            or_(VinamilkOrderSnapshot.status.is_(None), VinamilkOrderSnapshot.status != "Đơn Âm_Dương"),
            or_(
                VinamilkOrderSnapshot.processing_status.is_(None),
                VinamilkOrderSnapshot.processing_status != "Đơn Âm_Dương",
            ),
            date_expr >= from_date,
            date_expr <= to_date,
        )
        .order_by(VinamilkOrderSnapshot.order_number.asc(), VinamilkOrderSnapshot.id.asc())
    )
    if target_dist_code:
        stmt = stmt.where(
            func.upper(func.trim(VinamilkOrderSnapshot.distributor_code)) == target_dist_code
        )
    snapshots = list(db.scalars(stmt).all())

    # Lọc bỏ các dòng Đơn Âm_Dương (chỉ dùng theo dõi sổ NVBH, tuyệt đối không gom lên HĐĐT)
    # và lọc bỏ các đơn giao bù / đánh bù đã gắn cờ _exclude_from_einvoice (chống xuất trùng HĐĐT theo NĐ 123)
    if snapshots:
        snapshots = [
            s
            for s in snapshots
            if not (
                (s.customer_code or "").strip().upper().startswith("AMDUONG-")
                or (isinstance(s.raw_payload, dict) and s.raw_payload.get("_is_variance_order"))
                or (isinstance(s.raw_payload, dict) and s.raw_payload.get("_exclude_from_einvoice") is True)
                or (
                    not apply_delivered_filter
                    and isinstance(s.raw_payload, dict)
                    and s.raw_payload.get("_exclude_from_einvoice_in_dms_mode")
                )
            )
        ]

    # Loại bỏ các đơn đã bị hủy, đơn gốc đã bị tách/gộp/thay thế/trả dương đánh bù (SPLIT, MERGE, PARTIAL_RETURN, RETURN_POSITIVE)
    # và đơn DMS đánh lại đã khớp bù với các đơn con đã giao (RECONCILE_REPLACED) để chống xuất trùng HĐĐT.
    partial_return_new_orders_upper: set[str] = set()
    if snapshots:
        from app.models.vinamilk import VinamilkOrderReplacement

        excluded_by_replacement: set[str] = set()
        for rep in db.scalars(select(VinamilkOrderReplacement)).all():
            rtype = (getattr(rep, "replacement_type", None) or "MANUAL").strip().upper()
            if rtype in ("SPLIT", "MERGE", "PARTIAL_RETURN", "RETURN_POSITIVE"):
                for old_part in (rep.replaced_order_number or "").split(","):
                    if old_part.strip():
                        excluded_by_replacement.add(old_part.strip().upper())
                if rtype == "PARTIAL_RETURN" and rep.new_order_number:
                    # Đơn mới thay thế giao 1 phần đã giao thực tế (hàng xuất theo đơn cũ) -> đủ điều kiện xuất HĐĐT
                    partial_return_new_orders_upper.add(rep.new_order_number.strip().upper())
            elif rtype == "RECONCILE_REPLACED" and rep.new_order_number:
                excluded_by_replacement.add(rep.new_order_number.strip().upper())

        def _is_cancelled_snap(snap: VinamilkOrderSnapshot) -> bool:
            s_low = f"{snap.status or ''} {snap.processing_status or ''}".lower()
            return "hủy" in s_low or "huy" in s_low or "cancel" in s_low

        snapshots = [
            s
            for s in snapshots
            if not _is_cancelled_snap(s)
            and (s.order_number or "").strip().upper() not in excluded_by_replacement
        ]

    # Nếu chế độ xuất HĐ theo giao hàng thực tế (ACTUAL_DELIVERY) hoặc người dùng bật lọc only_delivered:
    # Chỉ giữ các đơn DMS ĐÃ GIAO HÀNG THÀNH CÔNG (DELIVERED trên DO hoặc DeliveryRequestOrder)
    # và tự động loại bỏ các DO ở trạng thái OFFSET (Bù Dương kho) để không xuất HĐĐT lần 2.
    if apply_delivered_filter and snapshots:
        from app.models.inventory import (
            DeliveryOrder,
            DeliveryOrderSource,
            DeliveryRequest,
            DeliveryRequestOrder,
        )

        cand_orders_upper = {
            (s.order_number or "").strip().upper()
            for s in snapshots
            if (s.order_number or "").strip()
        }
        delivered_orders_upper: set[str] = set()
        if cand_orders_upper:
            do_rows = db.execute(
                select(
                    DeliveryOrderSource.order_number,
                    DeliveryOrder.status,
                    DeliveryOrder.variance_type,
                )
                .join(DeliveryOrder, DeliveryOrder.id == DeliveryOrderSource.delivery_order_id)
                .where(
                    func.upper(DeliveryOrderSource.order_number).in_(list(cand_orders_upper)),
                    DeliveryOrder.status == "DELIVERED",
                )
            ).all()
            for o_num, do_st, do_vt in do_rows:
                if (do_vt or "NORMAL") == "POSITIVE_OFFSET" or (do_st or "") == "OFFSET":
                    continue
                if o_num:
                    delivered_orders_upper.add(o_num.strip().upper())

            # Cũng hỗ trợ các đơn đã giao thành công qua Phiếu xuất kho (DeliveryRequestOrder)
            dro_nums = db.scalars(
                select(DeliveryRequestOrder.order_number)
                .join(DeliveryRequest, DeliveryRequest.id == DeliveryRequestOrder.delivery_request_id)
                .where(
                    func.upper(func.trim(DeliveryRequestOrder.order_number)).in_(list(cand_orders_upper)),
                    DeliveryRequest.status == "COMPLETED",
                    DeliveryRequestOrder.delivery_status == "DELIVERED",
                )
            ).all()
            for o_num in dro_nums:
                if o_num:
                    delivered_orders_upper.add(o_num.strip().upper())

        # Đơn mới thay thế giao 1 phần (PARTIAL_RETURN) đã giao thực tế bằng hàng xuất từ đơn cũ
        delivered_orders_upper |= partial_return_new_orders_upper

        snapshots = [
            s
            for s in snapshots
            if (s.order_number or "").strip().upper() in delivered_orders_upper
            or (s.sync_source or "").strip().upper() == "RETURN_COMPENSATION"
        ]

    # Lọc bỏ các đơn đồng bộ từ nguồn NCC đã bị xóa cấu hình khỏi NPP (VD: NCC:NAZZY sau khi xóa Nazzy)
    from app.models.multi_tenant_invoice import DistributorSupplierConfig

    cfg_stmt = select(DistributorSupplierConfig.supplier_code)
    if distributor_id is not None:
        cfg_stmt = cfg_stmt.where(DistributorSupplierConfig.distributor_id == distributor_id)
    configured_supplier_codes = {
        (code or "").strip().upper()
        for code in db.scalars(cfg_stmt).all()
        if (code or "").strip()
    }
    if snapshots:
        non_external_sources = {"", "VINAMILK", "TỰ TẠO", "TÁCH/GỘP", "RETURN_COMPENSATION"}
        filtered_snaps: list[VinamilkOrderSnapshot] = []
        for snap in snapshots:
            ps = (snap.processing_status or "").strip().upper()
            payload = snap.raw_payload if isinstance(snap.raw_payload, dict) else {}
            payload_src = str(
                payload.get("Nguồn đồng bộ") or payload.get("_sync_source") or ""
            ).strip().upper()
            sup = ps.split(":", 1)[1].strip() if ps.startswith("NCC:") else ""
            effective_sup = sup or payload_src
            if (
                effective_sup
                and effective_sup not in non_external_sources
                and effective_sup not in configured_supplier_codes
            ):
                continue
            filtered_snaps.append(snap)
        snapshots = filtered_snaps

    # 2. Lấy danh sách số đơn đã xuất hóa đơn & trạng thái xuất HĐ (bao gồm cả Đã xuất & Đã hủy do thiếu tồn thuế)
    invoiced_orders: set[str] = set()
    # Map (company_id_or_0, order_number) -> metadata trạng thái xuất HĐ mới nhất
    order_export_meta_by_comp: dict[tuple[int, str], dict[str, Any]] = {}
    order_export_meta_any: dict[str, dict[str, Any]] = {}

    status_stmt = (
        select(IssuedInvoice)
        .where(
            or_(
                IssuedInvoice.status != "CANCELLED",
                IssuedInvoice.provider_status == "CANCELLED_TAX_STOCK",
            )
        )
        .order_by(IssuedInvoice.id.desc())
    )
    if distributor_id is not None:
        status_stmt = status_stmt.where(IssuedInvoice.distributor_id == distributor_id)

    for inv in db.scalars(status_stmt).all():
        src_nums = inv.source_order_numbers
        if not isinstance(src_nums, list):
            continue
        is_exported = (inv.status or "").upper() != "CANCELLED"
        is_cancelled_tax = (
            (inv.status or "").upper() == "CANCELLED"
            and (inv.provider_status or "").upper() == "CANCELLED_TAX_STOCK"
        )
        if not (is_exported or is_cancelled_tax):
            continue

        meta = {
            "export_status": "EXPORTED" if is_exported else "CANCELLED_TAX_STOCK",
            "export_invoice_id": inv.id,
            "export_invoice_number": inv.invoice_number,
            "export_provider": inv.provider,
            "export_provider_status": inv.provider_status,
            "export_cancel_reason": (inv.provider_error or inv.note) if is_cancelled_tax else None,
            "exported_at": (inv.issued_at or inv.created_at).isoformat()
            if (inv.issued_at or inv.created_at)
            else None,
        }
        comp_key_id = int(inv.seller_company_id or 0)
        for num in src_nums:
            if not num:
                continue
            ord_str = str(num).strip()
            if is_exported and exclude_invoiced:
                invoiced_orders.add(ord_str)
            # Ưu tiên giữ trạng thái EXPORTED nếu có cả bản ghi cũ CANCELLED_TAX_STOCK
            existing_comp = order_export_meta_by_comp.get((comp_key_id, ord_str))
            if existing_comp is None or (
                existing_comp["export_status"] != "EXPORTED" and is_exported
            ):
                order_export_meta_by_comp[(comp_key_id, ord_str)] = meta
            existing_any = order_export_meta_any.get(ord_str)
            if existing_any is None or (
                existing_any["export_status"] != "EXPORTED" and is_exported
            ):
                order_export_meta_any[ord_str] = meta

    # 3. Nạp danh mục Khách hàng (kèm Công ty quản lý N-N & Địa chỉ) và Sản phẩm (zero N+1)
    cust_stmt = select(Customer).options(
        selectinload(Customer.company),
        selectinload(Customer.company_links).selectinload(CustomerCompany.company),
        selectinload(Customer.addresses),
        selectinload(Customer.store),
    )
    if distributor_id is not None:
        cust_stmt = cust_stmt.where(Customer.distributor_id == distributor_id)
    customer_map: dict[str, Customer] = {}
    for c in db.scalars(cust_stmt).all():
        key = (c.code or "").strip().upper()
        if not key:
            continue
        # Ưu tiên bản ghi khớp chính xác distributor_id
        if key not in customer_map or (
            distributor_id is not None and c.distributor_id == distributor_id
        ):
            customer_map[key] = c

    prod_map: dict[str, Product] = {}
    prod_stmt = select(Product).options(
        selectinload(Product.unit),
        selectinload(Product.invoice_product),
    )
    if distributor_id is not None:
        scoped_prod_ids_subq = (
            select(ProductCompany.product_id)
            .join(Company, ProductCompany.company_id == Company.id)
            .where(Company.distributor_id == distributor_id)
        )
        scoped_ip_ids_subq = select(InvoiceProduct.id).where(
            InvoiceProduct.distributor_id == distributor_id
        )
        prod_stmt = prod_stmt.where(
            or_(
                Product.id.in_(scoped_prod_ids_subq),
                Product.invoice_product_id.in_(scoped_ip_ids_subq),
            )
        )
    all_products = db.scalars(prod_stmt).all()
    for p in all_products:
        if p.sku:
            prod_map[p.sku.strip().upper()] = p
        if p._npp_code:
            prod_map[p._npp_code.strip().upper()] = p

    # Nạp Danh mục Sản phẩm Xuất Hóa Đơn chuẩn (Single Source of Truth theo NPP, kèm Công ty QL mặc định)
    ip_stmt = select(InvoiceProduct).options(selectinload(InvoiceProduct.default_company))
    if distributor_id is not None:
        ip_stmt = ip_stmt.where(InvoiceProduct.distributor_id == distributor_id)
    invoice_product_by_code: dict[str, InvoiceProduct] = {}
    for ip in db.scalars(ip_stmt).all():
        code_u = (ip.code or "").strip().upper()
        if not code_u:
            continue
        if code_u not in invoice_product_by_code or (
            distributor_id is not None and ip.distributor_id == distributor_id
        ):
            invoice_product_by_code[code_u] = ip

    # Nạp Danh sách Mã SP DMS kèm liên kết SP xuất hóa đơn, Công ty QL & tỷ lệ quy đổi
    dms_product_map: dict[tuple[str, int | None], DistributorProduct] = {}
    distributor_invoice_profile_map: dict[tuple[str, int | None], tuple[str, str]] = {}
    dp_stmt = select(DistributorProduct).options(
        selectinload(DistributorProduct.invoice_product).selectinload(InvoiceProduct.default_company),
        selectinload(DistributorProduct.company),
    )
    if distributor_id is not None:
        dp_stmt = dp_stmt.where(DistributorProduct.distributor_id == distributor_id)
    distributor_products = list(db.scalars(dp_stmt).all())
    # Ưu tiên bản ghi khớp chính xác distributor_id hơn bản ghi legacy (distributor_id=None)
    distributor_products.sort(key=lambda dp: 0 if dp.distributor_id is None else 1)
    for distributor_product in distributor_products:
        sku = (distributor_product.distributor_sku or "").strip().upper()
        invoice_code = (
            distributor_product.invoice_product.code
            if distributor_product.invoice_product
            else (distributor_product.invoice_product_code or "")
        ).strip().upper()
        invoice_name = (
            distributor_product.invoice_product.name
            if distributor_product.invoice_product
            else (distributor_product.invoice_product_name or "")
        ).strip()
        if sku:
            key = (sku, distributor_product.company_id)
            dms_product_map[key] = distributor_product
            distributor_invoice_profile_map[key] = (invoice_code, invoice_name)
            if distributor_product.company_id is not None and (sku, None) not in dms_product_map:
                dms_product_map[(sku, None)] = distributor_product
            if distributor_product.company_id is not None and (sku, None) not in distributor_invoice_profile_map:
                distributor_invoice_profile_map[(sku, None)] = (invoice_code, invoice_name)

    # Nạp sẵn bảng CqtProductMapping (Phase 3) để phân giải Công ty QL & Sản phẩm XHĐ không phụ thuộc bảng products cũ
    cqt_map_stmt = (
        select(CqtProductMapping)
        .options(
            selectinload(CqtProductMapping.company),
            selectinload(CqtProductMapping.invoice_product).selectinload(InvoiceProduct.default_company),
        )
        .order_by(CqtProductMapping.is_primary.desc(), CqtProductMapping.last_purchased_at.desc().nullslast())
    )
    if distributor_id is not None:
        cqt_map_stmt = cqt_map_stmt.where(CqtProductMapping.distributor_id == distributor_id)
    cqt_map_rows = db.scalars(cqt_map_stmt).all()
    cqt_primary_company_by_sku: dict[str, Company] = {}
    cqt_ip_by_sku: dict[str, InvoiceProduct] = {}
    for cm in cqt_map_rows:
        sku_u = (cm.cqt_sku or "").strip().upper()
        if not sku_u:
            continue
        if cm.company is not None and sku_u not in cqt_primary_company_by_sku:
            if distributor_id is None or cm.company.distributor_id == distributor_id:
                cqt_primary_company_by_sku[sku_u] = cm.company
        if cm.invoice_product is not None and sku_u not in cqt_ip_by_sku:
            cqt_ip_by_sku[sku_u] = cm.invoice_product

    # Nạp sẵn bảng ProductCompany (fallback legacy) để phân giải Công ty quản lý & Quy đổi quy cách (zero N+1)
    pc_stmt = (
        select(ProductCompany)
        .options(
            selectinload(ProductCompany.company),
            selectinload(ProductCompany.invoice_product),
        )
        .order_by(ProductCompany.is_primary.desc(), ProductCompany.last_purchased_at.desc().nullslast())
    )
    if distributor_id is not None:
        pc_stmt = pc_stmt.join(Company, ProductCompany.company_id == Company.id).where(
            Company.distributor_id == distributor_id
        )
    pc_links = db.scalars(pc_stmt).all()
    prod_company_map: dict[tuple[int, int], ProductCompany] = {}
    prod_primary_company: dict[int, Company] = {}
    prod_by_id = {p.id: p for p in all_products}
    for link in pc_links:
        prod_company_map[(link.product_id, link.company_id)] = link
        if link.npp_code and link.product_id in prod_by_id:
            prod_map.setdefault(link.npp_code.strip().upper(), prod_by_id[link.product_id])
        if link.company is not None and link.product_id not in prod_primary_company:
            if distributor_id is None or link.company.distributor_id == distributor_id:
                prod_primary_company[link.product_id] = link.company

    # Nạp danh sách Sản phẩm DMS không xuất hóa đơn (chỉ áp dụng bản ghi đang active)
    non_inv_stmt = select(DmsNonInvoiceProduct.product_code).where(
        DmsNonInvoiceProduct.status == "active"
    )
    if distributor_id is not None:
        non_inv_stmt = non_inv_stmt.where(DmsNonInvoiceProduct.distributor_id == distributor_id)
    excluded_dms_codes: set[str] = {
        (code or "").strip().upper()
        for code in db.scalars(non_inv_stmt).all()
        if (code or "").strip()
    }
    excluded_non_invoice_lines = 0
    # Bộ đếm đối soát DMS <-> HĐĐT
    rec_dms_orders: set[str] = set()
    rec_dms_sale_qty = 0.0
    rec_dms_promo_qty = 0.0
    rec_dms_before_tax = 0.0

    rec_excl_invoiced_orders: set[str] = set()
    rec_excl_invoiced_lines = 0
    rec_excl_invoiced_sale_qty = 0.0
    rec_excl_invoiced_promo_qty = 0.0
    rec_excl_invoiced_amount = 0.0

    rec_excl_non_inv_orders: set[str] = set()
    rec_excl_non_inv_sale_qty = 0.0
    rec_excl_non_inv_promo_qty = 0.0
    rec_excl_non_inv_amount = 0.0
    rec_excl_non_inv_details: list[dict[str, Any]] = []

    rec_excl_other_comp_orders: set[str] = set()
    rec_excl_other_comp_lines = 0
    rec_excl_other_comp_sale_qty = 0.0
    rec_excl_other_comp_promo_qty = 0.0
    rec_excl_other_comp_amount = 0.0

    def _compute_line_net_amount(raw_dict: dict[str, Any], q: float, pr: float, dc: float) -> float:
        net_field = _to_float(raw_dict.get("Thành tiền"), 0.0)
        gross_field = _to_float(
            raw_dict.get("Giá trị") or raw_dict.get("amount") or raw_dict.get("totalValue"),
            0.0,
        )
        if net_field > 0:
            # "Thành tiền" do connector lưu đã là số sau khi trừ "Số tiền CK" -> tránh trừ chiết khấu 2 lần
            if dc > 0 and gross_field > 0 and abs((gross_field - dc) - net_field) <= 2.0:
                return round(net_field, 2)
            if dc > 0 and gross_field <= 0 and q > 0 and pr > 0 and abs((q * pr - dc) - net_field) <= 2.0:
                return round(net_field, 2)
            if dc > 0 and gross_field > 0 and abs(gross_field - net_field) <= 2.0:
                return max(0.0, round(gross_field - dc, 2))
            return round(net_field, 2)
        line_amt = gross_field if gross_field > 0 else round(q * pr, 2)
        return max(0.0, round(line_amt - dc, 2))

    def _extract_line_metrics(raw_dict: dict[str, Any]) -> tuple[float, float, float]:
        q = _to_float(raw_dict.get("Số lượng") or raw_dict.get("quantity"), 0.0)
        pq = _to_float(raw_dict.get("Số lượng KM") or raw_dict.get("promotionQuantity"), 0.0)
        pr = _to_float(raw_dict.get("Giá bán") or raw_dict.get("unitPrice") or raw_dict.get("price"), 0.0)
        rv = _to_float(
            raw_dict.get("Thành tiền") or raw_dict.get("Giá trị") or raw_dict.get("amount") or raw_dict.get("totalValue"),
            0.0,
        )
        dc = _to_float(raw_dict.get("Số tiền CK") or raw_dict.get("discountAmount"), 0.0)
        amt = 0.0
        if q > 0 or rv > 0:
            amt = _compute_line_net_amount(raw_dict, q, pr, dc)
        return q, pq, amt

    def _is_vat_inclusive_supplier(supplier_code_upper: str) -> bool:
        """Các NCC có giá bán/thành tiền trên DMS đã bao gồm VAT (Vinamilk & Gấu Đỏ / AsiaFoods)."""
        return (
            supplier_code_upper in ("GAUDO", "GAU_DO", "ASIAFOODS")
            or is_vinamilk_supplier(supplier_code_upper)
        )

    def _convert_amount_to_before_tax(
        amount: float,
        supplier_code_upper: str,
        sku_vat_val: float | None,
    ) -> float:
        """Quy đổi thành tiền về trước thuế cho các NCC có giá DMS đã bao gồm VAT (Vinamilk, Gấu Đỏ / AsiaFoods)."""
        if amount == 0.0 or not _is_vat_inclusive_supplier(supplier_code_upper):
            return amount
        is_exempt = sku_vat_val is not None and float(sku_vat_val) < 0
        vat_r = 0.0 if is_exempt else (float(sku_vat_val) if sku_vat_val is not None else float(default_vat_rate))
        if vat_r > 0:
            return round(amount / (1.0 + vat_r / 100.0), 2)
        return amount

    # 4. Gom nhóm theo (company_id, identity_type, identity_value)
    groups_acc: dict[str, dict[str, Any]] = {}
    companies_seen: dict[int, dict[str, Any]] = {}

    for snap in snapshots:
        order_num = (snap.order_number or "").strip()
        if not order_num:
            continue

        raw = snap.raw_payload if isinstance(snap.raw_payload, dict) else {}
        ps_raw = (snap.processing_status or "").strip().upper()
        ps_sup = ps_raw.split(":", 1)[1].strip() if ps_raw.startswith("NCC:") else ""
        sup_code = str(
            snap.sync_source
            or raw.get("Nguồn đồng bộ")
            or ps_sup
            or raw.get("Nhà cung cấp")
            or "VINAMILK"
        ).strip().upper()
        sup_name = str(raw.get("Nhà cung cấp") or "").strip().upper()
        sup = sup_code
        if supplier_code:
            target_sup = supplier_code.strip().upper()
            if sup_code != target_sup and sup_name != target_sup:
                continue

        snap_dist_code = (snap.distributor_code or "").strip().upper()
        row_dist_code = snap_dist_code or str(raw.get("Mã NPP") or "").strip().upper()
        if target_dist_code and row_dist_code != target_dist_code:
            continue

        m_qty, m_promo_qty, m_net_amt = _extract_line_metrics(raw)
        raw_prod_code_pre = (snap.product_code or "").strip().upper()
        pre_prod_for_vat = prod_map.get(raw_prod_code_pre)
        pre_npp_sku_for_vat = (
            ((pre_prod_for_vat._npp_code or pre_prod_for_vat.sku) if pre_prod_for_vat else raw_prod_code_pre)
            .strip()
            .upper()
        )
        pre_dp_for_vat = (
            dms_product_map.get((raw_prod_code_pre, company_id))
            or dms_product_map.get((raw_prod_code_pre, None))
            or dms_product_map.get((pre_npp_sku_for_vat, None))
        )
        pre_ip_for_vat: InvoiceProduct | None = None
        if pre_dp_for_vat is not None:
            if pre_dp_for_vat.invoice_product is not None:
                pre_ip_for_vat = pre_dp_for_vat.invoice_product
            elif (pre_dp_for_vat.invoice_product_code or "").strip():
                pre_ip_for_vat = invoice_product_by_code.get(pre_dp_for_vat.invoice_product_code.strip().upper())
        if pre_ip_for_vat is None and pre_prod_for_vat is not None and pre_prod_for_vat.invoice_product is not None:
            pre_ip_for_vat = pre_prod_for_vat.invoice_product
        est_sku_vat = (
            pre_ip_for_vat.vat_rate
            if (pre_ip_for_vat is not None and pre_ip_for_vat.vat_rate is not None)
            else (pre_prod_for_vat.vat_rate if (pre_prod_for_vat is not None and pre_prod_for_vat.vat_rate is not None) else None)
        )
        m_net_amt_before_tax = _convert_amount_to_before_tax(m_net_amt, sup_code, est_sku_vat)

        rec_dms_orders.add(order_num)
        rec_dms_sale_qty += m_qty
        rec_dms_promo_qty += m_promo_qty
        rec_dms_before_tax += m_net_amt_before_tax

        if exclude_invoiced and order_num in invoiced_orders:
            rec_excl_invoiced_orders.add(order_num)
            rec_excl_invoiced_lines += 1
            rec_excl_invoiced_sale_qty += m_qty
            rec_excl_invoiced_promo_qty += m_promo_qty
            rec_excl_invoiced_amount += m_net_amt_before_tax
            continue

        cust_code_raw = (snap.customer_code or "").strip()
        is_vnm = is_vinamilk_supplier(sup)
        cust_code_normalized = normalize_vinamilk_customer_code(cust_code_raw, sup) if cust_code_raw else ""
        cust_code_key = cust_code_raw.upper()
        cust_code_norm_key = cust_code_normalized.upper()

        # Với Vinamilk: LUÔN ưu tiên tra bản ghi mã 3 ký tự cuối (VD: MG200310CR -> 0CR) trước
        # để không bị dính vào bản ghi mã dài cũ thiếu MST/CCCD.
        customer: Customer | None = None
        if is_vnm and cust_code_norm_key:
            customer = customer_map.get(cust_code_norm_key)
        if customer is None and cust_code_key:
            customer = customer_map.get(cust_code_key)
        if customer is None and cust_code_norm_key and cust_code_norm_key != cust_code_key:
            customer = customer_map.get(cust_code_norm_key)
        # Nếu tìm thấy bản ghi mã dài nhưng thiếu MST & CCCD, thử kiểm tra bản ghi 3 ký tự cuối xem có đủ thông tin hơn không
        if (
            customer is not None
            and len(cust_code_key) > 3
            and cust_code_norm_key
            and cust_code_norm_key != cust_code_key
            and not (customer.tax_code or "").strip()
            and not (customer.citizen_id or "").strip()
        ):
            short_cust = customer_map.get(cust_code_norm_key)
            if short_cust is not None and ((short_cust.tax_code or "").strip() or (short_cust.citizen_id or "").strip()):
                customer = short_cust

        # Mã KH hiển thị/gom: với Vinamilk luôn chuẩn hóa 3 ký tự cuối
        cust_code_effective = (
            cust_code_normalized
            if (is_vnm and cust_code_normalized)
            else (customer.code if customer is not None else cust_code_raw)
        )

        # Nếu lọc theo distributor_id và dòng snapshot không có "Mã NPP" thì kiểm tra qua customer.distributor_id
        if (
            distributor_id is not None
            and not row_dist_code
            and customer is not None
            and customer.distributor_id is not None
            and customer.distributor_id != distributor_id
        ):
            continue

        raw_prod_code = (snap.product_code or "").strip().upper()
        if raw_prod_code and raw_prod_code in excluded_dms_codes:
            excluded_non_invoice_lines += 1
            rec_excl_non_inv_orders.add(order_num)
            rec_excl_non_inv_sale_qty += m_qty
            rec_excl_non_inv_promo_qty += m_promo_qty
            rec_excl_non_inv_amount += m_net_amt_before_tax
            if len(rec_excl_non_inv_details) < 200:
                rec_excl_non_inv_details.append(
                    {
                        "order_number": order_num,
                        "product_code": raw_prod_code,
                        "product_name": snap.product_name or str(raw.get("Tên sản phẩm") or raw.get("Sản phẩm") or ""),
                        "sale_qty": round(m_qty, 4),
                        "promo_qty": round(m_promo_qty, 4),
                        "amount": round(m_net_amt_before_tax, 2),
                    }
                )
            continue
        prod = prod_map.get(raw_prod_code)
        npp_lookup_sku = ((prod._npp_code or prod.sku) if prod else raw_prod_code).strip().upper()

        # Phân giải trước Sản phẩm XHĐ (để lấy Công ty QL mặc định gắn trên Sản phẩm XHĐ khi chế độ BY_PRODUCT / HYBRID)
        pre_dp: DistributorProduct | None = (
            dms_product_map.get((raw_prod_code, company_id))
            or dms_product_map.get((raw_prod_code, None))
            or dms_product_map.get((npp_lookup_sku, None))
        )
        pre_ip: InvoiceProduct | None = None
        if pre_dp is not None:
            if pre_dp.invoice_product is not None:
                pre_ip = pre_dp.invoice_product
            elif (pre_dp.invoice_product_code or "").strip():
                pre_ip = invoice_product_by_code.get(pre_dp.invoice_product_code.strip().upper())
        if pre_ip is None:
            pre_ip = cqt_ip_by_sku.get(raw_prod_code) or cqt_ip_by_sku.get(npp_lookup_sku)
        if pre_ip is None and prod is not None and prod.invoice_product is not None:
            pre_ip = prod.invoice_product

        # Phân giải Công ty quản lý theo chiến lược của Nhà phân phối (BY_CUSTOMER | BY_PRODUCT | HYBRID)
        cust_companies: list[Company] = []
        if customer:
            seen_cids: set[int] = set()
            for link in customer.company_links or []:
                if link.company is not None and link.company.id not in seen_cids:
                    seen_cids.add(link.company.id)
                    cust_companies.append(link.company)
            if customer.company is not None and customer.company.id not in seen_cids:
                cust_companies.insert(0, customer.company)

        # Công ty theo Sản phẩm: ưu tiên Công ty QL mặc định trên Sản phẩm XHĐ -> CqtProductMapping -> ProductCompany -> DistributorProduct.company
        prod_comp: Company | None = (
            (pre_ip.default_company if (pre_ip and pre_ip.default_company) else None)
            or cqt_primary_company_by_sku.get(raw_prod_code)
            or cqt_primary_company_by_sku.get(npp_lookup_sku)
            or (prod_primary_company.get(prod.id) if prod else None)
            or (pre_dp.company if (pre_dp and pre_dp.company) else None)
        )
        cust_comp: Company | None = None
        if cust_companies:
            if company_id is not None:
                cust_comp = next((c for c in cust_companies if c.id == company_id), None)
            if cust_comp is None and prod_comp is not None:
                cust_comp = next((c for c in cust_companies if c.id == prod_comp.id), None)
            if cust_comp is None:
                cust_comp = cust_companies[0]

        allocation_source = "UNASSIGNED"
        if allocation_mode == "BY_PRODUCT":
            comp = prod_comp
            allocation_source = "BY_PRODUCT" if prod_comp else "UNASSIGNED"
        elif allocation_mode == "HYBRID_PRODUCT_FIRST":
            if prod_comp is not None:
                comp = prod_comp
                allocation_source = "BY_PRODUCT"
            elif cust_comp is not None:
                comp = cust_comp
                allocation_source = "BY_CUSTOMER"
            else:
                comp = None
        elif allocation_mode == "HYBRID_CUSTOMER_FIRST":
            if cust_comp is not None:
                comp = cust_comp
                allocation_source = "BY_CUSTOMER"
            elif prod_comp is not None:
                comp = prod_comp
                allocation_source = "BY_PRODUCT"
            else:
                comp = None
        else:
            if cust_comp is not None:
                comp = cust_comp
                allocation_source = "BY_CUSTOMER"
            elif allow_missing_tax_as_retail and customer is None and prod_comp is not None:
                comp = prod_comp
                allocation_source = "BY_PRODUCT"
            else:
                comp = None
                allocation_source = "UNASSIGNED"
        comp_id = comp.id if comp else None

        if company_id is not None and comp_id != company_id:
            rec_excl_other_comp_orders.add(order_num)
            rec_excl_other_comp_lines += 1
            rec_excl_other_comp_sale_qty += m_qty
            rec_excl_other_comp_promo_qty += m_promo_qty
            rec_excl_other_comp_amount += m_net_amt_before_tax
            continue

        if comp is not None:
            companies_seen[comp.id] = {
                "id": comp.id,
                "code": comp.code,
                "name": comp.name,
                "tax_code": comp.tax_code or "",
            }

        tax_code = _clean_identifier(customer.tax_code if customer else None)
        citizen_id = _clean_identifier(customer.citizen_id if customer else None)

        if tax_code:
            identity_type = "TAX_CODE"
            identity_value = tax_code
        elif citizen_id:
            identity_type = "CITIZEN_ID"
            identity_value = citizen_id
        else:
            identity_type = "MISSING_ID"
            identity_value = (cust_code_effective or cust_code_key).upper() or f"ORDER_{order_num}"

        group_key = f"{comp_id or 'NO_COMPANY'}::{identity_type}::{identity_value}"

        if group_key not in groups_acc:
            buyer_name = (
                (customer.name if customer else None)
                or (snap.customer_name or "").strip()
                or cust_code_raw
                or "Khách hàng chưa đăng ký"
            )
            buyer_address = (
                (customer.address if customer else None)
                or str(raw.get("Địa chỉ") or raw.get("customerAddress") or "").strip()
            )
            buyer_email = (customer.email if customer else None) or ""
            buyer_phone = (customer.phone if customer else None) or str(
                raw.get("Điện thoại") or raw.get("Số điện thoại") or ""
            ).strip()

            groups_acc[group_key] = {
                "group_key": group_key,
                "company_id": comp_id,
                "company_code": comp.code if comp else "",
                "company_name": comp.name if comp else "",
                "company_tax_code": (comp.tax_code or "") if comp else "",
                "identity_type": identity_type,
                "identity_value": identity_value if identity_type != "MISSING_ID" else "",
                "buyer_name": buyer_name,
                "buyer_tax_code": tax_code,
                "buyer_citizen_id": citizen_id,
                "buyer_address": buyer_address,
                "buyer_email": buyer_email,
                "buyer_phone": buyer_phone,
                "customer_codes": set(),
                "order_numbers": set(),
                "order_dates": set(),
                "suppliers": set(),
                "missing_customers": set(),
                "missing_companies": set(),
                "missing_tax_or_cccd": set(),
                "both_tax_and_cccd": set(),
                "missing_products": {},  # raw_code -> product_name
                "missing_invoice_products": {},  # dms_code -> product_name (chưa gán SP xuất HĐ)
                "missing_invoice_units": set(),
                "missing_vat_rates": set(),
                "warnings": set(),
                "allocation_sources": set(),
                "company_invoice_item_mode": (comp.invoice_item_mode or "TAX_INPUT") if comp else "TAX_INPUT",
                "items_acc": {},
            }

        grp = groups_acc[group_key]
        if cust_code_effective:
            grp["customer_codes"].add(cust_code_effective)
        grp["order_numbers"].add(order_num)
        ord_date_val = snap.order_created_date or snap.synced_from
        if ord_date_val is not None:
            grp["order_dates"].add(ord_date_val.isoformat())
        grp["suppliers"].add(sup)
        if allocation_source != "UNASSIGNED":
            grp["allocation_sources"].add(allocation_source)

        # Kiểm tra điều kiện đăng ký Khách hàng & Công ty quản lý (theo chế độ phân bổ của NPP)
        if customer is None:
            grp["missing_customers"].add(cust_code_effective or f"(Đơn {order_num})")
        else:
            if not tax_code and not citizen_id:
                grp["missing_tax_or_cccd"].add(f"{customer.code} ({customer.name})")
            elif tax_code and citizen_id:
                grp["both_tax_and_cccd"].add(f"{customer.code} ({customer.name})")

        if comp is None:
            if allocation_mode in ("BY_PRODUCT", "HYBRID_PRODUCT_FIRST"):
                grp["missing_companies"].add(
                    f"SKU {raw_prod_code or '(Trống)'} ({prod.name if prod else (snap.product_name or 'Chưa đặt tên')})"
                )
            elif customer is not None:
                grp["missing_companies"].add(f"{customer.code} ({customer.name})")
            elif allow_missing_tax_as_retail:
                grp["missing_companies"].add(
                    f"KH {cust_code_effective or order_num} (chưa có Công ty QL mặc định trên SP)"
                )

        # Tra cứu Mã SP DMS -> Sản phẩm xuất hóa đơn chuẩn (Single Source of Truth) + tỷ lệ quy đổi
        npp_lookup_sku = ((prod._npp_code or prod.sku) if prod else raw_prod_code).strip().upper()
        dp_obj: DistributorProduct | None = None
        if comp is not None:
            dp_obj = (
                dms_product_map.get((raw_prod_code, comp.id))
                or dms_product_map.get((npp_lookup_sku, comp.id))
            )
        if dp_obj is None:
            dp_obj = (
                dms_product_map.get((raw_prod_code, None))
                or dms_product_map.get((npp_lookup_sku, None))
            )

        resolved_ip: InvoiceProduct | None = None
        if dp_obj is not None:
            if dp_obj.invoice_product is not None:
                resolved_ip = dp_obj.invoice_product
            elif (dp_obj.invoice_product_code or "").strip():
                resolved_ip = invoice_product_by_code.get(dp_obj.invoice_product_code.strip().upper())
        if resolved_ip is None and prod is not None and comp is not None:
            pc_for_ip = prod_company_map.get((prod.id, comp.id))
            if pc_for_ip is not None and pc_for_ip.invoice_product is not None:
                resolved_ip = pc_for_ip.invoice_product
        if resolved_ip is None and prod is not None and prod.invoice_product is not None:
            resolved_ip = prod.invoice_product

        raw_unit_str = (
            (dp_obj.unit if (dp_obj and dp_obj.unit) else None)
            or str(raw.get("ĐVT") or raw.get("unit") or "").strip()
            or (prod.unit.name if (prod and prod.unit) else "THUNG")
        )

        if resolved_ip is not None:
            # Đơn hàng DMS đã đồng bộ chuẩn về đơn vị lẻ (Hộp/Bịch/Lon/Chai/Gói) -> không nhân quy đổi khi xuất HĐĐT
            conv_num = 1
            conv_den = 1
            cqt_sku = resolved_ip.code.strip().upper()
            cqt_name = resolved_ip.name.strip()
            cqt_unit = (resolved_ip.unit_name or "").strip()
            if not cqt_unit:
                grp["missing_invoice_units"].add(cqt_sku or raw_prod_code or "(Trống)")
            pres = {
                "product_code": cqt_sku,
                "product_name": cqt_name,
                "unit_name": cqt_unit,
                "source_unit": raw_unit_str,
                "conversion_num": conv_num,
                "conversion_den": conv_den,
                "conversion_ratio": None,
                "is_converted": False,
                "naming_mode": "INVOICE_PRODUCT",
                "warning": None,
            }
        else:
            # Chưa gán Mã SP xuất hóa đơn -> đánh dấu lỗi chặn xuất hóa đơn
            grp["missing_invoice_products"][raw_prod_code or "(Trống)"] = (
                (dp_obj.distributor_product_name if dp_obj else None)
                or snap.product_name
                or (prod.name if prod else "Sản phẩm chưa đặt tên")
            )
            pc_link = prod_company_map.get((prod.id, comp.id)) if (prod and comp) else None
            dp_profile = None
            if comp is not None:
                dp_profile = (
                    distributor_invoice_profile_map.get((npp_lookup_sku, comp.id))
                    or distributor_invoice_profile_map.get((raw_prod_code, comp.id))
                )
            if dp_profile is None:
                dp_profile = (
                    distributor_invoice_profile_map.get((npp_lookup_sku, None))
                    or distributor_invoice_profile_map.get((raw_prod_code, None))
                )
            dp_inv_code = dp_profile[0] if dp_profile else None
            dp_inv_name = dp_profile[1] if dp_profile else None
            pres = resolve_invoice_item_presentation(
                prod=prod,
                comp=comp,
                link=pc_link,
                raw_code=raw_prod_code,
                raw_name=snap.product_name or "",
                raw_unit=raw_unit_str,
                distributor_invoice_code=dp_inv_code,
                distributor_invoice_name=dp_inv_name,
            )
            if pres["warning"]:
                grp["warnings"].add(pres["warning"])
            cqt_sku = pres["product_code"]
            cqt_name = pres["product_name"]
            cqt_unit = pres["unit_name"]
            conv_num = pres["conversion_num"]
            conv_den = pres["conversion_den"]

        qty = _to_float(raw.get("Số lượng") or raw.get("quantity"), 0.0)
        promo_qty = _to_float(raw.get("Số lượng KM") or raw.get("promotionQuantity"), 0.0)
        price = _to_float(raw.get("Giá bán") or raw.get("unitPrice") or raw.get("price"), 0.0)
        raw_val = _to_float(
            raw.get("Thành tiền") or raw.get("Giá trị") or raw.get("amount") or raw.get("totalValue"),
            0.0,
        )
        discount = _to_float(raw.get("Số tiền CK") or raw.get("discountAmount"), 0.0)
        promo_code = str(raw.get("Mã CTKM") or raw.get("promotionCode") or "").strip()
        promo_name = str(raw.get("Tên CTKM") or raw.get("promotionName") or "").strip()
        # Đơn hàng Gấu Đỏ: dữ liệu đồng bộ cũ lưu Tên CTKM vào trường Mã CTKM -> tự chuyển sang Tên CTKM
        if sup_code in ("GAUDO", "GAU_DO", "ASIAFOODS") and promo_code and not promo_name:
            promo_name = promo_code
            promo_code = ""

        if qty > 0 or raw_val > 0:
            net_amount = _compute_line_net_amount(raw, qty, price, discount)
            # Lấy thuế suất VAT: ưu tiên trên SP xuất hóa đơn -> SKU CQT -> mặc định
            sku_vat = (
                resolved_ip.vat_rate
                if (resolved_ip is not None and resolved_ip.vat_rate is not None)
                else (prod.vat_rate if (prod is not None and prod.vat_rate is not None) else None)
            )
            if sku_vat is None:
                grp["missing_vat_rates"].add(cqt_sku or raw_prod_code or "(Trống)")
            is_vat_exempt = sku_vat is not None and float(sku_vat) < 0
            line_vat_rate = 0.0 if is_vat_exempt else (float(sku_vat) if sku_vat is not None else float(default_vat_rate))
            # Giá bán trên DMS Vinamilk & Gấu Đỏ (AsiaFoods) đã bao gồm VAT -> quy đổi cả Thành tiền & Chiết khấu về trước thuế
            is_vat_inclusive_supplier = _is_vat_inclusive_supplier(sup_code)
            if is_vat_inclusive_supplier and line_vat_rate > 0:
                vat_divisor = 1.0 + line_vat_rate / 100.0
                net_before_tax = round(net_amount / vat_divisor, 2)
                discount_before_tax = round(discount / vat_divisor, 2)
            else:
                net_before_tax = net_amount
                discount_before_tax = discount
            if abs(net_before_tax - m_net_amt_before_tax) > 1e-6:
                rec_dms_before_tax += net_before_tax - m_net_amt_before_tax
            item_key = f"{cqt_sku}::{cqt_unit}::{line_vat_rate}::SALE"
            if item_key not in grp["items_acc"]:
                grp["items_acc"][item_key] = {
                    "product_code": cqt_sku,
                    "source_product_code": raw_prod_code or (prod.sku if prod else ""),
                    "product_name": cqt_name,
                    "unit_name": cqt_unit,
                    "source_unit": pres["source_unit"],
                    "conversion_num": conv_num,
                    "conversion_den": conv_den,
                    "conversion_ratio": pres["conversion_ratio"],
                    "is_converted": pres["is_converted"],
                    "is_promo": False,
                    "is_registered": resolved_ip is not None,
                    "source_quantity": 0.0,
                    "quantity": 0.0,
                    "discount_amount": 0.0,
                    "amount_before_tax": 0.0,
                    "vat_rate": line_vat_rate,
                    "vat_label": "KCT" if is_vat_exempt else f"{int(line_vat_rate) if line_vat_rate.is_integer() else line_vat_rate}%",
                    "promo_codes": set(),
                    "promo_names": set(),
                }
            it = grp["items_acc"][item_key]
            it["source_quantity"] += qty
            it["quantity"] += (qty * conv_num) / conv_den
            it["discount_amount"] += discount_before_tax
            it["amount_before_tax"] += net_before_tax
            if promo_code:
                it["promo_codes"].add(promo_code)
            if promo_name:
                it["promo_names"].add(promo_name)

        if promo_qty > 0:
            promo_key = f"{cqt_sku}::{cqt_unit}::PROMO"
            if promo_key not in grp["items_acc"]:
                grp["items_acc"][promo_key] = {
                    "product_code": cqt_sku,
                    "source_product_code": prod.sku if prod else raw_prod_code,
                    "product_name": cqt_name,
                    "unit_name": cqt_unit,
                    "source_unit": pres["source_unit"],
                    "conversion_num": conv_num,
                    "conversion_den": conv_den,
                    "conversion_ratio": pres["conversion_ratio"],
                    "is_converted": pres["is_converted"],
                    "is_promo": True,
                    "is_registered": prod is not None,
                    "source_quantity": 0.0,
                    "quantity": 0.0,
                    "discount_amount": 0.0,
                    "amount_before_tax": 0.0,
                    "vat_rate": 8.0,
                    "vat_label": "8%",
                    "promo_codes": set(),
                    "promo_names": set(),
                }
            grp["items_acc"][promo_key]["source_quantity"] += promo_qty
            grp["items_acc"][promo_key]["quantity"] += (promo_qty * conv_num) / conv_den
            if promo_code:
                grp["items_acc"][promo_key]["promo_codes"].add(promo_code)
            if promo_name:
                grp["items_acc"][promo_key]["promo_names"].add(promo_name)

    # 5. Hoàn thiện danh sách nhóm, tính tổng và tổng hợp lỗi kiểm tra + Đối chiếu Tồn kho Thuế theo MST
    from app.services.tax_inventory_service import compute_tax_inventory_by_mst

    tax_inv_snapshot = compute_tax_inventory_by_mst(db, distributor_id=distributor_id, page_size=0)
    tax_balance_lookup: dict[tuple[str, str], float] = dict(tax_inv_snapshot["balance_lookup"])
    sku_positive_by_mst: dict[str, list[dict[str, Any]]] = tax_inv_snapshot["sku_positive_by_mst"]
    retail_m_cfg = resolve_retail_m_invoice_config(db, distributor_id)

    result_groups: list[dict[str, Any]] = []
    valid_count = 0
    invalid_count = 0
    exported_groups_count = 0
    cancelled_tax_stock_groups_count = 0
    pending_groups_count = 0
    ready_with_tax_stock_count = 0
    shortage_pending_count = 0
    total_orders_set: set[str] = set()
    total_customers_set: set[str] = set()
    grand_before_tax = 0.0
    grand_vat = 0.0
    grand_payment = 0.0

    def _fmt_qty(v: float) -> str:
        r = round(float(v), 4)
        return str(int(r)) if r == int(r) else f"{r:g}"

    # Sắp xếp FIFO theo ngày đơn hàng cũ nhất trước khi phân bổ tồn kho thuế lũy kế
    ordered_groups = sorted(
        groups_acc.values(),
        key=lambda g: (
            min(g["order_dates"]) if g["order_dates"] else "9999-12-31",
            g["company_code"] or "ZZZ",
            g["group_key"],
        ),
    )

    for grp in ordered_groups:
        validation_errors: list[str] = []
        missing_flags: list[str] = []

        is_no_invoice_retail = False
        if grp["missing_customers"]:
            missing_flags.append("CUSTOMER")
            codes_str = ", ".join(sorted(grp["missing_customers"]))
            if allow_missing_tax_as_retail:
                is_no_invoice_retail = True
                grp["warnings"].add(
                    f"Khách hàng chưa đăng ký danh mục (mã KH: {codes_str}) — xuất diện Khách không lấy HĐ (giữ tên KH/cửa hàng trên đơn DMS, để trống MST/CCCD)."
                )
            else:
                validation_errors.append(
                    f"Chưa đăng ký thông tin Khách hàng cho mã KH: {codes_str}"
                )
        if grp["missing_companies"]:
            missing_flags.append("COMPANY")
            codes_str = ", ".join(sorted(grp["missing_companies"]))
            mode_label = (
                "theo Mã Sản phẩm"
                if allocation_mode in ("BY_PRODUCT", "HYBRID_PRODUCT_FIRST")
                else "theo Mã Khách hàng"
            )
            validation_errors.append(
                f"Chưa gán Công ty quản lý ({mode_label}) cho: {codes_str}"
            )
        if grp["missing_tax_or_cccd"]:
            missing_flags.append("TAX_OR_CCCD")
            codes_str = ", ".join(sorted(grp["missing_tax_or_cccd"]))
            if allow_missing_tax_as_retail:
                is_no_invoice_retail = True
                grp["warnings"].add(
                    f"Khách không lấy hóa đơn (thiếu MST/CCCD cho mã KH: {codes_str}) — xuất giữ nguyên tên KH/cửa hàng, để trống MST/CCCD."
                )
            else:
                validation_errors.append(
                    f"Chưa đăng ký Mã số thuế (MST) hoặc CCCD cho: {codes_str}"
                )
        if grp["both_tax_and_cccd"]:
            missing_flags.append("BOTH_TAX_AND_CCCD")
            codes_str = ", ".join(sorted(grp["both_tax_and_cccd"]))
            validation_errors.append(
                f"Đang đăng ký đồng thời cả MST và CCCD (chỉ được giữ 1 trong 2) cho: {codes_str}"
            )
        product_validation_errors: list[str] = []
        if grp["missing_invoice_products"]:
            missing_flags.append("INVOICE_PRODUCT")
            prods_str = ", ".join(
                f"{code} ({name})" for code, name in sorted(grp["missing_invoice_products"].items())
            )
            msg = f"Mã SP DMS chưa gán Mã SP xuất hóa đơn (vui lòng gán tại Danh sách mã SP DMS trước khi xuất): {prods_str}"
            if exclude_shortage_items:
                grp["warnings"].add(f"[Sẽ loại bỏ khi xuất] {msg}")
            else:
                product_validation_errors.append(msg)
        if grp["missing_invoice_units"]:
            missing_flags.append("INVOICE_UNIT")
            msg = (
                "Mã SP xuất hóa đơn chưa khai báo đơn vị tính trong danh mục: "
                + ", ".join(sorted(grp["missing_invoice_units"]))
            )
            if exclude_shortage_items:
                grp["warnings"].add(f"[Sẽ loại bỏ khi xuất] {msg}")
            else:
                product_validation_errors.append(msg)
        if grp["missing_vat_rates"]:
            missing_flags.append("VAT_RATE")
            msg = (
                "Sản phẩm chưa khai báo thuế suất VAT trong danh mục (không dùng thuế suất mặc định): "
                + ", ".join(sorted(grp["missing_vat_rates"]))
            )
            if exclude_shortage_items:
                grp["warnings"].add(f"[Sẽ loại bỏ khi xuất] {msg}")
            else:
                product_validation_errors.append(msg)
        if grp["missing_products"]:
            missing_flags.append("PRODUCT")
            prods_str = ", ".join(
                f"{code} ({name})" for code, name in sorted(grp["missing_products"].items())
            )
            msg = f"Sản phẩm chưa đăng ký trong danh mục sản phẩm: {prods_str}"
            if exclude_shortage_items:
                grp["warnings"].add(f"[Sẽ loại bỏ khi xuất] {msg}")
            else:
                product_validation_errors.append(msg)
        validation_errors.extend(product_validation_errors)

        use_retail_m_template = bool(is_no_invoice_retail)
        if use_retail_m_template:
            if retail_m_cfg is None:
                grp["warnings"].add(
                    "KH thiếu thông tin sẽ xuất theo Mẫu bán lẻ Mẫu M (mặc định 1/001 - 1C26M; khuyến nghị tạo cấu hình ký hiệu Mẫu M trong Cấu hình HĐĐT)."
                )
            else:
                grp["warnings"].add(
                    f"KH thiếu thông tin → tự động định tuyến sang Mẫu bán lẻ Mẫu M ({retail_m_cfg.invoice_template_code} - {retail_m_cfg.invoice_series})."
                )

        # Xác định trạng thái xuất HĐ hiện tại của nhóm (PENDING | EXPORTED | CANCELLED_TAX_STOCK)
        ord_nums = sorted(grp["order_numbers"])
        grp_comp_id = int(grp["company_id"] or 0)
        matched_export_meta: dict[str, Any] | None = None
        for ord_num in ord_nums:
            m = order_export_meta_by_comp.get((grp_comp_id, ord_num))
            if m is None and grp_comp_id == 0:
                m = order_export_meta_any.get(ord_num)
            if m is not None:
                if matched_export_meta is None or (
                    matched_export_meta["export_status"] != "EXPORTED"
                    and m["export_status"] == "EXPORTED"
                ):
                    matched_export_meta = m

        export_status = matched_export_meta["export_status"] if matched_export_meta else "PENDING"
        is_valid = len(validation_errors) == 0

        sorted_items_raw = sorted(
            grp["items_acc"].values(),
            key=lambda x: (x["is_promo"], x["product_code"]),
        )
        comp_mst = (grp.get("company_tax_code") or "").strip()

        # Pha 1 (Two-Phase Check - All-or-Nothing per Group):
        # Cộng dồn tổng nhu cầu theo từng (MST, Mã SP xuất HĐ) trong nhóm rồi đối chiếu tồn kho thuế khả dụng.
        # Không trừ tồn cho các nhóm đã EXPORTED (vì sổ tồn kho thuế đã trừ IssuedInvoice đó rồi).
        group_sku_needed: dict[tuple[str, str], float] = defaultdict(float)
        group_sku_unit: dict[tuple[str, str], str] = {}
        if export_status != "EXPORTED" and comp_mst:
            for it in sorted_items_raw:
                if not it.get("is_registered", True):
                    continue
                inv_sku_upper = (it["product_code"] or it.get("source_product_code") or "").strip().upper()
                if not inv_sku_upper:
                    continue
                qty_val = round(float(it["quantity"]), 4)
                group_sku_needed[(comp_mst, inv_sku_upper)] += qty_val
                group_sku_unit[(comp_mst, inv_sku_upper)] = it["unit_name"]

        shortage_keys: set[tuple[str, str]] = set()
        tax_shortage_reasons: list[str] = []
        sku_avail_snapshot: dict[tuple[str, str], float] = {}

        if export_status != "EXPORTED":
            for sku_key, total_needed in group_sku_needed.items():
                avail_qty = round(float(tax_balance_lookup.get(sku_key, 0.0)), 4)
                sku_avail_snapshot[sku_key] = avail_qty
                projected_bal = round(avail_qty - total_needed, 4)
                if projected_bal < -1e-6:
                    shortage_keys.add(sku_key)
                    inv_sku_upper = sku_key[1]
                    others = [
                        f"{x['tax_code']} (+{_fmt_qty(x['balance_qty'])})"
                        for x in sku_positive_by_mst.get(inv_sku_upper, [])
                        if x["tax_code"] != comp_mst
                    ]
                    other_hint = f" | MST khác đang tồn: {', '.join(others[:2])}" if others else ""
                    reason = (
                        f"Âm kho thuế MST {comp_mst} - Mã SP xuất HĐ {inv_sku_upper}: "
                        f"tồn khả dụng {_fmt_qty(avail_qty)}, cần xuất {_fmt_qty(total_needed)} "
                        f"{group_sku_unit.get(sku_key, '')} (thiếu {_fmt_qty(abs(projected_bal))}){other_hint}."
                    )
                    tax_shortage_reasons.append(reason)
                    grp["warnings"].add(reason)

        has_tax_stock_shortage = len(shortage_keys) > 0

        # Pha 2 (Commit lũy kế): Chỉ trừ tồn kho khả dụng nếu nhóm HỢP LỆ, đang CHỜ XUẤT và ĐỦ TỒN toàn bộ SKU
        if is_valid and export_status == "PENDING" and not has_tax_stock_shortage:
            for sku_key, total_needed in group_sku_needed.items():
                tax_balance_lookup[sku_key] = round(
                    tax_balance_lookup.get(sku_key, 0.0) - total_needed, 4
                )

        items_list: list[dict[str, Any]] = []
        grp_before_tax = 0.0
        grp_vat = 0.0
        grp_payment = 0.0
        eligible_items_preview_count = 0
        excluded_items_preview_count = 0
        missing_inv_prod_keys = {k.strip().upper() for k in grp["missing_invoice_products"].keys()}
        missing_unit_keys = {k.strip().upper() for k in grp["missing_invoice_units"]}
        missing_vat_keys = {k.strip().upper() for k in grp["missing_vat_rates"]}
        missing_prod_keys = {k.strip().upper() for k in grp["missing_products"].keys()}

        for idx, it in enumerate(sorted_items_raw, start=1):
            qty = round(float(it["quantity"]), 4)
            src_qty = round(float(it.get("source_quantity", qty)), 4)
            amt = round(float(it["amount_before_tax"]), 2)
            unit_price = round(amt / qty, 4) if qty > 0 else 0.0
            vat_rate = float(it["vat_rate"])
            vat_amt = round(amt * vat_rate / 100.0, 2)
            total_amt = round(amt + vat_amt, 2)

            if it.get("conversion_den", 1) > 1 and abs(qty - round(qty)) > 1e-4:
                grp["warnings"].add(
                    f"SKU {it['product_code']}: quy đổi {src_qty} {it.get('source_unit', '')} theo tỷ lệ {it.get('conversion_ratio')} ra số lẻ ({qty} {it['unit_name']})."
                )

            inv_sku_upper = (it["product_code"] or it.get("source_product_code") or "").strip().upper()
            src_sku_upper = (it.get("source_product_code") or it["product_code"] or "").strip().upper()
            sku_key = (comp_mst, inv_sku_upper)
            tax_balance_qty: float | None = (
                sku_avail_snapshot.get(sku_key)
                if (it.get("is_registered", True) and comp_mst and inv_sku_upper and export_status != "EXPORTED")
                else None
            )
            is_tax_negative = sku_key in shortage_keys
            is_missing_info = (
                (not it.get("is_registered", True))
                or (src_sku_upper in missing_inv_prod_keys)
                or (inv_sku_upper in missing_unit_keys)
                or (inv_sku_upper in missing_vat_keys)
                or (src_sku_upper in missing_prod_keys)
                or (inv_sku_upper in missing_prod_keys)
            )
            will_be_excluded = bool(exclude_shortage_items and (is_missing_info or is_tax_negative))
            exclude_reason: str | None = None
            if is_missing_info:
                exclude_reason = "SP thiếu thông tin đăng ký / chưa gán SP XHĐ / thiếu ĐVT hoặc VAT"
            elif is_tax_negative:
                exclude_reason = "SP thiếu tồn kho thuế"

            if will_be_excluded:
                excluded_items_preview_count += 1
            else:
                eligible_items_preview_count += 1

            items_list.append(
                {
                    "line_number": idx,
                    "product_code": it["product_code"],
                    "source_product_code": it["source_product_code"],
                    "product_name": it["product_name"],
                    "unit_name": it["unit_name"],
                    "source_unit": it.get("source_unit", it["unit_name"]),
                    "source_quantity": src_qty,
                    "conversion_ratio": it.get("conversion_ratio"),
                    "is_converted": bool(it.get("is_converted")),
                    "is_promo": it["is_promo"],
                    "is_registered": it["is_registered"],
                    "is_missing_info": is_missing_info,
                    "will_be_excluded": will_be_excluded,
                    "exclude_reason": exclude_reason if will_be_excluded else None,
                    "quantity": qty,
                    "unit_price": unit_price,
                    "discount_amount": round(float(it["discount_amount"]), 2),
                    "amount_before_tax": amt,
                    "vat_rate": vat_rate,
                    "vat_label": it.get("vat_label", f"{int(vat_rate) if float(vat_rate).is_integer() else vat_rate}%"),
                    "vat_amount": vat_amt,
                    "total_amount": total_amt,
                    "tax_balance_qty": tax_balance_qty,
                    "is_tax_stock_negative": is_tax_negative,
                    "promotion_code": ", ".join(sorted(it.get("promo_codes", set()))) or None,
                    "promotion_name": "; ".join(sorted(it.get("promo_names", set()))) or None,
                }
            )
            grp_before_tax += amt
            grp_vat += vat_amt
            grp_payment += total_amt

        if not items_list:
            continue

        if exclude_shortage_items and is_valid and eligible_items_preview_count == 0:
            is_valid = False
            validation_errors.append(
                "Tất cả sản phẩm trong nhóm đều thiếu thông tin hoặc thiếu tồn kho thuế nên không còn dòng nào để xuất."
            )

        if is_valid:
            valid_count += 1
        else:
            invalid_count += 1

        if export_status == "EXPORTED":
            exported_groups_count += 1
        elif export_status == "CANCELLED_TAX_STOCK":
            cancelled_tax_stock_groups_count += 1
        else:
            pending_groups_count += 1
            if is_valid:
                if has_tax_stock_shortage:
                    shortage_pending_count += 1
                else:
                    ready_with_tax_stock_count += 1

        cust_codes = sorted(grp["customer_codes"])
        total_orders_set.update(ord_nums)
        total_customers_set.update(cust_codes)
        grand_before_tax += grp_before_tax
        grand_vat += grp_vat
        grand_payment += grp_payment

        require_bank_transfer = round(grp_payment, 2) >= 20_000_000.0

        all_tc_orders = bool(ord_nums) and all(o.upper().startswith("TC-") for o in ord_nums)
        grp_source_type = "MANUAL_ORDER" if all_tc_orders else "DMS_SYNC"
        grp_source_label = "Đơn tự tạo" if all_tc_orders else "Đồng bộ DMS"

        result_groups.append(
            {
                "group_key": grp["group_key"],
                "source_type": grp_source_type,
                "source_label": grp_source_label,
                "manual_request_id": None,
                "manual_request_code": None,
                "manual_note": None,
                "is_valid": is_valid,
                "validation_errors": validation_errors,
                "warnings": sorted(grp["warnings"]),
                "missing_flags": missing_flags,
                "is_no_invoice_retail": is_no_invoice_retail,
                "use_retail_m_template": use_retail_m_template,
                "retail_template_label": "Mẫu M (Bán lẻ)" if use_retail_m_template else None,
                "retail_m_config_id": retail_m_cfg.id if (use_retail_m_template and retail_m_cfg) else None,
                "retail_m_template_code": (
                    retail_m_cfg.invoice_template_code
                    if (use_retail_m_template and retail_m_cfg)
                    else ("1/001" if use_retail_m_template else None)
                ),
                "retail_m_series": (
                    retail_m_cfg.invoice_series
                    if (use_retail_m_template and retail_m_cfg)
                    else ("1C26M" if use_retail_m_template else None)
                ),
                "retail_m_configured": retail_m_cfg is not None,
                "eligible_item_count": eligible_items_preview_count,
                "excluded_item_count": excluded_items_preview_count,
                "require_bank_transfer": require_bank_transfer,
                "export_status": export_status,
                "export_invoice_id": matched_export_meta["export_invoice_id"] if matched_export_meta else None,
                "export_invoice_number": matched_export_meta["export_invoice_number"] if matched_export_meta else None,
                "export_provider": matched_export_meta["export_provider"] if matched_export_meta else None,
                "export_provider_status": matched_export_meta["export_provider_status"] if matched_export_meta else None,
                "export_cancel_reason": matched_export_meta["export_cancel_reason"] if matched_export_meta else None,
                "exported_at": matched_export_meta["exported_at"] if matched_export_meta else None,
                "has_tax_stock_shortage": has_tax_stock_shortage,
                "tax_shortage_reasons": tax_shortage_reasons,
                "company_id": grp["company_id"],
                "company_code": grp["company_code"],
                "company_invoice_item_mode": grp["company_invoice_item_mode"],
                "allocation_source": (
                    sorted(grp["allocation_sources"])[0]
                    if len(grp["allocation_sources"]) == 1
                    else ("HYBRID" if len(grp["allocation_sources"]) > 1 else "UNASSIGNED")
                ),
                "company_name": grp["company_name"],
                "company_tax_code": grp["company_tax_code"],
                "identity_type": grp["identity_type"],
                "identity_value": grp["identity_value"],
                "buyer_name": grp["buyer_name"],
                "buyer_tax_code": grp["buyer_tax_code"],
                "buyer_citizen_id": grp["buyer_citizen_id"],
                "buyer_address": grp["buyer_address"],
                "buyer_email": grp["buyer_email"],
                "buyer_phone": grp["buyer_phone"],
                "customer_codes": cust_codes,
                "customer_count": len(cust_codes),
                "order_numbers": ord_nums,
                "order_count": len(ord_nums),
                "order_dates": sorted(grp["order_dates"]),
                "suppliers": sorted(grp["suppliers"]),
                "item_count": len(items_list),
                "items": items_list,
                "subtotal_before_tax": round(grp_before_tax, 2),
                "vat_amount": round(grp_vat, 2),
                "total_payment": round(grp_payment, 2),
            }
        )

    # 5b. Nạp các Lệnh xuất hóa đơn thủ công (không qua đơn hàng DMS) vào cùng danh sách chờ xuất
    manual_requests_count = 0
    if not supplier_code or not supplier_code.strip():
        try:
            mreq_stmt = (
                select(ManualInvoiceRequest)
                .options(selectinload(ManualInvoiceRequest.items))
                .where(
                    ManualInvoiceRequest.invoice_date >= from_date,
                    ManualInvoiceRequest.invoice_date <= to_date,
                    ManualInvoiceRequest.status != "CANCELLED",
                )
                .order_by(ManualInvoiceRequest.invoice_date.asc(), ManualInvoiceRequest.id.asc())
            )
            if distributor_id is not None:
                mreq_stmt = mreq_stmt.where(ManualInvoiceRequest.distributor_id == distributor_id)
            if company_id is not None:
                mreq_stmt = mreq_stmt.where(ManualInvoiceRequest.company_id == company_id)
            if exclude_invoiced:
                mreq_stmt = mreq_stmt.where(ManualInvoiceRequest.status != "EXPORTED")
            manual_reqs = list(db.scalars(mreq_stmt).all())
        except Exception:
            manual_reqs = []

        if manual_reqs:
            mreq_comp_ids = {int(r.company_id) for r in manual_reqs if r.company_id}
            mreq_companies = {
                c.id: c
                for c in db.scalars(select(Company).where(Company.id.in_(mreq_comp_ids))).all()
            } if mreq_comp_ids else {}
            mreq_issued_ids = {int(r.issued_invoice_id) for r in manual_reqs if r.issued_invoice_id}
            mreq_issued_map = {
                inv.id: inv
                for inv in db.scalars(select(IssuedInvoice).where(IssuedInvoice.id.in_(mreq_issued_ids))).all()
            } if mreq_issued_ids else {}

            for req in manual_reqs:
                manual_requests_count += 1
                comp = mreq_companies.get(req.company_id)
                comp_mst = (req.seller_tax_code or (comp.tax_code if comp else "") or "").strip()
                comp_code = (comp.code if comp else comp_mst) or ""
                comp_name = (req.seller_company_name or (comp.name if comp else "") or "").strip()
                if comp and comp.id not in companies_seen:
                    companies_seen[comp.id] = {
                        "id": comp.id,
                        "code": comp.code,
                        "name": comp.name,
                        "tax_code": comp.tax_code or "",
                    }

                issued_rec = mreq_issued_map.get(req.issued_invoice_id) if req.issued_invoice_id else None
                if req.status == "EXPORTED" and issued_rec and (issued_rec.status or "").upper() not in ("CANCELLED", "REPLACED"):
                    m_export_status = "EXPORTED"
                else:
                    m_export_status = "PENDING"

                m_validation_errors: list[str] = []
                m_warnings: list[str] = []
                m_missing_flags: list[str] = []
                if not comp_mst:
                    m_missing_flags.append("COMPANY")
                    m_validation_errors.append("Chưa chọn Công ty / MST xuất hóa đơn.")
                if not (req.buyer_name or "").strip():
                    m_missing_flags.append("CUSTOMER")
                    m_validation_errors.append("Thiếu tên người mua.")
                has_mst = bool((req.buyer_tax_code or "").strip())
                has_cccd = bool((req.buyer_cccd or "").strip())
                m_is_retail = bool(req.is_retail_no_invoice or (not has_mst and not has_cccd))
                if not has_mst and not has_cccd and not m_is_retail and not allow_missing_tax_as_retail:
                    m_missing_flags.append("TAX_OR_CCCD")
                    m_validation_errors.append("Thiếu MST hoặc CCCD người mua.")
                if has_mst and has_cccd:
                    m_missing_flags.append("BOTH_TAX_AND_CCCD")
                    m_validation_errors.append("Đang có đồng thời cả MST và CCCD người mua.")

                m_is_valid = len(m_validation_errors) == 0

                # Đối chiếu tồn kho thuế theo MST bên bán
                m_sku_needed: dict[tuple[str, str], float] = defaultdict(float)
                m_sku_unit: dict[tuple[str, str], str] = {}
                if m_export_status != "EXPORTED" and comp_mst:
                    for it in req.items:
                        if (it.item_type or "NORMAL").upper() in ("DISCOUNT", "NOTE"):
                            continue
                        sku_u = (it.product_code or "").strip().upper()
                        qty_v = float(it.quantity or 0.0)
                        if sku_u and qty_v > 0:
                            key = (comp_mst, sku_u)
                            m_sku_needed[key] += qty_v
                            m_sku_unit.setdefault(key, it.unit_name or "")

                m_shortage_keys: set[tuple[str, str]] = set()
                m_shortage_reasons: list[str] = []
                m_avail_snap: dict[tuple[str, str], float] = {}
                if m_export_status != "EXPORTED":
                    for sku_key, total_needed in m_sku_needed.items():
                        avail_qty = round(float(tax_balance_lookup.get(sku_key, 0.0)), 4)
                        m_avail_snap[sku_key] = avail_qty
                        projected_bal = round(avail_qty - total_needed, 4)
                        if projected_bal < -1e-6:
                            m_shortage_keys.add(sku_key)
                            inv_sku_u = sku_key[1]
                            others = [
                                f"{x['tax_code']} (+{_fmt_qty(x['balance_qty'])})"
                                for x in sku_positive_by_mst.get(inv_sku_u, [])
                                if x["tax_code"] != comp_mst
                            ]
                            other_hint = f" | MST khác đang tồn: {', '.join(others[:2])}" if others else ""
                            reason = (
                                f"Âm kho thuế MST {comp_mst} - Mã SP xuất HĐ {inv_sku_u}: "
                                f"tồn khả dụng {_fmt_qty(avail_qty)}, cần xuất {_fmt_qty(total_needed)} "
                                f"{m_sku_unit.get(sku_key, '')} (thiếu {_fmt_qty(abs(projected_bal))}){other_hint}."
                            )
                            m_shortage_reasons.append(reason)
                            m_warnings.append(reason)

                m_has_shortage = len(m_shortage_keys) > 0
                if m_is_valid and m_export_status == "PENDING" and not m_has_shortage:
                    for sku_key, total_needed in m_sku_needed.items():
                        tax_balance_lookup[sku_key] = round(
                            tax_balance_lookup.get(sku_key, 0.0) - total_needed, 4
                        )

                m_items_list: list[dict[str, Any]] = []
                m_before_tax = 0.0
                m_vat = 0.0
                m_payment = 0.0
                for idx, it in enumerate(req.items, start=1):
                    itype = (it.item_type or "NORMAL").upper()
                    is_promo = itype == "PROMOTION"
                    sku_u = (it.product_code or "").strip().upper()
                    sku_key = (comp_mst, sku_u)
                    amt_bt = round(float(it.amount_before_tax or 0.0), 2)
                    vat_r = float(it.vat_rate or 0.0)
                    vat_a = round(float(it.vat_amount or 0.0), 2)
                    tot_a = round(float(it.total_amount or (amt_bt + vat_a)), 2)
                    m_before_tax += amt_bt
                    m_vat += vat_a
                    m_payment += tot_a
                    is_neg = sku_key in m_shortage_keys
                    avail_val = m_avail_snap.get(sku_key) if sku_key in m_avail_snap else (
                        round(float(tax_balance_lookup.get(sku_key, 0.0)), 4) if (comp_mst and sku_u) else None
                    )
                    m_items_list.append(
                        {
                            "line_number": idx,
                            "item_type": itype,
                            "product_code": sku_u,
                            "source_product_code": sku_u,
                            "product_name": it.product_name,
                            "unit_name": it.unit_name or "",
                            "source_unit": it.unit_name or "",
                            "conversion_num": 1,
                            "conversion_den": 1,
                            "conversion_ratio": "1:1",
                            "is_converted": False,
                            "is_promo": is_promo,
                            "is_registered": True,
                            "is_missing_info": False,
                            "is_tax_negative": is_neg,
                            "will_be_excluded": bool(exclude_shortage_items and is_neg),
                            "exclude_reason": "Thiếu tồn kho thuế theo MST" if (exclude_shortage_items and is_neg) else None,
                            "tax_available_qty": avail_val,
                            "source_quantity": round(float(it.quantity or 0.0), 4),
                            "quantity": round(float(it.quantity or 0.0), 4),
                            "unit_price": round(float(it.unit_price or 0.0), 4),
                            "discount_amount": round(float(it.discount_amount or 0.0), 2),
                            "amount_before_tax": amt_bt,
                            "vat_rate": vat_r,
                            "vat_label": f"{int(vat_r)}%" if vat_r == int(vat_r) else f"{vat_r}%",
                            "vat_amount": vat_a,
                            "total_amount": tot_a,
                            "promo_codes": [],
                            "promo_names": [],
                        }
                    )

                if m_is_valid:
                    valid_count += 1
                else:
                    invalid_count += 1
                if m_export_status == "EXPORTED":
                    exported_groups_count += 1
                else:
                    pending_groups_count += 1
                    if m_is_valid and not m_has_shortage:
                        ready_with_tax_stock_count += 1
                    elif m_has_shortage:
                        shortage_pending_count += 1

                grand_before_tax += m_before_tax
                grand_vat += m_vat
                grand_payment += m_payment

                m_use_retail_m = bool(m_is_retail)
                m_ident_type = "TAX_CODE" if has_mst else ("CITIZEN_ID" if has_cccd else "RETAIL")
                m_ident_val = (req.buyer_tax_code or req.buyer_cccd or req.buyer_customer_code or req.request_code).strip()
                m_cust_codes = [req.buyer_customer_code] if req.buyer_customer_code else []

                result_groups.append(
                    {
                        "group_key": f"MANUAL:{req.id}",
                        "source_type": "MANUAL_INVOICE",
                        "source_label": "Xuất thủ công",
                        "manual_request_id": req.id,
                        "manual_request_code": req.request_code,
                        "manual_note": req.note or "",
                        "manual_payment_method": req.payment_method or "TM/CK",
                        "is_valid": m_is_valid,
                        "validation_errors": m_validation_errors,
                        "warnings": m_warnings,
                        "missing_flags": m_missing_flags,
                        "is_no_invoice_retail": m_is_retail,
                        "use_retail_m_template": m_use_retail_m,
                        "retail_template_label": "Mẫu M (Bán lẻ)" if m_use_retail_m else None,
                        "retail_m_config_id": retail_m_cfg.id if (m_use_retail_m and retail_m_cfg) else None,
                        "retail_m_template_code": (
                            retail_m_cfg.invoice_template_code
                            if (m_use_retail_m and retail_m_cfg)
                            else ("1/001" if m_use_retail_m else None)
                        ),
                        "retail_m_series": (
                            retail_m_cfg.invoice_series
                            if (m_use_retail_m and retail_m_cfg)
                            else ("1C26M" if m_use_retail_m else None)
                        ),
                        "retail_m_configured": retail_m_cfg is not None,
                        "eligible_item_count": sum(1 for x in m_items_list if not x["will_be_excluded"]),
                        "excluded_item_count": sum(1 for x in m_items_list if x["will_be_excluded"]),
                        "require_bank_transfer": round(m_payment, 2) >= 5_000_000.0,
                        "export_status": m_export_status,
                        "export_invoice_id": issued_rec.id if issued_rec else None,
                        "export_invoice_number": issued_rec.invoice_number if issued_rec else None,
                        "export_provider": issued_rec.provider if issued_rec else None,
                        "export_provider_status": issued_rec.provider_status if issued_rec else None,
                        "export_cancel_reason": None,
                        "exported_at": issued_rec.created_at.isoformat() if (issued_rec and issued_rec.created_at) else None,
                        "has_tax_stock_shortage": m_has_shortage,
                        "tax_shortage_reasons": m_shortage_reasons,
                        "company_id": req.company_id,
                        "company_code": comp_code,
                        "company_invoice_item_mode": "DIRECT",
                        "allocation_source": "MANUAL",
                        "company_name": comp_name,
                        "company_tax_code": comp_mst,
                        "identity_type": m_ident_type,
                        "identity_value": m_ident_val,
                        "buyer_name": req.buyer_name,
                        "buyer_tax_code": req.buyer_tax_code or "",
                        "buyer_citizen_id": req.buyer_cccd or "",
                        "buyer_address": req.buyer_address or "",
                        "buyer_email": req.buyer_email or "",
                        "buyer_phone": "",
                        "customer_codes": m_cust_codes,
                        "customer_count": len(m_cust_codes),
                        "order_numbers": [req.request_code],
                        "order_count": 0,
                        "order_dates": [req.invoice_date.isoformat()],
                        "suppliers": ["THỦ CÔNG"],
                        "item_count": len(m_items_list),
                        "items": m_items_list,
                        "subtotal_before_tax": round(m_before_tax, 2),
                        "vat_amount": round(m_vat, 2),
                        "total_payment": round(m_payment, 2),
                    }
                )

    # Sắp xếp: nhóm thiếu thông tin lên trước hoặc sắp theo Công ty quản lý -> giá trị
    result_groups.sort(
        key=lambda g: (
            g["is_valid"],  # False (thiếu thông tin) hiện trước để kế toán thấy ngay
            g["company_code"] or "ZZZ",
            -g["total_payment"],
        )
    )

    # Đối soát DMS <-> HĐĐT chỉ tính trên các nhóm xuất từ đơn DMS (tách riêng lệnh xuất thủ công)
    dms_result_groups = [g for g in result_groups if g.get("source_type") != "MANUAL_INVOICE"]
    dms_before_tax_total = sum(float(g["subtotal_before_tax"]) for g in dms_result_groups)
    inv_sale_qty = sum(
        float(it["quantity"])
        for g in dms_result_groups
        for it in g["items"]
        if not it.get("is_promo")
    )
    inv_promo_qty = sum(
        float(it["quantity"])
        for g in dms_result_groups
        for it in g["items"]
        if it.get("is_promo")
    )
    expected_sale_qty = round(
        rec_dms_sale_qty - rec_excl_invoiced_sale_qty - rec_excl_non_inv_sale_qty - rec_excl_other_comp_sale_qty,
        4,
    )
    expected_promo_qty = round(
        rec_dms_promo_qty - rec_excl_invoiced_promo_qty - rec_excl_non_inv_promo_qty - rec_excl_other_comp_promo_qty,
        4,
    )
    expected_before_tax = round(
        rec_dms_before_tax - rec_excl_invoiced_amount - rec_excl_non_inv_amount - rec_excl_other_comp_amount,
        2,
    )
    diff_sale_qty = round(inv_sale_qty - expected_sale_qty, 4)
    diff_promo_qty = round(inv_promo_qty - expected_promo_qty, 4)
    diff_before_tax = round(dms_before_tax_total - expected_before_tax, 2)
    is_reconciled = (
        abs(diff_sale_qty) < 1e-4
        and abs(diff_promo_qty) < 1e-4
        and abs(diff_before_tax) <= 1.0
    )

    return {
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "date_field": date_field,
        "distributor_id": distributor_id,
        "company_allocation_mode": allocation_mode,
        "invoice_source_mode": invoice_source_mode,
        "only_delivered_applied": apply_delivered_filter,
        "default_vat_rate": float(default_vat_rate),
        "summary": {
            "total_groups": len(result_groups),
            "valid_groups": valid_count,
            "invalid_groups": invalid_count,
            "exported_groups": exported_groups_count,
            "cancelled_tax_stock_groups": cancelled_tax_stock_groups_count,
            "pending_groups": pending_groups_count,
            "ready_with_tax_stock_groups": ready_with_tax_stock_count,
            "shortage_pending_groups": shortage_pending_count,
            "total_orders": len(total_orders_set),
            "manual_requests_count": manual_requests_count,
            "total_customers": len(total_customers_set),
            "total_before_tax": round(grand_before_tax, 2),
            "total_vat": round(grand_vat, 2),
            "total_payment": round(grand_payment, 2),
            "excluded_non_invoice_lines": excluded_non_invoice_lines,
            "companies": sorted(companies_seen.values(), key=lambda c: c["code"]),
        },
        "reconciliation": {
            "is_matched": is_reconciled,
            "dms_total_orders": len(rec_dms_orders),
            "dms_total_sale_qty": round(rec_dms_sale_qty, 4),
            "dms_total_promo_qty": round(rec_dms_promo_qty, 4),
            "dms_total_before_tax": round(rec_dms_before_tax, 2),
            "excluded_invoiced_orders": len(rec_excl_invoiced_orders),
            "excluded_invoiced_lines": rec_excl_invoiced_lines,
            "excluded_invoiced_sale_qty": round(rec_excl_invoiced_sale_qty, 4),
            "excluded_invoiced_promo_qty": round(rec_excl_invoiced_promo_qty, 4),
            "excluded_invoiced_amount": round(rec_excl_invoiced_amount, 2),
            "excluded_non_invoice_orders": len(rec_excl_non_inv_orders),
            "excluded_non_invoice_lines": excluded_non_invoice_lines,
            "excluded_non_invoice_sale_qty": round(rec_excl_non_inv_sale_qty, 4),
            "excluded_non_invoice_promo_qty": round(rec_excl_non_inv_promo_qty, 4),
            "excluded_non_invoice_amount": round(rec_excl_non_inv_amount, 2),
            "excluded_non_invoice_details": rec_excl_non_inv_details,
            "excluded_other_company_orders": len(rec_excl_other_comp_orders),
            "excluded_other_company_lines": rec_excl_other_comp_lines,
            "excluded_other_company_sale_qty": round(rec_excl_other_comp_sale_qty, 4),
            "excluded_other_company_promo_qty": round(rec_excl_other_comp_promo_qty, 4),
            "excluded_other_company_amount": round(rec_excl_other_comp_amount, 2),
            "expected_sale_qty": expected_sale_qty,
            "expected_promo_qty": expected_promo_qty,
            "expected_before_tax": expected_before_tax,
            "invoice_orders": len(total_orders_set),
            "invoice_sale_qty": round(inv_sale_qty, 4),
            "invoice_promo_qty": round(inv_promo_qty, 4),
            "invoice_before_tax": round(grand_before_tax, 2),
            "diff_sale_qty": diff_sale_qty,
            "diff_promo_qty": diff_promo_qty,
            "diff_before_tax": diff_before_tax,
        },
        "groups": result_groups,
    }


def _extract_biff8_sheet_data_validations(xls_path: Path, sheet_index: int = 0) -> bytes:
    """Trích xuất nguyên vẹn các BIFF8 Data Validation records (DVAL 0x01B2, DV 0x01BE và CONTINUE liền sau)
    từ 1 sheet của file .xls gốc để giữ nguyên hộp hướng dẫn khi click vào ô trong Excel."""
    import struct
    from xlrd.compdoc import CompDoc

    try:
        raw_bytes = xls_path.read_bytes()
        cd = CompDoc(raw_bytes)
        mem, base, size = cd.locate_named_stream("Workbook")
        if mem is None:
            return b""
        stream = mem[base : base + size]
    except Exception:
        return b""

    pos = 0
    current_sheet = -1
    collecting_continue = False
    chunks: list[bytes] = []
    stream_len = len(stream)
    while pos + 4 <= stream_len:
        rec_id, rec_len = struct.unpack_from("<HH", stream, pos)
        end_pos = pos + 4 + rec_len
        if end_pos > stream_len:
            break
        if rec_id == 0x0809 and rec_len >= 4:  # BOF
            bof_type = struct.unpack_from("<H", stream, pos + 6)[0]
            if bof_type == 0x0010:  # Worksheet substream
                current_sheet += 1
            collecting_continue = False
        elif current_sheet == sheet_index:
            if rec_id in (0x01B2, 0x01BE):  # DVAL / DV
                chunks.append(stream[pos:end_pos])
                collecting_continue = True
            elif rec_id == 0x003C and collecting_continue:  # CONTINUE belonging to DVAL/DV
                chunks.append(stream[pos:end_pos])
            else:
                collecting_continue = False
                if rec_id == 0x000A:  # EOF of target sheet
                    break
        pos = end_pos
    return b"".join(chunks)


def _build_viettel_sinvoice_xls(
    groups: list[dict[str, Any]],
    custom_note: str = "",
) -> BytesIO:
    if not VIETTEL_TEMPLATE_PATH.exists():
        raise FileNotFoundError(
            f"Không tìm thấy file mẫu Viettel S-Invoice tại {VIETTEL_TEMPLATE_PATH}"
        )

    rb = xlrd.open_workbook(str(VIETTEL_TEMPLATE_PATH), formatting_info=True)
    wb = xl_copy(rb)
    ws = wb.get_sheet(0)

    for c in range(45):
        ws.write(10, c, "")

    current_row = 10
    for group_idx, grp in enumerate(groups, start=1):
        group_label = ", ".join(grp["order_numbers"]) if grp.get("order_numbers") else str(group_idx)
        buyer_name = grp["buyer_name"]
        buyer_addr = grp["buyer_address"] or "Nghệ An"
        buyer_phone = grp["buyer_phone"] or ""
        buyer_email = grp["buyer_email"] or ""
        buyer_tax = grp["buyer_tax_code"] or ""
        buyer_cccd = grp["buyer_citizen_id"] or ""

        def _write_common_cols(row_idx: int) -> None:
            # Cột 1 (B): Nhóm hóa đơn (*) -> hiển thị Mã đơn hàng
            ws.write(row_idx, 1, group_label)
            # Cột 3 (D): Mã KH (buyerCode) -> bỏ trống
            ws.write(row_idx, 4, buyer_name)
            ws.write(row_idx, 5, buyer_addr)
            if buyer_phone:
                ws.write(row_idx, 6, buyer_phone)
            if buyer_email:
                ws.write(row_idx, 7, buyer_email)
            if buyer_tax:
                ws.write(row_idx, 8, buyer_tax)
                ws.write(row_idx, 12, buyer_name)
                # Có MST -> để trống Loại giấy tờ (10) và Số giấy tờ (11)
            elif buyer_cccd:
                ws.write(row_idx, 10, "1")  # Loại giấy tờ: 1 = CCCD
                ws.write(row_idx, 11, buyer_cccd)  # Số giấy tờ: số CCCD

            ws.write(row_idx, 25, "TM/CK")
            # Cột 26 (AA): Thanh toán (payStatus) -> để trống
            ws.write(row_idx, 27, "VND")
            # Cột 28 (AC): Tỷ giá (exchangeRate) -> bỏ trống

        total_discount_before_tax = 0.0
        discount_promo_names: list[str] = []

        for it in grp["items"]:
            _write_common_cols(current_row)

            qty = float(it["quantity"] or 0.0)
            disc_amt = round(float(it.get("discount_amount") or 0.0), 2)
            net_amt = round(float(it["amount_before_tax"] or 0.0), 2)
            is_promo = bool(it.get("is_promo"))

            if not is_promo and disc_amt > 0:
                # Tách chiết khấu thành dòng riêng -> dòng hàng hóa lấy giá gốc chưa trừ CK
                line_amt = round(net_amt + disc_amt, 2)
                line_unit_price = round(line_amt / qty, 4) if qty > 0 else 0.0
                total_discount_before_tax += disc_amt
                p_name = (it.get("promotion_name") or "").strip()
                if p_name and p_name not in discount_promo_names:
                    discount_promo_names.append(p_name)
            else:
                line_amt = net_amt
                line_unit_price = float(it["unit_price"] or 0.0)

            # Cột 31 (AF): Loại hàng hóa (selection)
            # 1: hàng hóa bình thường có đơn giá; 5: sản phẩm 0 đồng / hàng khuyến mại
            is_promo_line = is_promo or line_unit_price <= 0
            ws.write(current_row, 31, "5" if is_promo_line else "1")
            ws.write(current_row, 33, it["product_code"])
            ws.write(current_row, 34, it["product_name"])
            # Cột 35 (AJ): Ghi chú hàng hóa (itemNote) -> chỉ hiển thị Tên CTKM cho dòng hàng KM (và dòng CK bên dưới)
            if is_promo_line:
                item_promo_note = (it.get("promotion_name") or "").strip()
                if item_promo_note:
                    ws.write(current_row, 35, item_promo_note)
            ws.write(current_row, 38, it["unit_name"])
            ws.write(current_row, 39, qty)
            ws.write(current_row, 40, line_unit_price)
            ws.write(current_row, 41, line_amt)
            # Cột 42 (AQ): Thuế GTGT (%) -> toàn bộ để 8% kể cả hàng khuyến mại
            ws.write(current_row, 42, "8")
            # Cột 43 (AR): Tiền thuế & Cột 44 (AS): Ghi chú cuối cùng -> bỏ không hiển thị
            current_row += 1

        # Nếu nhóm đơn có tiền chiết khấu -> xuất thêm 1 dòng Chiết khấu thương mại (selection=3)
        if round(total_discount_before_tax, 2) > 0:
            _write_common_cols(current_row)
            ws.write(current_row, 31, "3")  # 3: Chiết khấu
            ws.write(current_row, 33, "CK")
            ws.write(current_row, 34, "Chiết khấu thương mại")
            if discount_promo_names:
                ws.write(current_row, 35, "; ".join(discount_promo_names))
            ws.write(current_row, 41, round(total_discount_before_tax, 2))
            ws.write(current_row, 42, "8")
            current_row += 1

    dv_bytes = _extract_biff8_sheet_data_validations(VIETTEL_TEMPLATE_PATH, sheet_index=0)
    if dv_bytes:
        orig_get_biff_data = ws.get_biff_data

        def _get_biff_data_with_dv() -> bytes:
            raw = orig_get_biff_data()
            eof_marker = b"\x0a\x00\x00\x00"
            if raw.endswith(eof_marker):
                return raw[:-4] + dv_bytes + eof_marker
            return raw + dv_bytes

        ws.get_biff_data = _get_biff_data_with_dv

    out = BytesIO()
    wb.save(out)
    out.seek(0)
    return out


def _build_standard_xlsx(
    groups: list[dict[str, Any]],
    provider: str,
    custom_note: str = "",
) -> BytesIO:
    wb = Workbook()
    ws = wb.active
    ws.title = f"HD_{provider}"[:31]

    if provider == "MISA":
        headers = [
            "Nhóm hóa đơn (*)",
            "Công ty quản lý",
            "Mã khách hàng",
            "Tên đơn vị / Khách hàng (*)",
            "Mã số thuế",
            "Số CCCD",
            "Địa chỉ",
            "Email nhận HĐ",
            "Hình thức TT",
            "Tính chất",
            "Mã hàng (*)",
            "Tên hàng hóa, dịch vụ (*)",
            "ĐVT",
            "Số lượng",
            "Đơn giá",
            "Thành tiền chưa thuế",
            "Thuế suất GTGT (%)",
            "Tiền thuế GTGT",
            "Tổng tiền thanh toán",
            "Ghi chú / Số đơn DMS",
        ]
    elif provider == "VNPT":
        headers = [
            "STT Hóa đơn",
            "Công ty xuất HĐ",
            "Mã KH",
            "Tên KH / Đơn vị",
            "MST",
            "CCCD",
            "Địa chỉ",
            "Email",
            "HTTT",
            "Loại dòng",
            "Mã sản phẩm",
            "Tên sản phẩm",
            "ĐVT",
            "Số lượng",
            "Đơn giá",
            "Thành tiền",
            "Thuế suất (%)",
            "Tiền thuế",
            "Tổng cộng",
            "Ghi chú",
        ]
    else:  # EASYINVOICE
        headers = [
            "Số thứ tự HĐ",
            "Công ty quản lý",
            "Mã KH",
            "Tên khách hàng",
            "Mã số thuế",
            "CCCD",
            "Địa chỉ",
            "Email",
            "Phương thức TT",
            "Tính chất HH",
            "Mã HH",
            "Tên HH/DV",
            "Đơn vị tính",
            "Số lượng",
            "Đơn giá",
            "Thành tiền trước thuế",
            "Thuế suất GTGT",
            "Tiền thuế GTGT",
            "Tổng cộng tiền TT",
            "Diễn giải / Đơn DMS",
        ]

    header_fill = PatternFill(start_color="14263D", end_color="14263D", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)
    thin_side = Side(style="thin", color="CBD5E1")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[1].height = 26

    for group_idx, grp in enumerate(groups, start=1):
        buyer_code = ", ".join(grp["customer_codes"])
        note_parts = []
        if grp.get("use_retail_m_template"):
            series_hint = grp.get("retail_m_series") or "1C26M"
            note_parts.append(f"Mẫu bán lẻ Mẫu M ({series_hint})")
        if custom_note.strip():
            note_parts.append(custom_note.strip())
        if grp["order_numbers"]:
            note_parts.append(f"Đơn DMS: {', '.join(grp['order_numbers'])}")
        note_text = " | ".join(note_parts)

        for it in grp["items"]:
            row_vals = [
                group_idx,
                f"{grp['company_code']} - {grp['company_name']}" if grp["company_code"] else "",
                buyer_code,
                grp["buyer_name"],
                grp["buyer_tax_code"],
                grp["buyer_citizen_id"],
                grp["buyer_address"],
                grp["buyer_email"],
                "TM/CK",
                "Khuyến mại" if it["is_promo"] else "Hàng hóa, dịch vụ",
                it["product_code"],
                it["product_name"],
                it["unit_name"],
                it["quantity"],
                it["unit_price"],
                it["amount_before_tax"],
                it["vat_rate"],
                it["vat_amount"],
                it["total_amount"],
                note_text,
            ]
            ws.append(row_vals)
            row_idx = ws.max_row
            for col_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=row_idx, column=col_idx)
                cell.border = border
                if col_idx in (14, 15, 16, 18, 19):
                    cell.number_format = "#,##0.##"
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                elif col_idx in (1, 13, 17):
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                else:
                    cell.alignment = Alignment(vertical="center")

    col_widths = [14, 24, 18, 30, 16, 16, 32, 22, 12, 16, 16, 34, 10, 12, 14, 18, 14, 16, 18, 34]
    for idx, width in enumerate(col_widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=idx).column_letter].width = width

    ws.freeze_panes = "A2"
    dv_bytes = _extract_biff8_sheet_data_validations(VIETTEL_TEMPLATE_PATH, sheet_index=0)
    if dv_bytes:
        orig_get_biff_data = ws.get_biff_data

        def _get_biff_data_with_dv() -> bytes:
            raw = orig_get_biff_data()
            eof_marker = b"\x0a\x00\x00\x00"
            if raw.endswith(eof_marker):
                return raw[:-4] + dv_bytes + eof_marker
            return raw + dv_bytes

        ws.get_biff_data = _get_biff_data_with_dv

    out = BytesIO()
    wb.save(out)
    out.seek(0)
    return out


def export_consolidated_groups(
    groups: list[dict[str, Any]],
    *,
    provider: str = "VIETTEL",
    custom_note: str = "",
    split_by_company: bool = True,
) -> tuple[BytesIO, str, str]:
    """Xuất các nhóm hóa đơn đã gom ra file theo định dạng của nhà cung cấp HĐĐT.

    Trả về: (buffer, filename, media_type)
    """
    prov = (provider or "VIETTEL").strip().upper()
    if prov not in SUPPORTED_PROVIDERS:
        raise ValueError(f"Chưa hỗ trợ mẫu Hóa đơn điện tử '{prov}'.")

    if not groups:
        raise ValueError("Chưa chọn nhóm hóa đơn nào để xuất file.")

    invalid_groups = [g for g in groups if not g.get("is_valid")]
    if invalid_groups:
        first_err = invalid_groups[0]["validation_errors"][0]
        raise ValueError(
            f"Có {len(invalid_groups)} nhóm hóa đơn chưa đủ thông tin bắt buộc. "
            f"Vui lòng đăng ký đầy đủ Sản phẩm / Khách hàng / Công ty quản lý trước khi xuất. ({first_err})"
        )

    meta = SUPPORTED_PROVIDERS[prov]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    by_company: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for g in groups:
        comp_key = g.get("company_code") or "KHONG_CTY"
        by_company[comp_key].append(g)

    def _render_single(grp_list: list[dict[str, Any]]) -> BytesIO:
        if prov == "VIETTEL":
            return _build_viettel_sinvoice_xls(grp_list, custom_note=custom_note)
        return _build_standard_xlsx(grp_list, provider=prov, custom_note=custom_note)

    if len(by_company) == 1 or not split_by_company:
        comp_tag = next(iter(by_company.keys())) if len(by_company) == 1 else "ALL"
        buf = _render_single(groups)
        filename = f"HD_{prov}_{comp_tag}_{stamp}.{meta['ext']}"
        return buf, filename, meta["media_type"]

    # Nhiều Công ty quản lý -> đóng gói file ZIP, mỗi công ty 1 file riêng
    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for comp_code, comp_groups in sorted(by_company.items()):
            file_buf = _render_single(comp_groups)
            inner_name = f"HD_{prov}_{comp_code}_{stamp}.{meta['ext']}"
            zf.writestr(inner_name, file_buf.getvalue())
    zip_buf.seek(0)
    return zip_buf, f"HD_{prov}_TheoCongTy_{stamp}.zip", "application/zip"


def allocate_groups_by_tax_stock(
    db: Session,
    groups: list[dict[str, Any]],
    distributor_id: int | None = None,
    exclude_shortage_items: bool = False,
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], list[str]]]]:
    """Phân loại các nhóm hóa đơn hợp lệ theo tồn kho thuế khả dụng (Two-Phase Check, FIFO).

    Khi `exclude_shortage_items=False` (mặc định - All-or-Nothing):
        - Nhóm thiếu bất kỳ SKU nào sẽ bị loại toàn bộ sang `shortage_groups`.
    Khi `exclude_shortage_items=True` (Loại bỏ từng dòng SP thiếu thông tin / thiếu tồn thuế):
        - Chỉ loại bỏ các dòng sản phẩm thiếu thông tin hoặc không đủ tồn kho thuế,
          giữ lại các sản phẩm đủ điều kiện & đủ tồn, tính lại tiền hàng / VAT / tổng thanh toán
          và vẫn xuất hóa đơn bình thường (chỉ chuyển `shortage_groups` nếu không còn dòng nào).

    Trả về:
        - eligible_groups: Các nhóm đủ điều kiện xuất hóa đơn.
        - shortage_groups: Danh sách tuple (group, reasons) không thể xuất (sẽ chuyển Đã hủy).
    """
    from app.services.tax_inventory_service import compute_tax_inventory_by_mst

    tax_inv_snapshot = compute_tax_inventory_by_mst(db, distributor_id=distributor_id, page_size=0)
    tax_balance_lookup: dict[tuple[str, str], float] = dict(tax_inv_snapshot["balance_lookup"])
    sku_positive_by_mst: dict[str, list[dict[str, Any]]] = tax_inv_snapshot["sku_positive_by_mst"]

    def _fmt_qty(v: float) -> str:
        r = round(float(v), 4)
        return str(int(r)) if r == int(r) else f"{r:g}"

    # Ưu tiên FIFO theo ngày đơn hàng cũ nhất trước
    ordered = sorted(
        groups,
        key=lambda g: (
            min(g.get("order_dates") or ["9999-12-31"]),
            g.get("company_code") or "ZZZ",
            g.get("group_key") or "",
        ),
    )

    eligible: list[dict[str, Any]] = []
    shortage: list[tuple[dict[str, Any], list[str]]] = []

    for grp in ordered:
        comp_mst = (grp.get("company_tax_code") or "").strip()

        if exclude_shortage_items:
            kept_items: list[dict[str, Any]] = []
            excluded_items: list[dict[str, Any]] = []
            excluded_reasons: list[str] = []

            for it in grp.get("items") or []:
                inv_sku_upper = (
                    (it.get("product_code") or it.get("source_product_code") or "").strip().upper()
                )
                qty_val = round(float(it.get("quantity") or 0.0), 4)
                unit_name = str(it.get("unit_name") or "")

                if it.get("is_missing_info") or not it.get("is_registered", True):
                    reason = (
                        f"Loại SP {inv_sku_upper or it.get('product_name', '?')}: "
                        f"thiếu thông tin đăng ký / chưa gán SP XHĐ."
                    )
                    excluded_reasons.append(reason)
                    excluded_items.append(
                        {
                            "product_code": it.get("product_code") or it.get("source_product_code") or "",
                            "product_name": it.get("product_name") or "",
                            "quantity": qty_val,
                            "unit_name": unit_name,
                            "reason": reason,
                        }
                    )
                    continue

                if comp_mst and inv_sku_upper and qty_val > 0:
                    sku_key = (comp_mst, inv_sku_upper)
                    avail_qty = round(float(tax_balance_lookup.get(sku_key, 0.0)), 4)
                    projected = round(avail_qty - qty_val, 4)
                    if projected < -1e-6:
                        others = [
                            f"{x['tax_code']} (+{_fmt_qty(x['balance_qty'])})"
                            for x in sku_positive_by_mst.get(inv_sku_upper, [])
                            if x["tax_code"] != comp_mst
                        ]
                        other_hint = f" | MST khác đang tồn: {', '.join(others[:2])}" if others else ""
                        reason = (
                            f"Loại SP thiếu tồn thuế MST {comp_mst} - SP {inv_sku_upper}: "
                            f"tồn {_fmt_qty(avail_qty)}, cần {_fmt_qty(qty_val)} {unit_name} "
                            f"(thiếu {_fmt_qty(abs(projected))}){other_hint}"
                        )
                        excluded_reasons.append(reason)
                        excluded_items.append(
                            {
                                "product_code": inv_sku_upper,
                                "product_name": it.get("product_name") or "",
                                "quantity": qty_val,
                                "unit_name": unit_name,
                                "reason": reason,
                            }
                        )
                        continue
                    tax_balance_lookup[sku_key] = projected

                kept_copy = dict(it)
                kept_copy["line_number"] = len(kept_items) + 1
                kept_items.append(kept_copy)

            if not kept_items:
                shortage.append(
                    (
                        grp,
                        excluded_reasons
                        or ["Không còn sản phẩm đủ thông tin / đủ tồn kho thuế để xuất hóa đơn."],
                    )
                )
                continue

            new_before_tax = round(sum(float(x.get("amount_before_tax") or 0.0) for x in kept_items), 2)
            new_vat = round(sum(float(x.get("vat_amount") or 0.0) for x in kept_items), 2)
            new_total = round(sum(float(x.get("total_amount") or 0.0) for x in kept_items), 2)
            updated_grp = dict(grp)
            updated_grp["items"] = kept_items
            updated_grp["item_count"] = len(kept_items)
            updated_grp["subtotal_before_tax"] = new_before_tax
            updated_grp["vat_amount"] = new_vat
            updated_grp["total_payment"] = new_total
            updated_grp["require_bank_transfer"] = new_total >= 20_000_000.0
            updated_grp["excluded_items"] = excluded_items
            updated_grp["excluded_item_count"] = len(excluded_items)
            updated_grp["excluded_item_reasons"] = excluded_reasons
            eligible.append(updated_grp)
            continue

        group_sku_needed: dict[tuple[str, str], float] = defaultdict(float)
        group_sku_unit: dict[tuple[str, str], str] = {}

        if comp_mst:
            for it in grp.get("items") or []:
                if not it.get("is_registered", True):
                    continue
                inv_sku_upper = (
                    (it.get("product_code") or it.get("source_product_code") or "").strip().upper()
                )
                if not inv_sku_upper:
                    continue
                qty_val = round(float(it.get("quantity") or 0.0), 4)
                if qty_val <= 0:
                    continue
                group_sku_needed[(comp_mst, inv_sku_upper)] += qty_val
                group_sku_unit[(comp_mst, inv_sku_upper)] = str(it.get("unit_name") or "")

        reasons: list[str] = []
        for sku_key, total_needed in group_sku_needed.items():
            avail_qty = round(float(tax_balance_lookup.get(sku_key, 0.0)), 4)
            projected = round(avail_qty - total_needed, 4)
            if projected < -1e-6:
                inv_sku_upper = sku_key[1]
                others = [
                    f"{x['tax_code']} (+{_fmt_qty(x['balance_qty'])})"
                    for x in sku_positive_by_mst.get(inv_sku_upper, [])
                    if x["tax_code"] != comp_mst
                ]
                other_hint = f" | MST khác đang tồn: {', '.join(others[:2])}" if others else ""
                reasons.append(
                    f"Thiếu tồn thuế MST {comp_mst} - SP {inv_sku_upper}: "
                    f"tồn {_fmt_qty(avail_qty)}, cần {_fmt_qty(total_needed)} "
                    f"{group_sku_unit.get(sku_key, '')} (thiếu {_fmt_qty(abs(projected))}){other_hint}"
                )

        if reasons:
            # All-or-Nothing: Không trừ tồn của nhóm bị loại để nhường tồn cho nhóm phía sau
            shortage.append((grp, reasons))
        else:
            # Đủ tồn toàn bộ SKU -> trừ lũy kế và đưa vào danh sách xuất Excel
            for sku_key, total_needed in group_sku_needed.items():
                tax_balance_lookup[sku_key] = round(
                    tax_balance_lookup.get(sku_key, 0.0) - total_needed, 4
                )
            eligible.append(grp)

    return eligible, shortage

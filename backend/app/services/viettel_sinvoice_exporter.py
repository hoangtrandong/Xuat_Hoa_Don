from io import BytesIO
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
from collections import defaultdict
from sqlalchemy.orm import Session, selectinload
from sqlalchemy import select, func

import xlrd
from xlutils.copy import copy

from app.models.vinamilk import VinamilkOrderSnapshot
from app.services.vinamilk_customer_code import normalize_vinamilk_customer_code
from app.models.product import CqtProductMapping, DistributorProduct
from app.models.customer import Customer
from app.models.multi_tenant_invoice import Distributor


TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "templates" / "viettel_sinvoice_template.xls"


def export_orders_to_viettel_sinvoice(
    db: Session,
    order_numbers: List[str],
    mode: str = "AGGREGATED",  # "AGGREGATED" (Gom đơn bán lẻ) hoặc "SEPARATE" (Xuất riêng từng đơn)
    default_tax: int = 8,
    custom_note: str = "",
    distributor_id: Optional[int] = None,
) -> BytesIO:
    """Xuất file Excel theo đúng định dạng mẫu của Viettel S-Invoice (C26TTD)."""
    if not TEMPLATE_PATH.exists():
        raise FileNotFoundError(f"Không tìm thấy file mẫu Viettel S-Invoice tại {TEMPLATE_PATH}")

    # 1. Truy vấn các dòng đơn hàng
    clean_order_numbers = [str(num).strip() for num in order_numbers if str(num).strip()]
    if not clean_order_numbers:
        raise ValueError("Danh sách số đơn hàng không được để trống.")

    snapshots = db.scalars(
        select(VinamilkOrderSnapshot)
        .where(VinamilkOrderSnapshot.order_number.in_(clean_order_numbers))
        .order_by(VinamilkOrderSnapshot.order_number.asc(), VinamilkOrderSnapshot.id.asc())
    ).all()

    if not snapshots:
        raise ValueError("Không tìm thấy dữ liệu cho các số đơn hàng đã chọn.")

    # 2. Xây dựng bảng tra cứu sản phẩm (ưu tiên DistributorProduct kèm InvoiceProduct -> CqtProductMapping)
    prod_info_map: Dict[str, Tuple[str, str, Optional[str]]] = {}
    for cm in db.scalars(
        select(CqtProductMapping).options(selectinload(CqtProductMapping.invoice_product))
    ).all():
        sku_u = (cm.cqt_sku or "").strip().upper()
        if not sku_u:
            continue
        inv_p = cm.invoice_product
        code_out = (inv_p.code if inv_p else cm.cqt_sku).strip()
        name_out = (inv_p.name if inv_p else (cm.invoice_name_override or cm.cqt_name or sku_u)).strip()
        unit_out = (inv_p.unit_name if inv_p else (cm.invoice_unit_name or cm.cqt_unit)) or None
        prod_info_map.setdefault(sku_u, (code_out, name_out, unit_out))

    for dp in db.scalars(
        select(DistributorProduct)
        .options(selectinload(DistributorProduct.invoice_product))
        .order_by(DistributorProduct.id.asc())
    ).all():
        sku_u = (dp.distributor_sku or "").strip().upper()
        if not sku_u:
            continue
        inv_p = dp.invoice_product
        code_out = (inv_p.code if inv_p else (dp.invoice_product_code or dp.distributor_sku)).strip()
        name_out = (inv_p.name if inv_p else (dp.invoice_product_name or dp.distributor_product_name or sku_u)).strip()
        unit_out = (inv_p.unit_name if inv_p else dp.unit) or None
        prod_info_map[sku_u] = (code_out, name_out, unit_out)

    # 3. Tra cứu thông tin Nhà phân phối & Khách hàng để lấy địa chỉ động (tránh hardcode)
    dist_obj = db.get(Distributor, distributor_id) if distributor_id else None
    if not dist_obj and snapshots:
        first_raw = snapshots[0].raw_payload or {}
        dist_code = str(first_raw.get("Mã NPP") or "").strip().upper()
        if dist_code:
            dist_obj = db.scalar(select(Distributor).where(func.upper(Distributor.code) == dist_code))
    dist_address = (dist_obj.address or "").strip() if dist_obj else ""

    cust_codes: set[str] = set()
    for snap in snapshots:
        if snap.customer_code:
            cust_codes.add(snap.customer_code.strip().upper())
            raw = snap.raw_payload or {}
            raw_sup = str(raw.get("Nguồn đồng bộ") or raw.get("Nhà cung cấp") or "VINAMILK")
            norm = normalize_vinamilk_customer_code(snap.customer_code, raw_sup)
            if norm:
                cust_codes.add(norm.strip().upper())

    customer_map: Dict[str, Customer] = {}
    if cust_codes:
        cust_list = db.scalars(
            select(Customer)
            .options(selectinload(Customer.addresses))
            .where(Customer.code.in_(cust_codes))
        ).all()
        for c in cust_list:
            if c.code:
                customer_map[c.code.strip().upper()] = c

    # 4. Mở template Viettel S-Invoice
    rb = xlrd.open_workbook(str(TEMPLATE_PATH), formatting_info=True)
    wb = copy(rb)
    ws = wb.get_sheet(0)

    # Xóa sạch dòng dữ liệu mẫu (dòng 11 - index 10) của file template Viettel
    for c in range(45):
        ws.write(10, c, "")

    def _extract_promo_name(raw_dict: Dict[str, Any], supplier_str: str) -> str:
        p_code = str(raw_dict.get("Mã CTKM") or raw_dict.get("promotionCode") or "").strip()
        p_name = str(raw_dict.get("Tên CTKM") or raw_dict.get("promotionName") or "").strip()
        sup_u = supplier_str.strip().upper()
        if ("GAUDO" in sup_u or "GAU_DO" in sup_u or "ASIAFOODS" in sup_u or "GẤU ĐỎ" in sup_u) and p_code and not p_name:
            return p_code
        return p_name

    def _extract_gross_and_discount(raw_dict: Dict[str, Any], qty_val: float) -> Tuple[float, float]:
        disc = float(raw_dict.get("Số tiền CK") or raw_dict.get("discountAmount") or 0.0)
        net_field = float(raw_dict.get("Thành tiền") or 0.0)
        gross_field = float(raw_dict.get("Giá trị") or raw_dict.get("amount") or raw_dict.get("totalValue") or 0.0)
        price_val = float(raw_dict.get("Giá bán") or raw_dict.get("unitPrice") or raw_dict.get("price") or 0.0)
        if gross_field > 0:
            gross_amt = round(gross_field, 2)
        elif net_field > 0:
            gross_amt = round(net_field + disc, 2) if disc > 0 else round(net_field, 2)
        else:
            gross_amt = round(qty_val * price_val, 2)
        return gross_amt, round(disc, 2)

    start_row = 10  # Dòng 11 trong Excel (0-indexed: 10)
    current_row = start_row

    if mode == "AGGREGATED":
        # =========================================================================
        # CHẾ ĐỘ GOM ĐƠN TỰ ĐỘNG CHO KHÁCH LẺ (N ĐƠN -> 1 HÓA ĐƠN TỔNG)
        # =========================================================================
        aggregated_items: Dict[Tuple[str, bool], Dict[str, Any]] = defaultdict(lambda: {
            "item_code": "",
            "item_name": "",
            "item_unit": "",
            "quantity": 0.0,
            "amount_before_tax": 0.0,
            "is_promo": False,
            "promo_names": [],
        })

        all_order_nums: set[str] = set()
        total_discount_amt = 0.0
        discount_promo_names: List[str] = []

        for snap in snapshots:
            all_order_nums.add(snap.order_number)
            raw = snap.raw_payload or {}
            raw_sup = str(raw.get("Nguồn đồng bộ") or raw.get("Nhà cung cấp") or "VINAMILK")
            raw_code = (snap.product_code or "").strip().upper()
            info = prod_info_map.get(raw_code)

            cqt_sku = info[0] if info else raw_code
            cqt_name = info[1] if info else (snap.product_name or "Hàng hóa")
            cqt_unit = (info[2] if info else None) or raw.get("ĐVT") or "THUNG"
            promo_name = _extract_promo_name(raw, raw_sup)

            qty = float(raw.get("Số lượng") or raw.get("quantity") or 0.0)
            promo_qty = float(raw.get("Số lượng KM") or raw.get("promotionQuantity") or 0.0)

            if qty > 0:
                gross_amt, disc_amt = _extract_gross_and_discount(raw, qty)
                is_zero_promo = gross_amt <= 0
                agg_key = (cqt_sku, is_zero_promo)
                agg = aggregated_items[agg_key]
                agg["item_code"] = cqt_sku
                agg["item_name"] = cqt_name
                agg["item_unit"] = cqt_unit
                agg["quantity"] += qty
                agg["amount_before_tax"] += gross_amt
                agg["is_promo"] = is_zero_promo
                if promo_name and promo_name not in agg["promo_names"]:
                    agg["promo_names"].append(promo_name)
                if disc_amt > 0:
                    total_discount_amt += disc_amt
                    if promo_name and promo_name not in discount_promo_names:
                        discount_promo_names.append(promo_name)

            if promo_qty > 0:
                agg_key = (cqt_sku, True)
                agg = aggregated_items[agg_key]
                agg["item_code"] = cqt_sku
                agg["item_name"] = cqt_name
                agg["item_unit"] = cqt_unit
                agg["quantity"] += promo_qty
                agg["is_promo"] = True
                if promo_name and promo_name not in agg["promo_names"]:
                    agg["promo_names"].append(promo_name)

        group_label = ", ".join(sorted(all_order_nums)) if all_order_nums else "1"
        retail_address = dist_address or "Việt Nam"

        def _write_agg_common(row_idx: int) -> None:
            # Cột B (1): group -> Mã đơn hàng
            ws.write(row_idx, 1, group_label)
            # Cột D (3): buyerCode -> bỏ trống
            # Cột E (4): buyerName
            ws.write(row_idx, 4, "Người mua không lấy hóa đơn")
            # Cột F (5): buyerAddress
            ws.write(row_idx, 5, retail_address)
            # Cột Z (25): payMethod
            ws.write(row_idx, 25, "TM/CK")
            # Cột AA (26): payStatus -> để trống
            # Cột AB (27): currencyCode
            ws.write(row_idx, 27, "VND")
            # Cột AC (28): exchangeRate -> bỏ trống

        for item_data in aggregated_items.values():
            sku = item_data["item_code"]
            qty = item_data["quantity"]
            amount = round(item_data["amount_before_tax"], 2)
            unit_price = round(amount / qty, 2) if qty > 0 else 0.0
            is_promo_line = bool(item_data["is_promo"]) or unit_price <= 0

            _write_agg_common(current_row)
            # Cột AF (31): selection (1: hàng hóa, 5: khuyến mại / 0đ)
            ws.write(current_row, 31, "5" if is_promo_line else "1")
            # Cột AH (33): itemCode
            ws.write(current_row, 33, sku)
            # Cột AI (34): itemName
            ws.write(current_row, 34, item_data["item_name"])
            # Cột AJ (35): itemNote -> chỉ hiển thị Tên CTKM cho dòng hàng KM (và dòng CK bên dưới)
            if is_promo_line and item_data["promo_names"]:
                ws.write(current_row, 35, "; ".join(item_data["promo_names"]))
            # Cột AM (38): itemUnit
            ws.write(current_row, 38, item_data["item_unit"])
            # Cột AN (39): itemQuantity
            ws.write(current_row, 39, qty)
            # Cột AO (40): itemPrice
            ws.write(current_row, 40, unit_price)
            # Cột AP (41): amountBeforeTax
            ws.write(current_row, 41, amount)
            # Cột AQ (42): taxPercentage -> toàn bộ 8%
            ws.write(current_row, 42, "8")
            # Cột AR (43): taxAmount & Cột AS (44): invoiceNote -> bỏ không hiển thị

            current_row += 1

        if round(total_discount_amt, 2) > 0:
            _write_agg_common(current_row)
            ws.write(current_row, 31, "3")
            ws.write(current_row, 33, "CK")
            ws.write(current_row, 34, "Chiết khấu thương mại")
            if discount_promo_names:
                ws.write(current_row, 35, "; ".join(discount_promo_names))
            ws.write(current_row, 41, round(total_discount_amt, 2))
            ws.write(current_row, 42, "8")
            current_row += 1

    else:
        # =========================================================================
        # CHẾ ĐỘ XUẤT RIÊNG TỪNG ĐƠN (MỖI ĐƠN LÀ 1 GROUP HÓA ĐƠN RIÊNG)
        # =========================================================================
        orders_dict: Dict[str, List[VinamilkOrderSnapshot]] = defaultdict(list)
        for snap in snapshots:
            orders_dict[snap.order_number].append(snap)

        for order_num, order_snaps in orders_dict.items():
            first_snap = order_snaps[0]
            raw_first = first_snap.raw_payload or {}

            raw_sup = str(raw_first.get("Nguồn đồng bộ") or raw_first.get("Nhà cung cấp") or "VINAMILK")
            buyer_code_lookup = normalize_vinamilk_customer_code(first_snap.customer_code, raw_sup) or ""
            buyer_name = (first_snap.customer_name or "").strip() or "Khách hàng"
            buyer_tax = str(raw_first.get("Mã số thuế") or "").strip()

            # Phân giải địa chỉ động từ Snapshot -> Customer -> Distributor
            cust_obj = (
                customer_map.get(buyer_code_lookup.upper())
                if buyer_code_lookup
                else None
            ) or customer_map.get((first_snap.customer_code or "").strip().upper())
            buyer_addr = str(raw_first.get("Địa chỉ") or raw_first.get("customerAddress") or "").strip()
            if not buyer_addr and cust_obj:
                if cust_obj.addresses:
                    buyer_addr = cust_obj.addresses[0].address or ""
                elif cust_obj.address:
                    buyer_addr = cust_obj.address or ""
            if not buyer_addr:
                buyer_addr = dist_address or "Việt Nam"

            buyer_phone = str(raw_first.get("Số điện thoại") or "").strip()
            if not buyer_phone and cust_obj and cust_obj.phone:
                buyer_phone = cust_obj.phone.strip()

            if not buyer_tax and cust_obj and cust_obj.tax_code:
                buyer_tax = cust_obj.tax_code.strip()

            buyer_cccd = str(raw_first.get("CCCD") or "").strip()
            if not buyer_cccd and cust_obj and getattr(cust_obj, "citizen_id", None):
                buyer_cccd = (cust_obj.citizen_id or "").strip()

            def _write_sep_common(row_idx: int) -> None:
                # Cột B (1): group -> Mã đơn hàng
                ws.write(row_idx, 1, order_num)
                # Cột D (3): buyerCode -> bỏ trống
                ws.write(row_idx, 4, buyer_name)
                ws.write(row_idx, 5, buyer_addr)
                if buyer_phone:
                    ws.write(row_idx, 6, buyer_phone)
                if buyer_tax:
                    ws.write(row_idx, 8, buyer_tax)
                    ws.write(row_idx, 12, buyer_name)  # buyerLegalName
                elif buyer_cccd:
                    ws.write(row_idx, 10, "1")  # Loại giấy tờ: 1 = CCCD
                    ws.write(row_idx, 11, buyer_cccd)  # Số giấy tờ

                ws.write(row_idx, 25, "TM/CK")
                # Cột AA (26): payStatus -> để trống
                ws.write(row_idx, 27, "VND")
                # Cột AC (28): exchangeRate -> bỏ trống

            order_discount_total = 0.0
            order_disc_promo_names: List[str] = []

            for snap in order_snaps:
                raw = snap.raw_payload or {}
                snap_sup = str(raw.get("Nguồn đồng bộ") or raw.get("Nhà cung cấp") or raw_sup)
                raw_code = (snap.product_code or "").strip().upper()
                info = prod_info_map.get(raw_code)

                cqt_sku = info[0] if info else raw_code
                cqt_name = info[1] if info else (snap.product_name or "Hàng hóa")
                cqt_unit = (info[2] if info else None) or raw.get("ĐVT") or "THUNG"
                promo_name = _extract_promo_name(raw, snap_sup)

                qty = float(raw.get("Số lượng") or raw.get("quantity") or 0.0)
                promo_qty = float(raw.get("Số lượng KM") or raw.get("promotionQuantity") or 0.0)

                if qty > 0:
                    gross_amt, disc_amt = _extract_gross_and_discount(raw, qty)
                    unit_price = round(gross_amt / qty, 2) if qty > 0 else 0.0
                    is_promo_line = unit_price <= 0

                    _write_sep_common(current_row)
                    ws.write(current_row, 31, "5" if is_promo_line else "1")
                    ws.write(current_row, 33, cqt_sku)
                    ws.write(current_row, 34, cqt_name)
                    if is_promo_line and promo_name:
                        ws.write(current_row, 35, promo_name)
                    ws.write(current_row, 38, cqt_unit)
                    ws.write(current_row, 39, qty)
                    ws.write(current_row, 40, unit_price)
                    ws.write(current_row, 41, gross_amt)
                    ws.write(current_row, 42, "8")
                    current_row += 1

                    if disc_amt > 0:
                        order_discount_total += disc_amt
                        if promo_name and promo_name not in order_disc_promo_names:
                            order_disc_promo_names.append(promo_name)

                if promo_qty > 0:
                    _write_sep_common(current_row)
                    ws.write(current_row, 31, "5")
                    ws.write(current_row, 33, cqt_sku)
                    ws.write(current_row, 34, cqt_name)
                    if promo_name:
                        ws.write(current_row, 35, promo_name)
                    ws.write(current_row, 38, cqt_unit)
                    ws.write(current_row, 39, promo_qty)
                    ws.write(current_row, 40, 0.0)
                    ws.write(current_row, 41, 0.0)
                    ws.write(current_row, 42, "8")
                    current_row += 1

            if round(order_discount_total, 2) > 0:
                _write_sep_common(current_row)
                ws.write(current_row, 31, "3")
                ws.write(current_row, 33, "CK")
                ws.write(current_row, 34, "Chiết khấu thương mại")
                if order_disc_promo_names:
                    ws.write(current_row, 35, "; ".join(order_disc_promo_names))
                ws.write(current_row, 41, round(order_discount_total, 2))
                ws.write(current_row, 42, "8")
                current_row += 1

    out = BytesIO()
    wb.save(out)
    out.seek(0)
    return out

    out = BytesIO()
    wb.save(out)
    out.seek(0)
    return out

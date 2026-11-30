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
from app.models.product import Product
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

    # 2. Xây dựng bảng tra cứu sản phẩm SKU CQT theo npp_code hoặc sku
    prod_map: Dict[str, Product] = {}
    all_products = db.scalars(select(Product)).all()
    for p in all_products:
        if p.sku:
            prod_map[p.sku.strip().upper()] = p
        if p._npp_code:
            prod_map[p._npp_code.strip().upper()] = p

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

    start_row = 10  # Dòng 11 trong Excel (0-indexed: 10)
    current_row = start_row

    if mode == "AGGREGATED":
        # =========================================================================
        # CHẾ ĐỘ GOM ĐƠN TỰ ĐỘNG CHO KHÁCH LẺ (N ĐƠN -> 1 HÓA ĐƠN TỔNG)
        # =========================================================================
        # Gom nhóm theo (sku, thuế suất) để không bị trộn lẫn hàng 8% và 10%
        aggregated_items: Dict[Tuple[str, float], Dict[str, Any]] = defaultdict(lambda: {
            "item_code": "",
            "item_name": "",
            "item_unit": "",
            "quantity": 0.0,
            "amount_before_tax": 0.0,
            "unit_price": 0.0,
            "tax_percentage": float(default_tax),
        })

        all_order_nums = set()
        for snap in snapshots:
            all_order_nums.add(snap.order_number)
            raw = snap.raw_payload or {}
            raw_code = (snap.product_code or "").strip().upper()
            prod = prod_map.get(raw_code)

            cqt_sku = prod.sku if prod else raw_code
            cqt_name = prod.name if prod else (snap.product_name or "Hàng hóa")
            cqt_unit = (prod.unit.name if (prod and prod.unit) else None) or raw.get("ĐVT") or "THUNG"

            # Xác định thuế suất thực tế của sản phẩm
            raw_tax = raw.get("Thuế suất") or raw.get("vatRate")
            if raw_tax is not None:
                try:
                    tax_pct = float(str(raw_tax).replace("%", "").strip())
                except (ValueError, TypeError):
                    tax_pct = float(prod.vat_rate) if (prod and prod.vat_rate is not None) else float(default_tax)
            else:
                tax_pct = float(prod.vat_rate) if (prod and prod.vat_rate is not None) else float(default_tax)

            # Số lượng và đơn giá
            qty = float(raw.get("Số lượng") or raw.get("quantity") or 1.0)
            amount = float(raw.get("Thành tiền") or raw.get("amount") or 0.0)
            if amount <= 0:
                price = float(raw.get("Giá bán") or raw.get("price") or 0.0)
                amount = round(qty * price, 2)

            agg_key = (cqt_sku, tax_pct)
            agg = aggregated_items[agg_key]
            agg["item_code"] = cqt_sku
            agg["item_name"] = cqt_name
            agg["item_unit"] = cqt_unit
            agg["quantity"] += qty
            agg["amount_before_tax"] += amount
            agg["tax_percentage"] = tax_pct

        note_text = custom_note.strip() or f"Bán lẻ hàng hóa gom theo bảng kê các đơn hàng DMS: {', '.join(sorted(all_order_nums))}"
        retail_address = dist_address or "Việt Nam"

        for idx, item_data in enumerate(aggregated_items.values(), start=1):
            sku = item_data["item_code"]
            qty = item_data["quantity"]
            amount = item_data["amount_before_tax"]
            unit_price = round(amount / qty, 2) if qty > 0 else 0.0
            tax_pct = item_data["tax_percentage"]
            tax_amt = round(amount * tax_pct / 100.0, 2)
            tax_pct_str = str(int(tax_pct)) if tax_pct.is_integer() else str(tax_pct)

            # Cột B (1): group
            ws.write(current_row, 1, "1")
            # Cột D (3): buyerCode
            ws.write(current_row, 3, "KHACH_LE")
            # Cột E (4): buyerName
            ws.write(current_row, 4, "Người mua không lấy hóa đơn")
            # Cột F (5): buyerAddress - lấy địa chỉ động của Nhà phân phối
            ws.write(current_row, 5, retail_address)
            # Cột Z (25): payMethod
            ws.write(current_row, 25, "TM/CK")
            # Cột AA (26): payStatus
            ws.write(current_row, 26, "1")
            # Cột AB (27): currencyCode
            ws.write(current_row, 27, "VND")
            # Cột AC (28): exchangeRate
            ws.write(current_row, 28, 1)
            # Cột AF (31): selection
            ws.write(current_row, 31, "1")
            # Cột AH (33): itemCode
            ws.write(current_row, 33, sku)
            # Cột AI (34): itemName
            ws.write(current_row, 34, item_data["item_name"])
            # Cột AM (38): itemUnit
            ws.write(current_row, 38, item_data["item_unit"])
            # Cột AN (39): itemQuantity
            ws.write(current_row, 39, qty)
            # Cột AO (40): itemPrice
            ws.write(current_row, 40, unit_price)
            # Cột AP (41): amountBeforeTax
            ws.write(current_row, 41, amount)
            # Cột AQ (42): taxPercentage
            ws.write(current_row, 42, tax_pct_str)
            # Cột AR (43): taxAmount
            ws.write(current_row, 43, tax_amt)
            # Cột AS (44): invoiceNote
            ws.write(current_row, 44, note_text)

            current_row += 1

    else:
        # =========================================================================
        # CHẾ ĐỘ XUẤT RIÊNG TỪNG ĐƠN (MỖI ĐƠN LÀ 1 GROUP HÓA ĐƠN RIÊNG)
        # =========================================================================
        orders_dict: Dict[str, List[VinamilkOrderSnapshot]] = defaultdict(list)
        for snap in snapshots:
            orders_dict[snap.order_number].append(snap)

        group_num = 1
        for order_num, order_snaps in orders_dict.items():
            first_snap = order_snaps[0]
            raw_first = first_snap.raw_payload or {}

            raw_sup = str(raw_first.get("Nguồn đồng bộ") or raw_first.get("Nhà cung cấp") or "VINAMILK")
            buyer_code = normalize_vinamilk_customer_code(first_snap.customer_code, raw_sup) or "KH_LE"
            buyer_name = (first_snap.customer_name or "").strip() or "Khách hàng"
            buyer_tax = (raw_first.get("Mã số thuế") or "").strip()

            # Phân giải địa chỉ động từ Snapshot -> Customer -> Distributor
            cust_obj = customer_map.get(buyer_code.upper()) or customer_map.get((first_snap.customer_code or "").strip().upper())
            buyer_addr = (raw_first.get("Địa chỉ") or raw_first.get("customerAddress") or "").strip()
            if not buyer_addr and cust_obj:
                if cust_obj.addresses:
                    buyer_addr = cust_obj.addresses[0].address or ""
                elif cust_obj.address:
                    buyer_addr = cust_obj.address or ""
            if not buyer_addr:
                buyer_addr = dist_address or "Việt Nam"

            buyer_phone = (raw_first.get("Số điện thoại") or "").strip()
            if not buyer_phone and cust_obj and cust_obj.phone:
                buyer_phone = cust_obj.phone.strip()

            if not buyer_tax and cust_obj and cust_obj.tax_code:
                buyer_tax = cust_obj.tax_code.strip()

            order_note = custom_note.strip() or f"Đơn hàng DMS số {order_num}"

            for snap in order_snaps:
                raw = snap.raw_payload or {}
                raw_code = (snap.product_code or "").strip().upper()
                prod = prod_map.get(raw_code)

                cqt_sku = prod.sku if prod else raw_code
                cqt_name = prod.name if prod else (snap.product_name or "Hàng hóa")
                cqt_unit = (prod.unit.name if (prod and prod.unit) else None) or raw.get("ĐVT") or "THUNG"

                qty = float(raw.get("Số lượng") or raw.get("quantity") or 1.0)
                amount = float(raw.get("Thành tiền") or raw.get("amount") or 0.0)
                if amount <= 0:
                    price = float(raw.get("Giá bán") or raw.get("price") or 0.0)
                    amount = round(qty * price, 2)
                unit_price = round(amount / qty, 2) if qty > 0 else 0.0

                raw_tax = raw.get("Thuế suất") or raw.get("vatRate")
                if raw_tax is not None:
                    try:
                        tax_pct = float(str(raw_tax).replace("%", "").strip())
                    except (ValueError, TypeError):
                        tax_pct = float(prod.vat_rate) if (prod and prod.vat_rate is not None) else float(default_tax)
                else:
                    tax_pct = float(prod.vat_rate) if (prod and prod.vat_rate is not None) else float(default_tax)

                tax_amt = round(amount * tax_pct / 100.0, 2)
                tax_pct_str = str(int(tax_pct)) if tax_pct.is_integer() else str(tax_pct)

                # Ghi dòng
                ws.write(current_row, 1, str(group_num))
                ws.write(current_row, 3, buyer_code)
                ws.write(current_row, 4, buyer_name)
                ws.write(current_row, 5, buyer_addr)
                if buyer_phone:
                    ws.write(current_row, 6, buyer_phone)
                if buyer_tax:
                    ws.write(current_row, 8, buyer_tax)
                    ws.write(current_row, 12, buyer_name)  # buyerLegalName

                ws.write(current_row, 25, "TM/CK")
                ws.write(current_row, 26, "1")
                ws.write(current_row, 27, "VND")
                ws.write(current_row, 28, 1)
                ws.write(current_row, 31, "1")
                ws.write(current_row, 33, cqt_sku)
                ws.write(current_row, 34, cqt_name)
                ws.write(current_row, 38, cqt_unit)
                ws.write(current_row, 39, qty)
                ws.write(current_row, 40, unit_price)
                ws.write(current_row, 41, amount)
                ws.write(current_row, 42, tax_pct_str)
                ws.write(current_row, 43, tax_amt)
                ws.write(current_row, 44, order_note)

                current_row += 1

            group_num += 1

    out = BytesIO()
    wb.save(out)
    out.seek(0)
    return out

    out = BytesIO()
    wb.save(out)
    out.seek(0)
    return out

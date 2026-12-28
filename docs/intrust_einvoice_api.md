# Tài liệu Tích hợp API Hóa đơn Điện tử Trực tiếp (IntrustDSS E-Invoice)

> **Base URL (Dev/Sandbox):** `https://api-deveinvoice.intrustdss.xyz/public`

---

## Luồng duyệt hóa đơn trong DMS

- **Tạo nháp duyệt DMS** chỉ lưu bản nháp và payload tại DMS; thao tác này chưa gọi Intrust và chưa tạo hóa đơn trên cổng.
- Sau khi kiểm tra thông tin và PDF xem trước trong Lịch sử hóa đơn, người có quyền phát hành có thể gửi đúng payload đã lưu tới `POST /v1/exportInvoice`. DMS giữ nguyên `other_id` để đối soát và không dựng lại nội dung hóa đơn.
- Nếu kết quả gửi không rõ ràng, DMS chuyển hóa đơn sang trạng thái cần đối soát theo `other_id`. Không gửi lại trước khi kiểm tra Intrust; DMS sẽ không tự động phát hành lại hóa đơn chưa xác định kết quả.
- `POST /v1/exportInvoiceDraft` tạo hóa đơn ghi tạm trên Intrust. Tài liệu API này không mô tả thao tác nâng cấp hóa đơn ghi tạm thành hóa đơn phát hành, vì vậy không dùng ghi tạm Intrust như bước duyệt nội bộ.

---

## I. Thông điệp HTTP Request

Các phương thức HTTP được sử dụng: `POST`, `GET`…

### Headers chung

| Header | Giá trị | Ghi chú |
| --- | --- | --- |
| `Content-Type` | `application/json; charset=UTF-8` | Bắt buộc |
| `taxcode` | `9999999999` | Mã số thuế của khách hàng (đơn vị xuất hóa đơn) |
| `Authorization` | `Bearer <access_token>` | Lấy `access_token` từ API `/v1/login` |

---

## II. Thông điệp HTTP Response

```json
{
  "status": "success|error",
  "code": "Mã trạng thái",
  "message": "Nội dung lỗi nếu có",
  "data": {}
}
```

- `status`: Trạng thái thành công (`success`) hoặc lỗi (`error`).
- `code`: Mã trạng thái (`IWS001`: thành công, `IWE001`..`IWE999`: lỗi — xem Phụ lục 7).
- `message`: Nội dung lỗi nếu có (VD: `Method Not Allowed`).
- `data`: Dữ liệu trả về nếu có.

---

## III. Định dạng Dữ liệu

| Ký hiệu | Ý nghĩa |
| --- | --- |
| `guid` | Kiểu uniqueidentifier |
| `a` | Kiểu chuỗi |
| `n` | Kiểu số |
| `an..10` | Chuỗi hoặc số, độ dài tối đa 10 ký tự |
| `n..2` | Số có độ dài tối đa 2 chữ số |
| `n..2,3` | Số tối đa 2 chữ số phần nguyên và tối đa 3 chữ số thập phân |
| `decimal(26,10)` | Số thập phân gồm 16 chữ số phần nguyên và tối đa 10 chữ số thập phân |
| `datetime` | `yyyy-mm-dd hh:mm:ss` hoặc `yyyy-mm-dd hh:mm:ss.ttt` |
| `date` | `yyyy-mm-dd` |
| `email` | Kiểu email |
| `boolean` | `true` / `false` |
| `required` | Dữ liệu bắt buộc (`1`: bắt buộc, `0`: không bắt buộc) |

---

## IV. Danh sách API

### 1. Đăng nhập (`POST /v1/login`)

- **Endpoint:** `https://api-deveinvoice.intrustdss.xyz/public/v1/login`
- **Ý nghĩa:** Đăng nhập tài khoản của khách hàng để lấy `access_token`.
- **Headers:** `Content-Type: application/json; charset=UTF-8`

#### Request
```json
{
  "tax_code": "9999999999",
  "username": "",
  "password": ""
}
```

#### Response `200`
```json
{
  "status": "success|error",
  "code": "Mã trạng thái",
  "message": "Nội dung lỗi nếu có",
  "data": {
    "access_token": "eyJ0eXAiOiJKV1...",
    "expires_in": 28800
  }
}
```

---

### 2. Lấy danh sách mẫu hóa đơn (`POST /v1/getTemplate`)

- **Endpoint:** `https://api-deveinvoice.intrustdss.xyz/public/v1/getTemplate`
- **Ý nghĩa:** Lấy danh sách mẫu hóa đơn và ký hiệu hóa đơn.
- **Headers:** `Content-Type`, `taxcode`, `Authorization: Bearer ...`

#### Response `200`
```json
{
  "status": "success|error",
  "code": "Mã trạng thái",
  "message": "Nội dung lỗi nếu có",
  "data": [
    {
      "template_code": "01BLP0-001",
      "invoice_series": "24E"
    },
    {
      "template_code": "1",
      "invoice_series": "C24MTT"
    }
  ]
}
```

---

### 3. Phát hành hóa đơn (`POST /v1/exportInvoice`)

- **Endpoint:** `https://api-deveinvoice.intrustdss.xyz/public/v1/exportInvoice`
- **Headers:** `Content-Type`, `taxcode`, `Authorization: Bearer ...`

#### Lưu ý khi điều chỉnh / thay thế hóa đơn
1. **Hóa đơn gốc có trên phần mềm:**
   - `adjustment_type`: `3`, `5`, `13`, hoặc `15`.
   - `origin_id`: ID hóa đơn gốc.
   - `doc_relate_symbol`: Số văn bản thỏa thuận 2 bên.
   - `doc_relate_date`: Ngày văn bản thỏa thuận 2 bên.
   - `destroy_reason`: Chi tiết lý do điều chỉnh, thay thế (không thay cho mã lý do).
   - `adjustment_reason_code`: Mã lý do theo Phụ lục XVII QĐ 1233 (bắt buộc, hệ thống không tự điền). Điều chỉnh: `1–5, 7–13`. Thay thế: `6, 13, 14`.
   - Riêng `adjustment_type = 5` cho HĐ gốc MTT có trên phần mềm: chỉ nhận mã `4` hoặc `5` nếu HĐ gốc lập từ `01/07/2026`, hoặc lập trước ngày đó và còn ở tình trạng Hóa đơn gốc.
   - Nội dung điều chỉnh, thay thế nằm trong `invoice_products`.
2. **Hóa đơn gốc không có trên phần mềm (HĐ giấy / ngoài hệ thống):**
   - Truyền thêm `is_outside_process` và object `invoice_origin`:
     - `relate_xml_type`: Trước `01/07/2026` chọn `1–4`; từ `01/07/2026` chọn `5` (NĐ 254/2026/NĐ-CP).
     - `relate_template_code`, `relate_invoice_series`, `relate_invoice_number`.
     - `relate_invoice_date`: Định dạng `YYYY-MM-DD HH:mm:ss`.
     - `relate_tax_code` (không bắt buộc): MST đơn vị lập HĐ gốc đã chia, tách, sáp nhập hoặc hợp nhất; có giá trị thì sinh `MSTCLQuan`.

#### Request
```json
{
  "invoice": {
    "other_id": "id hóa đơn được tạo ra từ phần mềm tích hợp",
    "template_code": "Ký hiệu mẫu số hóa đơn",
    "invoice_series": "Ký hiệu hóa đơn",
    "origin_id": "id hóa đơn gốc",
    "destroy_reason": "Lý do điều chỉnh, thay thế hóa đơn",
    "adjustment_type": "Trạng thái điều chỉnh hóa đơn",
    "adjustment_reason_code": "Bắt buộc khi adjustment_type = 3, 5, 13, 15. Điều chỉnh: 1–5, 7–13. Thay thế: 6, 13, 14.",
    "customer_object_code": "DOANH_NGHIEP | CA_NHAN",
    "business_location_code": "Mã địa điểm kinh doanh",
    "business_location_name": "Tên địa điểm kinh doanh",
    "business_location_address": "Địa chỉ địa điểm kinh doanh",
    "customer_name": "Tên khách hàng",
    "buyer_tax_code": "MST của bên mua",
    "buyer_name": "Tên người mua",
    "buyer_mobile": "Số điện thoại người mua",
    "buyer_email": "Địa chỉ email người mua",
    "buyer_address": "Địa chỉ người mua",
    "bank_name": "Tên ngân hàng thanh toán trong trường hợp chuyển khoản",
    "id_card": "CCCD (chỉ truyền khi hóa đơn là hóa đơn máy tính tiền)",
    "buyer_passport": "Hộ chiếu",
    "buyer_budgetary_unit_code": "Mã đơn vị quan hệ ngân sách",
    "payment_method_name": "Mã hình thức thanh toán",
    "payment_method_view_name": "Tên hình thức thanh toán",
    "note": "Ghi chú trên tờ hóa đơn",
    "amount": "Tổng tiền hàng chưa bao gồm thuế",
    "amount_discount": "Tổng tiền chiết khấu",
    "amount_vat5": "Tổng tiền thuế GTGT 5%",
    "amount_vat8": "Tổng tiền thuế GTGT 8%",
    "amount_vat10": "Tổng tiền thuế GTGT 10%",
    "amount_vatx": "Tổng tiền thuế GTGT đối với mặt hàng không chịu thuế",
    "amount_vat0": "Tổng tiền thuế GTGT 0%",
    "total_amount_product_vat5": "Tổng tiền hàng vat 5%",
    "total_amount_product_vat8": "Tổng tiền hàng vat 8%",
    "total_amount_product_vat10": "Tổng tiền hàng vat 10%",
    "total_amount_product_vatx": "Tổng tiền hàng đối với mặt hàng không chịu thuế",
    "total_amount_product_vat0": "Tổng tiền hàng vat 0%",
    "total_amount_product_vat_kkknt": "Tổng tiền hàng của mặt hàng không kê khai nộp thuế",
    "total_amount_product_vat_ktpvdc": "Tổng tiền hàng của mặt hàng không thuộc phạm vi điều chỉnh của Luật thuế",
    "total_amount_product_vat_ktgtt": "Tổng tiền hàng của mặt hàng không tính vào giá tính thuế GTGT",
    "amount_after_vat5": "Tổng tiền sau thuế vat 5%",
    "amount_after_vat8": "Tổng tiền sau thuế vat 8%",
    "amount_after_vat10": "Tổng tiền sau thuế vat 10%",
    "amount_after_vatx": "Tổng tiền sau thuế đối với mặt hàng không chịu thuế",
    "amount_after_vat0": "Tổng tiền sau thuế vat 0%",
    "amount_after_vat_kkknt": "Tổng tiền sau thuế của mặt hàng không kê khai nộp thuế",
    "amount_after_vat_ktpvdc": "Tổng tiền sau thuế của mặt hàng không thuộc phạm vi điều chỉnh của Luật thuế",
    "amount_after_vat_ktgtt": "Tổng tiền sau thuế của mặt hàng không tính vào giá tính thuế GTGT",
    "total_amount_vat": "Tổng tiền thuế",
    "amount_after_vat": "Tổng tiền sau thuế",
    "total_payment": "Tổng tiền thanh toán",
    "cash": "Tiền nhận (chỉ truyền khi hóa đơn là hóa đơn máy tính tiền)",
    "returns": "Tiền hoàn (chỉ truyền khi hóa đơn là hóa đơn máy tính tiền)",
    "currency_code": "Mã loại tiền",
    "currency_rate": "Tỷ giá tiền nguyên tệ",
    "currency_name": "Tên loại tiền (dùng cho vé điện tử muốn hiển thị loại tiền phía sau số tiền)",
    "export_place": "Nơi xuất hóa đơn",
    "export_address": "Địa chỉ xuất hóa đơn",
    "payment_expire": "Hạn thanh toán",
    "license_number": "Số tham chiếu",
    "the_order": "Số S/O",
    "is_resolution_43": "Hóa đơn có thuộc diện miễn giảm hay không (NQ43)",
    "sales_percentage": "Tỷ lệ phần trăm doanh thu (NQ43)",
    "money_resolution_43": "Số tiền miễn giảm (NQ43)",
    "is_outside_process": "Điều chỉnh/thay thế cho HĐ giấy hoặc HĐ không có trên phần mềm (true/false)",
    "invoice_origin": {
      "relate_xml_type": "Loại hóa đơn liên quan (Phụ lục 5)",
      "relate_template_code": "Mẫu số hóa đơn liên quan",
      "relate_invoice_series": "Ký hiệu hóa đơn liên quan",
      "relate_invoice_number": "Số hóa đơn liên quan",
      "relate_invoice_date": "Ngày hóa đơn liên quan (YYYY-MM-DD HH:mm:ss)",
      "relate_tax_code": "MST đơn vị lập HĐ gốc đã chia, tách, sáp nhập hoặc hợp nhất"
    },
    "invoice_products": [
      {
        "product_code": "Mã hàng hóa",
        "product_name": "Tên hàng hóa",
        "unit_code": "Mã đơn vị tính",
        "unit_name": "Tên đơn vị tính",
        "quantity": "Số lượng",
        "price": "Đơn giá",
        "vat": "% VAT",
        "discount": "% chiết khấu",
        "amount_discount": "Tổng tiền chiết khấu",
        "amount": "Tổng tiền",
        "amount_vat": "Tổng tiền thuế",
        "amount_after_vat": "Tổng tiền sau thuế",
        "view_order": "Số thứ tự hiển thị trên hóa đơn",
        "item_nature": "Tính chất hàng hóa",
        "extension": "Trường mở rộng cho hàng hóa (vé điện tử dạng string json)"
      }
    ]
  }
}
```

#### Schema (`invoice` & `invoice_products`)

| Dữ liệu đầu vào | Tên Field | Bắt buộc | Kiểu dữ liệu | Ghi chú |
| --- | --- | :---: | --- | --- |
| **invoice** | | | | |
| ID hóa đơn từ phần mềm tích hợp | `other_id` | 1 | `an..50` | |
| Ký hiệu mẫu số hóa đơn | `template_code` | 1 | `an..50` | |
| Ký hiệu hóa đơn | `invoice_series` | 1 | `an..50` | VD: `C21TVV` |
| ID hóa đơn gốc | `origin_id` | 0 | `guid` | Bắt buộc khi điều chỉnh/thay thế HĐ gốc có trên phần mềm |
| Mã lý do điều chỉnh/thay thế | `adjustment_reason_code` | 0 | `n..2` | Bắt buộc với `adjustment_type` = 3, 5, 13, 15. Điều chỉnh: 1–5, 7–13. Thay thế: 6, 13, 14 |
| Lý do điều chỉnh, thay thế | `destroy_reason` | 0 | `an..1000` | Dùng để gửi thông báo sai sót tự động lên CQT |
| Trạng thái điều chỉnh hóa đơn | `adjustment_type` | 1 | `n` | Xem Phụ lục 6 |
| Mã nhóm đối tượng khách hàng | `customer_object_code` | 0 | `an..50` | `DOANH_NGHIEP`: Doanh nghiệp, `CA_NHAN`: Cá nhân |
| Mã địa điểm kinh doanh | `business_location_code` | 0 | `an..14` | Nếu truyền 1 trong 3 trường địa điểm KD thì bắt buộc truyền đủ cả 3 |
| Tên địa điểm kinh doanh | `business_location_name` | 0 | `an..400` | |
| Địa chỉ địa điểm kinh doanh | `business_location_address` | 0 | `an..400` | |
| Tên khách hàng | `customer_name` | 0 | `an..500` | Bắt buộc nếu khách hàng là doanh nghiệp, tổ chức |
| MST của bên mua | `buyer_tax_code` | 0 | `an..50` | Bắt buộc nếu khách hàng là doanh nghiệp, tổ chức trong nước |
| Tên người mua | `buyer_name` | 0 | `an..500` | Bắt buộc nếu khách hàng là cá nhân |
| Số điện thoại người mua | `buyer_mobile` | 0 | `an..50` | |
| Địa chỉ email người mua | `buyer_email` | 0 | `email` | Danh sách email phân tách bởi dấu chấm phẩy `;` |
| Địa chỉ người mua | `buyer_address` | 1 | `an..500` | |
| Tên ngân hàng thanh toán | `bank_name` | 0 | `an..500` | Khi thanh toán bằng chuyển khoản |
| Số CCCD | `id_card` | 0 | `an..50` | |
| Hộ chiếu | `buyer_passport` | 0 | `an..50` | |
| Mã đơn vị quan hệ ngân sách | `buyer_budgetary_unit_code` | 0 | `an..7` | |
| Mã hình thức thanh toán | `payment_method_name` | 1 | `an..50` | Xem Phụ lục 2 |
| Tên hình thức thanh toán | `payment_method_view_name` | 1 | `an..300` | Xem Phụ lục 2 |
| Ghi chú trên tờ hóa đơn | `note` | 0 | `an..4000` | |
| Tổng tiền hàng chưa bao gồm thuế | `amount` | 0 | `decimal(26,10)` | |
| Tổng tiền chiết khấu | `amount_discount` | 0 | `decimal(26,10)` | |
| Tổng tiền thuế GTGT 5% / 8% / 10% / KCT / 0% | `amount_vat5`, `amount_vat8`, `amount_vat10`, `amount_vatx`, `amount_vat0` | 0 | `decimal(26,10)` | |
| Tổng tiền hàng theo từng mức VAT | `total_amount_product_vat5`, `...vat8`, `...vat10`, `...vatx`, `...vat0`, `...vat_kkknt`, `...vat_ktpvdc`, `...vat_ktgtt` | 0 | `decimal(26,10)` | |
| Tổng tiền sau thuế theo từng mức VAT | `amount_after_vat5`, `...vat8`, `...vat10`, `...vatx`, `...vat0`, `...vat_kkknt`, `...vat_ktpvdc`, `...vat_ktgtt` | 0 | `decimal(26,10)` | |
| Tổng tiền thuế | `total_amount_vat` | 0 | `decimal(26,10)` | |
| Tổng tiền sau thuế | `amount_after_vat` | 0 | `decimal(26,10)` | |
| Tổng tiền thanh toán | `total_payment` | 0 | `decimal(26,10)` | |
| Mã loại tiền | `currency_code` | 1 | `an..10` | `VND` hoặc `USD` |
| Tỷ giá tiền nguyên tệ | `currency_rate` | 0 | `n` | Bắt buộc nếu loại tiền là `USD` |
| Nơi xuất hóa đơn | `export_place` | 0 | `an..500` | |
| Địa chỉ xuất hóa đơn | `export_address` | 0 | `an..500` | |
| Hạn thanh toán | `payment_expire` | 0 | `an..500` | |
| Số tham chiếu | `license_number` | 0 | `an..100` | |
| Số SO | `the_order` | 0 | `an..100` | |
| Thuộc diện miễn giảm NQ43 | `is_resolution_43` | 0 | `n` | `1`: có, `0`: không |
| Tỷ lệ % doanh thu (NQ43) | `sales_percentage` | 0 | `n` | Xem Phụ lục 3 |
| Số tiền miễn giảm (NQ43) | `money_resolution_43` | 0 | `decimal(26,10)` | |
| Điều chỉnh/thay thế HĐ ngoài phần mềm | `is_outside_process` | 0 | `boolean` | `1`: HĐ giấy/ngoài PM, `0`: có trên PM |
| Loại hóa đơn liên quan | `invoice_origin.relate_xml_type` | 0 | `n` | Trước 01/07/2026: 1–4; từ 01/07/2026: 5 |
| Mẫu số HĐ liên quan | `invoice_origin.relate_template_code` | 0 | `an..50` | |
| Ký hiệu HĐ liên quan | `invoice_origin.relate_invoice_series` | 0 | `an..50` | |
| Số HĐ liên quan | `invoice_origin.relate_invoice_number` | 0 | `an..10` | |
| Ngày HĐ liên quan | `invoice_origin.relate_invoice_date` | 0 | `datetime` | VD: `2026-11-05 00:00:00` |
| MST có liên quan | `invoice_origin.relate_tax_code` | 0 | `an..14` | Chỉ truyền khi `is_outside_process = 1` |
| **invoice_products[]** | | | | |
| Mã hàng hóa | `product_code` | 0 | `an..100` | |
| Tên hàng hóa | `product_name` | 1 | `an..1000` | |
| Mã đơn vị tính | `unit_code` | 0 | `an..50` | |
| Tên đơn vị tính | `unit_name` | 0 | `an..300` | |
| Số lượng | `quantity` | 0 | `decimal(26,10)` | |
| Đơn giá | `price` | 0 | `decimal(26,10)` | |
| % VAT | `vat` | 0 | `an..50` | Xem Phụ lục 4. Bắt buộc nếu không phải dòng diễn giải. Nhận số (`10`) hoặc chuỗi (`"10"`, `"KTPVDC"`) |
| % chiết khấu | `discount` | 0 | `decimal(26,10)` | |
| Tổng tiền chiết khấu | `amount_discount` | 0 | `decimal(26,10)` | |
| Tổng tiền | `amount` | 0 | `decimal(26,10)` | Bắt buộc nếu không phải dòng diễn giải |
| Tổng tiền thuế | `amount_vat` | 0 | `decimal(26,10)` | |
| Tổng tiền sau thuế | `amount_after_vat` | 0 | `decimal(26,10)` | |
| Thứ tự hiển thị | `view_order` | 0 | `n` | |
| Tính chất hàng hóa | `item_nature` | 1 | `n` | `1`: Hàng hóa thường, `2`: Khuyến mãi, `3`: Chiết khấu thương mại, `4`: Diễn giải |

#### Response `200`
```json
{
  "status": "success|error",
  "code": "Mã trạng thái",
  "message": "Nội dung lỗi nếu có",
  "data": {
    "id": "id hóa đơn",
    "other_id": "id hóa đơn được tạo ra từ phần mềm tích hợp",
    "invoice_number": "Số hóa đơn",
    "invoice_date": "Ngày xuất hóa đơn (datetime)",
    "template_code": "Mẫu số",
    "invoice_series": "Ký hiệu",
    "verify_code": "Mã tra cứu hóa đơn trên cổng",
    "link_pdf_file": "link download file hóa đơn trên cổng",
    "adjustment_type": "Trạng thái điều chỉnh hóa đơn",
    "status": "Trạng thái hóa đơn (Phụ lục 1)",
    "tax_authority_code": "Mã hóa đơn (trả về trong TH xuất hóa đơn máy tính tiền)"
  }
}
```

---

### 4. Nhận kết quả phản hồi — Webhook (`POST /getResult`)

- **Ý nghĩa:** Nhận kết quả phản hồi của Tổng cục Thuế từ EINVOICE gọi về hệ thống đối tác.
- **URL:** Do hệ thống đối tác (DMS) cung cấp.
- **Headers:** `Content-Type: application/json; charset=UTF-8`, `Authorization: Basic <base64(username:password)>`

#### Request (EINVOICE gửi sang)
```json
{
  "id": "id hóa đơn",
  "other_id": "id hóa đơn trên phần mềm tích hợp",
  "status": "Trạng thái hóa đơn (Phụ lục 1)",
  "link_pdf_file": "link download file hóa đơn",
  "tax_authority_code": "Mã hóa đơn, trong TH hóa đơn có mã",
  "error_content_invoice": "Nội dung lỗi"
}
```

| Field | Bắt buộc | Ghi chú |
| --- | :---: | --- |
| `id` | 1 | ID hóa đơn trên EINVOICE |
| `other_id` | 1 | ID hóa đơn trên phần mềm tích hợp |
| `status` | 1 | Xem Phụ lục 1 |
| `link_pdf_file` | 0 | Link tải PDF |
| `tax_authority_code` | 0 | Mã CQT (nếu HĐ có mã) |
| `error_content_invoice` | 0 | Nội dung lỗi |

#### Response `200` (DMS trả về)
```json
{
  "status": "success|error",
  "code": "Mã trạng thái",
  "message": "Nội dung lỗi nếu có"
}
```

---

### 5. Tạo hóa đơn ghi tạm (`POST /v1/exportInvoiceDraft`)

- **Endpoint:** `https://api-deveinvoice.intrustdss.xyz/public/v1/exportInvoiceDraft`
- **Headers:** `Content-Type`, `taxcode`, `Authorization: Bearer ...`
- **Request & Schema:** Tương tự `POST /v1/exportInvoice` (không có các trường chỉ dành cho MTT như `cash`, `returns`, `currency_name`, `extension`).

#### Response `200`
```json
{
  "status": "success|error",
  "code": "Mã trạng thái",
  "message": "Nội dung lỗi nếu có",
  "data": {
    "id": "id hóa đơn",
    "other_id": "id hóa đơn được tạo ra từ phần mềm tích hợp",
    "invoice_number": "Số hóa đơn",
    "invoice_date": "Ngày xuất hóa đơn (datetime)",
    "template_code": "Mẫu số",
    "invoice_series": "Ký hiệu",
    "verify_code": "Mã tra cứu hóa đơn trên cổng",
    "link_pdf_file": "link download file hóa đơn trên cổng",
    "adjustment_type": "Trạng thái điều chỉnh hóa đơn",
    "status": "Trạng thái hóa đơn (Phụ lục 1)"
  }
}
```

---

### 6. Lấy danh sách hóa đơn theo `other_id` (`POST /v1/getInvoiceByOtherIds`)

- **Endpoint:** `https://api-deveinvoice.intrustdss.xyz/public/v1/getInvoiceByOtherIds`
- **Headers:** `Content-Type`, `taxcode`, `Authorization: Bearer ...`

#### Request
```json
{
  "invoice": {
    "other_ids": [
      "C7725660-E73D-47D1-8BB0-D171EFFAE086",
      "F843CFD2-E1F9-4418-997E-B910D99FA393"
    ],
    "xml_type": "Hóa đơn MTT truyền là 5, hóa đơn thường không cần truyền"
  }
}
```

#### Response `200`
```json
{
  "status": "success",
  "code": "IWS001",
  "data": {
    "invoices": [
      {
        "id": "7C21A690-5717-11EC-946D-87B1E2888D81",
        "other_id": "3",
        "invoice_number": "89",
        "invoice_date": "2021-12-07 11:38:11.000",
        "template_code": "1",
        "invoice_series": "C21TYY",
        "verify_code": "D36D061A70",
        "link_pdf_file": "link download file hóa đơn trên cổng",
        "adjustment_type": "1",
        "status": "Trạng thái hóa đơn (Phụ lục 1)",
        "tax_authority_code": "Mã CQT",
        "error_content_invoice": "Nội dung lỗi"
      }
    ]
  }
}
```

---

## V. Phụ lục

### 1. Danh mục Trạng thái hóa đơn

**Hóa đơn không mã / Hóa đơn máy tính tiền:**
- `GHI_TAM`: Ghi tạm
- `CHUA_GUI_CQT`: Đã xuất thành công nhưng chưa tạo thông điệp gửi CQT
- `DA_GUI_CQT`: Đã phát hành và gửi CQT
- `DA_TIEP_NHAN`: CQT phản hồi hợp lệ
- `KHONG_TIEP_NHAN`: CQT phản hồi không hợp lệ
- `GUI_LOI`: CQT phản hồi không hợp lệ

**Hóa đơn có mã:**
- `GHI_TAM`: Ghi tạm
- `CHUA_GUI_CQT`: Đã xuất thành công nhưng chưa tạo thông điệp gửi CQT
- `DA_GUI_CQT`: Đã phát hành và gửi CQT
- `DA_CAP`: Đã cấp mã
- `KHONG_DU_DK_CAP_MA`: Cấp mã lỗi
- `GUI_LOI`: CQT phản hồi không hợp lệ

### 2. Danh mục Hình thức thanh toán
> Nếu hình thức thanh toán không có trong danh mục thì bên tích hợp tự định nghĩa mã và tên.

| Mã | Tên | Ghi chú |
| --- | --- | --- |
| `TM` | Tiền mặt | |
| `CK` | Chuyển khoản | |
| `TMCK` | TM/CK | Tiền mặt hoặc chuyển khoản |

### 3. Danh mục Tỷ lệ phần trăm doanh thu (NQ43)

| Mã | Tên |
| --- | --- |
| `1` | 1% - Phân phối, cung cấp hàng hóa dịch vụ |
| `2` | 2% - Hoạt động kinh doanh khác |
| `3` | 3% - Sản xuất, vận tải, dịch vụ có gắn với hàng hóa, xây dựng có bao thầu nguyên vật liệu |
| `5` | 5% - Dịch vụ xây dựng không bao thầu nguyên vật liệu |

### 4. Danh mục Tỷ lệ VAT

| Mã | Tên |
| --- | --- |
| `-2` | Không kê khai nộp thuế |
| `-1` | Không chịu thuế |
| `0` | Thuế suất 0% |
| `5` | Thuế suất 5% |
| `8` | Thuế suất 8% |
| `10` | Thuế suất 10% |
| `CTTC` | Cho thuê tài chính |
| `KTPVDC` | Không thuộc phạm vi điều chỉnh của Luật thuế |
| `KTGTT` | Không tính vào giá tính thuế GTGT |

### 5. Danh mục Loại hóa đơn liên quan (`relate_xml_type`)

| Mã | Tên |
| --- | --- |
| `1` | Hóa đơn theo NĐ 123 và NĐ 70 |
| `2` | Hóa đơn có mã theo NĐ 51 |
| `3` | Hóa đơn theo TT32/2011 hoặc TT39/2014 |
| `4` | Hóa đơn đặt in theo NĐ 123 |
| `5` | Hóa đơn điện tử theo Nghị định 254/2026/NĐ-CP |

### 6. Danh mục Trạng thái điều chỉnh hóa đơn (`adjustment_type`)

| Mã | Tên |
| --- | --- |
| `1` | Hóa đơn gốc |
| `3` | Hóa đơn thay thế |
| `5` | Hóa đơn điều chỉnh |
| `11` | Hóa đơn chiết khấu thương mại |
| `13` | Hóa đơn thay thế cho hóa đơn chiết khấu thương mại |
| `15` | Hóa đơn điều chỉnh cho hóa đơn chiết khấu thương mại |

### 7. Danh mục Mã lỗi

| Mã lỗi | Nội dung lỗi |
| --- | --- |
| `IWS001` | Thành công |
| `IWE001` | Method Not Allowed |
| `IWE002` | No Endpoint |
| `IWE003` | Thông tin Header không chính xác |
| `IWE004` | Dữ liệu đầu vào không hợp lệ |
| `IWE007` | Lỗi cập nhật |
| `IWE008` | Thông tin xác thực không chính xác |
| `IWE012` | Thông tin đăng nhập không chính xác |
| `IWE017` | Đối tượng không tồn tại |
| `IWE058` | Không tồn tại gói dịch vụ hoặc gói dịch vụ đã hết hạn sử dụng |
| `IWE059` | Trạng thái điều chỉnh hóa đơn không chính xác |
| `IWE060` | Bạn không thể điều chỉnh hóa đơn được chọn |
| `IWE061` | Bạn không thể thay thế hóa đơn được chọn |
| `IWE067` | Tổng tiền phải >= 0 |
| `IWE080` | Tổng tiền hàng của từng loại thuế không được nhỏ hơn 0 |
| `IWE100` | Lỗi kết nối api |
| `IWE109` | Hóa đơn không tồn tại |
| `IWE127` | Không có chữ ký số |
| `IWE129` | Lỗi valid xsd |
| `IWE186` | Hóa đơn đang hoặc đã được CQT xử lý |
| `IWE188` | Chỉ áp dụng giảm thuế GTGT theo Nghị định số 92/2021 |
| `IWE190` | Không tồn tại tờ khai đăng ký sử dụng hóa đơn điện tử |
| `IWE201` | Không tồn tại số hóa đơn $1 vui lòng kiểm tra lại |
| `IWE217` | Mẫu hóa đơn không tồn tại |
| `IWE219` | Chưa nhập tên đơn vị hoặc họ tên người mua |
| `IWE222` | Bạn không được phép điều chỉnh hóa đơn này |
| `IWE223` | Bạn không được phép thay thế hóa đơn này |
| `IWE224` | Lý do không được để trống |
| `IWE226` | Vui lòng chọn mẫu hóa đơn có trạng thái Sử dụng |
| `IWE305` | Để xuất hóa đơn phần mềm Einvoice cần bỏ cấu hình HĐ từ MTT “Bên bán phải có chữ ký trên hóa đơn” |
| `IWE306` | Để xuất hóa đơn phần mềm Einvoice cần thiết lập thời điểm gửi HĐ từ MTT là “Không tự động gửi” |
| `IWE307` | Vui lòng đăng ký phiên ký cho chữ ký số RMS |
| `IWE408` | Hóa đơn gốc (`origin_id`) là hóa đơn chiết khấu thương mại thì chỉ được xử lý điều chỉnh |
| `IWE409` | Hóa đơn gốc (`origin_id`) là hóa đơn từ máy tính tiền thì chỉ được truyền lý do điều chỉnh (`adjustment_reason_code`) là 4 hoặc 5 |
| `IWE410` | Theo quy định, chứng từ chỉ được xử lý bằng hình thức thay thế |
| `IWE411` | Theo quy định, biên lai chỉ được xử lý bằng hình thức thay thế |
| `IWE999` | Lỗi chưa xác định |

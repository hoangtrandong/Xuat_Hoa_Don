# Project Rules & Guidelines - Hệ Thống Xuất Hóa Đơn & Quản Lý Phân Phối (DMS)

## 1. Tiêu chuẩn Thiết kế Giao diện (UI Standard for Modals & Forms)
> **MẪU CHUẨN DUY NHẤT (Single Source of Truth):** `web/src/components/sales/CreateOrderForm.tsx` (Form Tạo mới đơn hàng).  
> Mọi Modal cấu hình, Popup nhập liệu, Drawer hoặc Form tạo mới/chỉnh sửa trong dự án bắt buộc phải tuân theo phong cách compact enterprise của `CreateOrderForm`.

### 1.1. Header Modal / Form
* **Nền & Padding:** `bg-[#14263d] px-3 py-2 text-white flex items-center justify-between`
* **Icon & Tiêu đề:**
  * Icon nổi bật: `<Icon size={17} className="text-red-500" />`
  * Tiêu đề: `text-xs font-bold uppercase tracking-wide text-white`
* **Nút Đóng (Close):**
  * `<button type="button" onClick={onClose} className="rounded p-1 text-white hover:bg-white/10"><X size={16} /></button>`

### 1.2. Thân Form & Trường Nhập liệu (Form Body & Inputs)
* **Khung chứa Form:** `border border-slate-400 bg-white shadow-lg`
* **Quy chuẩn Input / Select / Textarea (`inputCls`):**
  ```tsx
  const inputCls = "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";
  ```
* **Nhãn trường (Label):**
  * `text-[10px] font-semibold text-slate-600 block mb-0.5`
* **Bố cục lưới (Grid layout):**
  * `grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4`
* **Section / Khối phân chia:**
  * Khối nội dung: `border-b border-slate-200 px-3 py-2.5`
  * Tiêu đề section con: `border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold text-sky-800 uppercase`

### 1.3. Bảng Dữ liệu & Danh sách Sản phẩm (Data Table / Line Items)
* **Khung cuộn bảng:** `overflow-x-auto`
* **Bảng:** `w-full border-collapse text-left`
* **Header bảng (`thead`):** `bg-slate-100 text-[10px] font-semibold text-slate-600`
* **Dòng dữ liệu (`tbody tr`):**
  * `border-b border-slate-100 even:bg-amber-50/40 hover:bg-sky-50/50 text-[11px]`
  * Căn lề số tiền: `text-right font-medium text-slate-700`
  * Căn lề số lượng: `text-center font-semibold`
* **Tổng kết chân bảng (`tfoot`):**
  * `border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600`

### 1.4. Thanh Tác Vụ Dưới Cùng (Footer Action Bar)
* **Khung Footer:** `border-t border-slate-300 bg-slate-100 px-3 py-2 flex items-center justify-between gap-3`
* **Ghi chú bên trái:** `text-[10px] text-slate-500`
* **Nút Đóng / Hủy:**
  * `rounded bg-red-700 hover:bg-red-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors`
* **Nút Lưu / Thực thi (Submit):**
  * `inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300`
  * Có biểu tượng icon: `<CheckCircle2 size={13} />` (hoặc `<Loader2 size={13} className="animate-spin" />` khi đang tải).

---

## 2. Nguyên tắc Đồng bộ & Kết nối Nhà Cung Cấp (Suppliers)
* **Ưu tiên HTTP thuần (`httpx`):** Không sử dụng trình duyệt ảo (Playwright/Chromium) trên môi trường backend container.
* **KiotViet Web API:**
  * Endpoint Hóa đơn: `https://api-man1.kiotviet.vn/api/invoices?format=json&$top=15`
  * Endpoint Đơn hàng: `https://api-man1.kiotviet.vn/api/orders?format=json&$top=15`
  * Bắt buộc có header: `Retailer`, `Origin`, `Referer`, `Authorization: Bearer <Token>`.
  * Ánh xạ trường tự động case-insensitive (không phân biệt hoa thường).

---

## 3. Quy chuẩn Quy cách & Hiển thị Số lượng (Thùng / Lẻ + ĐVT thật)
* **Nguồn quy cách duy nhất (Single Source of Truth):** Quy cách `boxes_per_carton` luôn lấy từ màn hình đăng ký **Sản phẩm DMS** (`/products/dms-non-invoice`, bảng `distributor_products`), và đơn vị tính `unit_name` lấy từ `invoice_products.unit_name` / `distributor_products.unit`. **Không sử dụng bảng `products`** (màn hình danh mục sản phẩm cũ không dùng) và không fallback sang nguồn khác. Nếu `boxes_per_carton <= 1` phải hiển thị cảnh báo **`⚠ Chưa ĐK quy cách`**.
* **Công thức quy đổi duy nhất:**
  * Backend: dùng `split_carton_qty(quantity, boxes_per_carton)` trong `backend/app/core/quantity.py`.
  * Frontend: dùng `splitCartons(quantity, boxesPerCarton)` và `formatCartonBox(quantity, boxesPerCarton, unitName)` trong `web/src/lib/format.ts`. **Cấm** tự viết `Math.floor(qty / bpc)` rải rác ở các component.
  * Khi `boxes_per_carton <= 1`: bắt buộc trả về `cartons = 0`, `loose_boxes = quantity` (tuyệt đối không quy đổi hộp lẻ thành thùng nguyên).
* **Thuật ngữ hiển thị thống nhất:**
  * **Cấp Đơn tổng / KPI tổng / Header bảng:** dùng **`Thùng / Lẻ`** (*Thùng nguyên* · *SL lẻ* · *Tổng SL*). Không gọi chung là "Hộp" ở cấp đơn tổng.
  * **Cấp từng dòng sản phẩm (SKU):** hiển thị **`Thùng` + `ĐVT thật`** của sản phẩm (VD: `2T 5 Vỉ`, `1T = 48 Vỉ`, `5 Lon`), mặc định fallback nhãn `"đơn vị"` nếu sản phẩm chưa có ĐVT.

---

## 4. Quy ước Bảng Đơn Hàng DMS Dùng Chung (Legacy `vinamilk_*` Naming)
* **Bảng Đơn Hàng DMS trung tâm (Single Source of Truth):** Dù mang tên lịch sử bắt đầu bằng `vinamilk_*`, 6 bảng sau là **bảng dùng chung cho toàn bộ Nhà phân phối & tất cả Nhà cung cấp** (Vinamilk, Gấu Đỏ, Nazzy, KiotViet, đơn tự tạo, đơn tách/gộp, đơn bù thiếu hàng trả...):
  * `vinamilk_order_snapshots` — Bảng đơn hàng DMS hợp nhất toàn hệ thống (không chỉ riêng Vinamilk).
  * `vinamilk_order_replacements` — Liên kết thay thế / tách / gộp / giao một phần đơn hàng DMS.
  * `vinamilk_order_split_requests` — Yêu cầu phê duyệt tách/gộp đơn hàng DMS.
  * `vinamilk_order_allocations` — Phân bổ đơn hàng DMS.
  * `vinamilk_sync_runs` — Lịch sử các phiên đồng bộ đơn hàng.
  * `vinamilk_credentials` — Thông tin đăng nhập cổng đồng bộ (legacy Vinamilk).
* **Nguyên tắc bắt buộc:**
  * **Không tạo thêm bảng đơn hàng song song** cho nhà cung cấp mới hoặc kênh bán mới; mọi nguồn đơn hàng phải nạp vào `vinamilk_order_snapshots` (phân biệt bằng `distributor_code` và `sync_source`) để toàn bộ luồng DO, Kho, Công nợ và Xuất HĐĐT hoạt động thống nhất.
  * Mọi bộ lọc nguồn nội bộ (`non_external_sync_sources` / `non_external_sources`) phải luôn bao gồm các nguồn nội sinh: `""`, `"VINAMILK"`, `"TỰ TẠO"`, `"TÁCH/GỘP"`, `"RETURN_COMPENSATION"`.
  * Không tự ý `RENAME TABLE` trực tiếp các bảng `vinamilk_*` khi chưa có kế hoạch bảo trì & migration đồng bộ toàn hệ thống.

# Disaster Recovery & Production Operations Runbook (DMS / E-Invoice ERP)

## 1. Biến môi trường bắt buộc trên Production
Đảm bảo các biến sau được thiết lập mạnh và lưu an toàn trong Secret Manager / Render Environment:

| Biến môi trường | Mục đích | Khuyến nghị Production |
| :--- | :--- | :--- |
| `DATABASE_URL` | Kết nối PostgreSQL chính | Dùng SSL (`sslmode=require`), bật PITR |
| `SECRET_KEY` | Ký JWT phiên đăng nhập | Chuỗi ngẫu nhiên ≥ 64 ký tự hex |
| `DATA_ENCRYPTION_KEY` | Mã hóa credential CQT / NCC | Fernet key 32-byte base64 (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) |
| `ALLOW_MIGRATION_STAMP_FALLBACK` | Chống stamp mù khi migration lỗi | **`false`** (bắt buộc) |
| `ENABLE_STARTUP_DDL_SAFETY_NET` | Chặn chạy DDL trong app lifespan | **`false`** khi đã chạy `alembic upgrade head` ở release command |
| `STORAGE_BACKEND` | Lưu ảnh POD & file xuất HĐĐT | `s3` (S3 / Cloudflare R2) hoặc `local` gắn Persistent Disk (`UPLOAD_DIR`) |
| `S3_BUCKET`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | Cấu hình Object Storage | Thiết lập khi `STORAGE_BACKEND=s3` |

---

## 2. Health Checks & Giám sát
- **Liveness probe:** `GET /health/live` → trả `200 {"status": "alive"}`
- **Readiness probe:** `GET /health/ready` → kiểm tra kết nối PostgreSQL (`SELECT 1`) và quyền ghi `ObjectStorage`; trả `503` nếu DB hoặc Storage lỗi.
- **Request Correlation:** Mọi HTTP response đều kèm header `X-Request-ID`. Các request lỗi `5xx` hoặc chậm `>= 2000ms` tự động ghi log JSON có `request_id`, `method`, `path`, `status`, `duration_ms`.

---

## 3. Quy trình Backup & Restore PostgreSQL (RPO ≤ 15 phút, RTO ≤ 1 giờ)

### 3.1. Backup tự động hằng ngày
```bash
# Chạy cron 02:00 AM hằng ngày (giờ VN)
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
pg_dump "$DATABASE_URL" --format=custom --no-owner --no-acl -f "dms_backup_${TIMESTAMP}.dump"
# Đẩy lên S3/R2 (giữ tối thiểu 30 ngày)
aws s3 cp "dms_backup_${TIMESTAMP}.dump" "s3://${BACKUP_BUCKET}/postgres/dms_backup_${TIMESTAMP}.dump"
```

### 3.2. Khôi phục (Restore) khi có sự cố
1. Tạo database PostgreSQL mới (hoặc bật chế độ bảo trì / dừng backend để tránh ghi thêm).
2. Chạy lệnh restore từ bản dump mới nhất (hoặc khôi phục PITR từ bảng điều khiển Render/RDS/Neon):
   ```bash
   pg_restore --clean --if-exists --no-owner --no-acl -d "$TARGET_DATABASE_URL" dms_backup_YYYYMMDD_HHMMSS.dump
   ```
3. Kiểm tra phiên bản schema:
   ```bash
   cd backend && alembic current
   ```
4. Bật lại backend và xác minh `GET /health/ready` trả `200 {"status": "ready"}`.

### 3.3. Lịch diễn tập định kỳ
- **Hằng tháng:** Restore 1 bản backup ngẫu nhiên sang DB staging, kiểm tra số dòng các bảng trọng yếu (`issued_invoices`, `inventory_lots`, `debt_ledger_entries`, `delivery_requests`) và chạy smoke test đăng nhập + xem tồn kho + xem công nợ.

// src/lib/format.ts

const VIETNAM_TIME_ZONE = "Asia/Ho_Chi_Minh";

function parseDateTime(value: string | number | Date): Date {
  if (typeof value !== "string") return new Date(value);
  const normalizedValue = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(value)
    && !/(Z|[+-]\d{2}:?\d{2})$/i.test(value)
    ? `${value.replace(" ", "T")}Z`
    : value;
  return new Date(normalizedValue);
}

function dateParts(value: string | number | Date): Record<string, string> {
  return Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", {
      timeZone: VIETNAM_TIME_ZONE,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(parseDateTime(value)).map(({ type, value }) => [type, value]),
  );
}

export function formatDateKey(value: string | number | Date): string {
  const parts = dateParts(value);
  return `${parts.year}-${parts.month}-${parts.day}`;
}

export function formatVND(value: number): string {
  if (value >= 1_000_000_000) {
    return `${(value / 1_000_000_000).toFixed(1)} Tỷ`;
  }
  if (value >= 1_000_000) {
    return `${(value / 1_000_000).toFixed(1)} Triệu`;
  }
  if (value >= 1_000) {
    return `${(value / 1_000).toFixed(0)}K`;
  }
  return value.toLocaleString("vi-VN");
}

export function formatVNDFull(value: number): string {
  return value.toLocaleString("vi-VN") + " ₫";
}

export function formatUnitPrice(value: number | string | null | undefined, decimals = 4): string {
  if (value === null || value === undefined || value === "") return (0).toFixed(decimals);
  const num = Number(value);
  if (Number.isNaN(num)) return String(value);
  return num.toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

export function formatNumber(value: number): string {
  return value.toLocaleString("vi-VN");
}

export function formatBorrowStatusText(value: string): string {
  return value.replace(/Mượn Số/gi, "Dương Số").replace(/Trả Số/gi, "Âm Số");
}

export function isVinamilkSource(source: string | null | undefined): boolean {
  const sup = (source ?? "").trim().toUpperCase();
  if (!sup) return false;
  return (
    sup === "VINAMILK" ||
    sup.includes("VINAMILK") ||
    sup === "VNM" ||
    sup.startsWith("VNM-") ||
    sup.startsWith("VNM_") ||
    sup.startsWith("VNM ")
  );
}

/**
 * Hiển thị mã khách hàng:
 * - Chỉ rút gọn 3 ký tự cuối đối với nguồn Vinamilk (trừ mã nội bộ NVBH/NVGH/KH).
 * - Các nhà cung cấp khác (Gấu Đỏ, KiotViet, ...) giữ nguyên toàn bộ mã khách hàng.
 */
export function formatCustomerCode(
  code: string | null | undefined,
  supplierOrSource?: string | null,
): string {
  const cleaned = (code ?? "").trim();
  if (!cleaned) return "";
  if (supplierOrSource && isVinamilkSource(supplierOrSource)) {
    const upper = cleaned.toUpperCase();
    if (
      upper.startsWith("NVBH-") ||
      upper.startsWith("NVGH-") ||
      upper.startsWith("KH") ||
      upper === "NVBH" ||
      upper === "DEFAULT"
    ) {
      return cleaned;
    }
    return cleaned.length > 3 ? cleaned.slice(-3) : cleaned;
  }
  return cleaned;
}

export function formatPercent(value: number): string {
  return `${value > 0 ? "+" : ""}${value.toFixed(1)}%`;
}

export function formatDate(iso: string | number | Date): string {
  if (typeof iso === "string" && /^\d{4}-\d{2}-\d{2}$/.test(iso)) {
    const [year, month, day] = iso.split("-");
    return `${day}/${month}/${year}`;
  }
  const d = parseDateTime(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return new Intl.DateTimeFormat("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    timeZone: VIETNAM_TIME_ZONE,
  }).format(d);
}

export function formatDateTime(iso: string | number | Date): string {
  const d = parseDateTime(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const time = new Intl.DateTimeFormat("vi-VN", {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
    timeZone: VIETNAM_TIME_ZONE,
  }).format(d);
  return `${formatDate(d)} ${time}`;
}

export function getInitials(name: string): string {
  return name
    .split(" ")
    .map((w) => w[0])
    .filter(Boolean)
    .slice(-2)
    .join("")
    .toUpperCase();
}

/**
 * Quy đổi số lượng lẻ sang Thùng và Hộp lẻ
 * Ví dụ: 125 hộp, 48 hộp/thùng -> { cartons: 2, looseBoxes: 29, bpc: 48 }
 */
export function splitCartons(quantity: number, boxesPerCarton?: number | null): {
  cartons: number;
  looseBoxes: number;
  bpc: number;
} {
  const safeQty = Number.isFinite(quantity) ? Math.max(0, Math.floor(quantity)) : 0;
  const bpc = Number.isFinite(boxesPerCarton) && (boxesPerCarton ?? 0) > 1
    ? Math.floor(boxesPerCarton as number)
    : 1;
  if (bpc <= 1) {
    return { cartons: 0, looseBoxes: safeQty, bpc: 1 };
  }
  const cartons = Math.floor(safeQty / bpc);
  const looseBoxes = safeQty % bpc;
  return { cartons, looseBoxes, bpc };
}

/**
 * Hiển thị số lượng theo chuẩn Thùng + ĐVT thật của sản phẩm:
 * Ví dụ: 125 Vỉ, 48/thùng -> "2T 29 Vỉ (125 Vỉ)" hoặc "2T (96 Vỉ)" hoặc "15 Vỉ"
 */
export function formatCartonBox(
  quantity: number,
  boxesPerCarton?: number | null,
  unitName?: string | null,
): string {
  const unit = (unitName || "").trim() || "đơn vị";
  const { cartons, looseBoxes, bpc } = splitCartons(quantity, boxesPerCarton);
  if (bpc <= 1) {
    return `${quantity.toLocaleString("vi-VN")} ${unit}`;
  }
  if (cartons > 0 && looseBoxes > 0) {
    return `${cartons.toLocaleString("vi-VN")}T ${looseBoxes.toLocaleString("vi-VN")} ${unit} (${quantity.toLocaleString("vi-VN")} ${unit})`;
  }
  if (cartons > 0) {
    return `${cartons.toLocaleString("vi-VN")}T (${quantity.toLocaleString("vi-VN")} ${unit})`;
  }
  return `${looseBoxes.toLocaleString("vi-VN")} ${unit}`;
}

/**
 * Hiển thị ngắn gọn chuẩn Thùng / Lẻ: "2T 29L" hoặc "2T" hoặc "15L"
 */
export function formatCartonBoxShort(
  quantity: number,
  boxesPerCarton?: number | null,
  unitName?: string | null,
): string {
  const { cartons, looseBoxes, bpc } = splitCartons(quantity, boxesPerCarton);
  if (bpc <= 1) {
    const unit = (unitName || "").trim();
    return unit
      ? `${quantity.toLocaleString("vi-VN")} ${unit}`
      : `${quantity.toLocaleString("vi-VN")}L`;
  }
  if (cartons > 0 && looseBoxes > 0) {
    return `${cartons.toLocaleString("vi-VN")}T ${looseBoxes.toLocaleString("vi-VN")}L`;
  }
  if (cartons > 0) {
    return `${cartons.toLocaleString("vi-VN")}T`;
  }
  return `${looseBoxes.toLocaleString("vi-VN")}L`;
}
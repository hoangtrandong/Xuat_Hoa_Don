"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import {
  Calendar,
  CheckCircle2,
  ClipboardList,
  Eye,
  Loader2,
  Merge,
  Pencil,
  Plus,
  RefreshCw,
  Scissors,
  Trash2,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { useAuthSession } from "@/lib/auth-session";
import { useDistributorContext } from "@/lib/distributor-context";
import { formatCartonBox, formatNumber, formatVNDFull, splitCartons } from "@/lib/format";
import { type MobileCurrentUser, todayInputDate } from "@/lib/mobile-sales";
import { cn } from "@/lib/utils";

type RemoteRow = Record<string, unknown>;

type MobileSplitAllocation = {
  snapshotId: number;
  productCode: string;
  productName: string;
  quantity: number;
  promoQuantity: number;
  firstQuantity: number;
  firstPromoQuantity: number;
};

function strVal(row: RemoteRow, ...keys: string[]): string {
  for (const k of keys) {
    const v = row[k];
    if (v != null && String(v).trim() !== "") return String(v).trim();
  }
  return "";
}

function numVal(row: RemoteRow, ...keys: string[]): number {
  for (const k of keys) {
    const v = row[k];
    if (v != null && v !== "") {
      const n = Number(v);
      if (!Number.isNaN(n)) return n;
    }
  }
  return 0;
}

function offsetDate(daysAgo: number): string {
  const d = new Date();
  d.setDate(d.getDate() - daysAgo);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function formatApiError(detail: unknown, fallback: string): string {
  if (!detail) return fallback;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const msgs = detail
      .map((item) =>
        item && typeof item === "object" && "msg" in item
          ? String((item as { msg?: unknown }).msg ?? "")
          : String(item ?? ""),
      )
      .filter(Boolean);
    if (msgs.length > 0) return msgs.join("; ");
  }
  return fallback;
}

export default function MobileOrdersPage() {
  const session = useAuthSession();
  const { effectiveDistributorId, effectiveDistributor } = useDistributorContext();
  const activeDistributorCode =
    effectiveDistributor?.code?.trim() || session.distributorCode || "";
  const [rangePreset, setRangePreset] = useState<"today" | "yesterday" | "7d">("today");
  const [fromDate, setFromDate] = useState(todayInputDate());
  const [toDate, setToDate] = useState(todayInputDate());
  const [ownStaffCode, setOwnStaffCode] = useState("");
  const [onlyMyOrders, setOnlyMyOrders] = useState(true);
  const [isAdmin, setIsAdmin] = useState(false);

  const [orders, setOrders] = useState<RemoteRow[]>([]);
  const [totalOrders, setTotalOrders] = useState(0);
  const [totalValue, setTotalValue] = useState(0);
  const [totalDiscount, setTotalDiscount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshTick, setRefreshTick] = useState(0);

  // Order detail sheet
  const [detailOrderNo, setDetailOrderNo] = useState<string | null>(null);
  const [detailLines, setDetailLines] = useState<RemoteRow[]>([]);
  const [detailLoading, setDetailLoading] = useState(false);
  const [mergeSelectionMode, setMergeSelectionMode] = useState(false);
  const [selectedMergeOrderNumbers, setSelectedMergeOrderNumbers] = useState<string[]>([]);
  const [mergeSubmitting, setMergeSubmitting] = useState(false);
  const [mergeError, setMergeError] = useState("");
  const [mergeConfirmOpen, setMergeConfirmOpen] = useState(false);
  const [splitSourceOrderNumber, setSplitSourceOrderNumber] = useState<string | null>(null);
  const [splitCustomerCode, setSplitCustomerCode] = useState("");
  const [splitCustomerName, setSplitCustomerName] = useState("");
  const [splitAllocations, setSplitAllocations] = useState<MobileSplitAllocation[]>([]);
  const [splitSubmitting, setSplitSubmitting] = useState(false);
  const [splitError, setSplitError] = useState("");
  const [deletingOrderNo, setDeletingOrderNo] = useState<string | null>(null);
  const [orderNotice, setOrderNotice] = useState("");

  // Load current user employee_code
  useEffect(() => {
    apiFetch(`${API_URL}/auth/me`)
      .then((r) => (r.ok ? r.json() : null))
      .then((me: MobileCurrentUser & { is_admin?: boolean } | null) => {
        const code = me?.employee_code?.trim() || "";
        setOwnStaffCode(code);
        setIsAdmin(Boolean(me?.is_admin));
        if (!code) setOnlyMyOrders(false);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    let cancelled = false;
    async function fetchOrders() {
      await Promise.resolve();
      if (cancelled) return;
      setLoading(true);
      setError("");
      try {
        const params = new URLSearchParams({
          from_date: fromDate,
          to_date: toDate,
          skip: "0",
          limit: "100",
        });
        if (onlyMyOrders && ownStaffCode) {
          params.set("staff", ownStaffCode);
        }
        if (activeDistributorCode) {
          params.set("distributor_code", activeDistributorCode);
        }
        const res = await apiFetch(
          `${API_URL}/sync/vinamilk-orders/grouped?${params.toString()}`,
        );
        const payload = (await res.json().catch(() => ({}))) as {
          rows?: RemoteRow[];
          total?: number;
          total_value?: number;
          total_discount?: number;
          detail?: unknown;
        };
        if (!res.ok || !Array.isArray(payload.rows)) {
          throw new Error(formatApiError(payload.detail, "Không thể tải danh sách đơn hàng."));
        }
        if (!cancelled) {
          setOrders(payload.rows);
          setTotalOrders(payload.total ?? payload.rows.length);
          setTotalValue(payload.total_value ?? 0);
          setTotalDiscount(payload.total_discount ?? 0);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Không thể tải đơn hàng.");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void fetchOrders();
    return () => {
      cancelled = true;
    };
  }, [fromDate, toDate, onlyMyOrders, ownStaffCode, activeDistributorCode, effectiveDistributorId, refreshTick]);

  function selectPreset(preset: "today" | "yesterday" | "7d") {
    setMergeSelectionMode(false);
    setMergeConfirmOpen(false);
    setSelectedMergeOrderNumbers([]);
    setMergeError("");
    setRangePreset(preset);
    if (preset === "today") {
      const t = todayInputDate();
      setFromDate(t);
      setToDate(t);
    } else if (preset === "yesterday") {
      const y = offsetDate(1);
      setFromDate(y);
      setToDate(y);
    } else {
      setFromDate(offsetDate(6));
      setToDate(todayInputDate());
    }
  }

  function isEligibleManualOrder(row: RemoteRow): boolean {
    const orderNo = strVal(row, "Số đơn hàng", "orderNumber", "order_number");
    const replacementType = strVal(row, "_replacement_type");
    const replacedBy = row["_replaced_by_order_numbers"];
    const pendingRequestId = row["_pending_split_request_id"];
    const deliveryStatus = strVal(row, "_delivery_status", "Tình trạng xuất kho").trim().toLowerCase();
    const procStatus = strVal(row, "_processing_status", "Tình trạng xử lý đơn hàng").trim().toLowerCase();
    if (!orderNo) return false;
    if (procStatus === "đã hủy" || procStatus === "đơn âm_dương") return false;
    if (replacementType) return false;
    if (Array.isArray(replacedBy) && replacedBy.length > 0) return false;
    if (pendingRequestId != null) return false;
    return (
      deliveryStatus === "" ||
      ["chưa yêu cầu", "đã hủy yêu cầu", "chưa giao", "nháp"].includes(deliveryStatus)
    );
  }

  async function handleDeleteManualOrder(orderNo: string) {
    if (
      !window.confirm(
        `Xác nhận XÓA đơn hàng ${orderNo}?\nSau khi xóa bạn có thể bấm tạo lại đơn hàng mới.`,
      )
    ) {
      return;
    }
    setDeletingOrderNo(orderNo);
    setError("");
    try {
      const res = await apiFetch(
        `${API_URL}/sync/vinamilk-orders/manual/${encodeURIComponent(orderNo)}`,
        { method: "DELETE" },
      );
      const payload = (await res.json().catch(() => ({}))) as { detail?: unknown };
      if (!res.ok) {
        throw new Error(formatApiError(payload.detail, `Không thể xóa đơn ${orderNo}.`));
      }
      setOrderNotice(`Đã xóa đơn hàng ${orderNo}. Bạn có thể tạo lại đơn mới.`);
      setRefreshTick((tick) => tick + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Lỗi khi xóa đơn ${orderNo}.`);
    } finally {
      setDeletingOrderNo(null);
    }
  }

  function selectedManualOrders(): RemoteRow[] {
    return selectedMergeOrderNumbers
      .map((number) =>
        orders.find((row) => strVal(row, "Số đơn hàng", "orderNumber", "order_number") === number),
      )
      .filter((row): row is RemoteRow => Boolean(row));
  }

  function toggleMergeOrder(row: RemoteRow) {
    const orderNo = strVal(row, "Số đơn hàng", "orderNumber", "order_number");
    setMergeError("");
    if (selectedMergeOrderNumbers.includes(orderNo)) {
      setSelectedMergeOrderNumbers((current) => current.filter((number) => number !== orderNo));
      return;
    }
    if (selectedMergeOrderNumbers.length > 0) {
      const first = orders.find(
        (item) =>
          strVal(item, "Số đơn hàng", "orderNumber", "order_number") ===
          selectedMergeOrderNumbers[0],
      );
      if (first) {
        const sameCustomer =
          strVal(first, "Mã KH", "Mã khách hàng", "customerCode", "customer_code").toUpperCase() ===
          strVal(row, "Mã KH", "Mã khách hàng", "customerCode", "customer_code").toUpperCase();
        const normDate = (r: RemoteRow) =>
          strVal(r, "_order_created_date", "Ngày đơn hàng", "order_date").slice(0, 10);
        const sameDate = !normDate(first) || !normDate(row) || normDate(first) === normDate(row);
        const sameType =
          (strVal(first, "_order_type", "Trạng thái tạo đơn", "orderType") || "001-Xuất hàng") ===
          (strVal(row, "_order_type", "Trạng thái tạo đơn", "orderType") || "001-Xuất hàng");
        const d1 = strVal(first, "_distributor_code", "NPP").toUpperCase();
        const d2 = strVal(row, "_distributor_code", "NPP").toUpperCase();
        const sameDistributor = !d1 || !d2 || d1 === d2;
        if (!sameCustomer || !sameDate || !sameType || !sameDistributor) {
          setMergeError("Chỉ ghép được đơn cùng khách hàng, ngày, loại đơn và Nhà phân phối.");
          return;
        }
      }
    }
    const orderDate = strVal(row, "_order_created_date", "Ngày đơn hàng", "order_date");
    if (!isAdmin && orderDate && orderDate !== todayInputDate()) {
      setMergeError("Nhân viên chỉ được ghép đơn trong ngày hôm nay.");
      return;
    }
    setSelectedMergeOrderNumbers((current) => [...current, orderNo]);
  }

  async function fetchOrderLines(orderNo: string): Promise<RemoteRow[]> {
    setDetailLoading(true);
    try {
      const params = new URLSearchParams({
        from_date: fromDate,
        to_date: toDate,
        order_number: orderNo,
        skip: "0",
        limit: "200",
      });
      if (activeDistributorCode) {
        params.set("distributor_code", activeDistributorCode);
      }
      const res = await apiFetch(
        `${API_URL}/sync/vinamilk-orders?${params.toString()}`,
      );
      const payload = (await res.json().catch(() => ({}))) as {
        rows?: RemoteRow[];
        detail?: unknown;
      };
      if (!res.ok || !Array.isArray(payload.rows)) {
        throw new Error(formatApiError(payload.detail, "Không thể tải chi tiết đơn hàng."));
      }
      return payload.rows.filter(
        (row) => strVal(row, "Số đơn hàng", "orderNumber", "order_number") === orderNo,
      );
    } finally {
      setDetailLoading(false);
    }
  }

  async function openDetail(orderNo: string) {
    setDetailOrderNo(orderNo);
    setDetailLines([]);
    try {
      setDetailLines(await fetchOrderLines(orderNo));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tải chi tiết đơn hàng.");
    }
  }

  async function openSplitOrder(row: RemoteRow) {
    const orderNo = strVal(row, "Số đơn hàng", "orderNumber", "order_number");
    setSplitError("");
    setSplitSourceOrderNumber(orderNo);
    setSplitCustomerCode(strVal(row, "Mã KH", "Mã khách hàng", "customerCode", "customer_code"));
    setSplitCustomerName(strVal(row, "Tên KH", "Tên khách hàng", "customerName", "customer_name"));
    setSplitAllocations([]);
    try {
      const lines = await fetchOrderLines(orderNo);
      const allocations = lines.map((line) => {
        const quantity = numVal(line, "Số lượng", "quantity");
        const promoQuantity = numVal(line, "SL khuyến mãi", "Số lượng KM", "promoQuantity", "promo_quantity");
        const snapshotId = numVal(line, "_local_id", "id");
        if (!snapshotId) throw new Error("Thiếu mã dòng đơn hàng, vui lòng tải lại danh sách.");
        return {
          snapshotId,
          productCode: strVal(line, "Mã sản phẩm", "productCode", "product_code"),
          productName: strVal(line, "Tên sản phẩm", "productName", "product_name", "Sản phẩm"),
          quantity,
          promoQuantity,
          firstQuantity: Math.round((quantity / 2) * 100) / 100,
          firstPromoQuantity: Math.round((promoQuantity / 2) * 100) / 100,
        };
      });
      if (!allocations.length) throw new Error("Đơn không có dòng sản phẩm để chia.");
      setSplitAllocations(allocations);
      setSplitError("");
    } catch (err) {
      setSplitError(err instanceof Error ? err.message : "Không thể tải chi tiết đơn hàng.");
    }
  }

  async function submitSplitOrder() {
    if (!splitSourceOrderNumber) return;
    const firstItems = splitAllocations.map((line) => ({
      snapshot_id: line.snapshotId,
      quantity: line.firstQuantity,
      promo_quantity: line.firstPromoQuantity,
    }));
    const secondItems = splitAllocations.map((line) => ({
      snapshot_id: line.snapshotId,
      quantity: Math.max(0, line.quantity - line.firstQuantity),
      promo_quantity: Math.max(0, line.promoQuantity - line.firstPromoQuantity),
    }));
    const hasItems = (items: typeof firstItems) =>
      items.some((item) => item.quantity > 0 || item.promo_quantity > 0);
    if (!hasItems(firstItems) || !hasItems(secondItems)) {
      setSplitError("Mỗi đơn sau khi chia phải có ít nhất một sản phẩm hoặc sản phẩm khuyến mãi.");
      return;
    }

    setSplitSubmitting(true);
    setSplitError("");
    try {
      const endpoint = isAdmin
        ? `${API_URL}/sync/vinamilk-orders/split`
        : `${API_URL}/sync/vinamilk-orders/split-requests`;
      const response = await apiFetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          order_number: splitSourceOrderNumber,
          splits: [
            { customer_code: splitCustomerCode, customer_name: splitCustomerName, items: firstItems },
            { customer_code: splitCustomerCode, customer_name: splitCustomerName, items: secondItems },
          ],
        }),
      });
      const result = (await response.json().catch(() => ({}))) as {
        id?: number;
        source_order_number?: string;
        new_order_numbers?: string[];
        detail?: string;
      };
      if (!response.ok) throw new Error(result.detail || "Không thể gửi yêu cầu chia đơn.");
      setSplitSourceOrderNumber(null);
      setRefreshTick((tick) => tick + 1);
      setOrderNotice(
        isAdmin
          ? `Đã chia đơn ${result.source_order_number || splitSourceOrderNumber} thành ${(result.new_order_numbers || []).join(", ")}.`
          : `Đã gửi yêu cầu chia đơn ${result.source_order_number || splitSourceOrderNumber} chờ Admin/Kế toán duyệt.`,
      );
    } catch (err) {
      setSplitError(err instanceof Error ? err.message : "Không thể gửi yêu cầu chia đơn.");
    } finally {
      setSplitSubmitting(false);
    }
  }

  async function submitMergeOrders() {
    if (selectedMergeOrderNumbers.length < 2) {
      setMergeError("Chọn ít nhất 2 đơn để ghép.");
      return;
    }
    setMergeSubmitting(true);
    setMergeError("");
    try {
      const response = await apiFetch(`${API_URL}/sync/vinamilk-orders/merge`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source_order_numbers: selectedMergeOrderNumbers,
          representative_order_number: selectedMergeOrderNumbers[0],
        }),
      });
      const result = (await response.json().catch(() => ({}))) as {
        new_order_number?: string;
        detail?: string;
      };
      if (!response.ok) throw new Error(result.detail || "Không thể ghép đơn.");
      setMergeSelectionMode(false);
      setMergeConfirmOpen(false);
      setSelectedMergeOrderNumbers([]);
      setRefreshTick((tick) => tick + 1);
      setOrderNotice(`Đã ghép thành đơn ${result.new_order_number || "mới"}.`);
    } catch (err) {
      setMergeError(err instanceof Error ? err.message : "Không thể ghép đơn.");
    } finally {
      setMergeSubmitting(false);
    }
  }

  return (
    <div className="flex flex-1 flex-col">
      {/* Top Filter & KPI Strip */}
      <div className="border-b border-slate-200 bg-white px-3 py-3 dark:border-[#2a3547] dark:bg-[#151d2b]">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            {(
              [
                { id: "today", label: "Hôm nay" },
                { id: "yesterday", label: "Hôm qua" },
                { id: "7d", label: "7 ngày" },
              ] as const
            ).map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => selectPreset(item.id)}
                className={cn(
                  "rounded-full px-3 py-1.5 text-xs font-semibold transition",
                  rangePreset === item.id
                    ? "bg-[#14263d] text-white"
                    : "bg-slate-100 text-slate-600",
                )}
              >
                {item.label}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => {
                setMergeSelectionMode((active) => !active);
                setSelectedMergeOrderNumbers([]);
                setMergeError("");
              }}
              className={cn(
                "inline-flex h-8 items-center gap-1 rounded-xl border px-2 text-[11px] font-semibold",
                mergeSelectionMode
                  ? "border-slate-700 bg-[#14263d] text-white"
                  : "border-amber-200 bg-amber-50 text-amber-800",
              )}
            >
              <Merge size={13} />
              {mergeSelectionMode ? "Hủy ghép" : "Ghép đơn"}
            </button>
            <button
              type="button"
              onClick={() => setRefreshTick((t) => t + 1)}
              className="flex h-8 w-8 items-center justify-center rounded-xl border border-slate-200 bg-slate-50 text-slate-600 active:scale-95"
              aria-label="Tải lại"
            >
              <RefreshCw size={14} className={loading ? "animate-spin" : ""} />
            </button>
          </div>
        </div>

        {/* Own orders toggle */}
        {ownStaffCode && (
          <div className="mt-2 flex items-center justify-between text-xs">
            <span className="text-slate-500">
              Mã NVBH: <strong className="font-mono text-slate-800">{ownStaffCode}</strong>
            </span>
            <button
              type="button"
              onClick={() => {
                setOnlyMyOrders((v) => !v);
                setMergeSelectionMode(false);
                setSelectedMergeOrderNumbers([]);
                setMergeConfirmOpen(false);
              }}
              className="font-semibold text-sky-600 underline"
            >
              {onlyMyOrders ? "Đang xem: Đơn của tôi" : "Đang xem: Toàn NPP"}
            </button>
          </div>
        )}

        {/* KPI Cards */}
        <div className="mt-3 grid grid-cols-3 gap-2">
          <div className="rounded-xl border border-slate-200 bg-slate-50 px-2.5 py-2">
            <div className="text-[10px] font-semibold text-slate-500">Số đơn</div>
            <div className="mt-0.5 text-base font-extrabold text-slate-900">
              {formatNumber(totalOrders)}
            </div>
          </div>
          <div className="rounded-xl border border-sky-200 bg-sky-50/70 px-2.5 py-2">
            <div className="text-[10px] font-semibold text-sky-700">Doanh số</div>
            <div className="mt-0.5 truncate text-sm font-extrabold text-sky-800">
              {formatVNDFull(totalValue)}
            </div>
          </div>
          <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 px-2.5 py-2">
            <div className="text-[10px] font-semibold text-emerald-700">Chiết khấu</div>
            <div className="mt-0.5 truncate text-sm font-extrabold text-emerald-800">
              {formatVNDFull(totalDiscount)}
            </div>
          </div>
        </div>
      </div>

      {/* Order List */}
      <div className="flex-1 space-y-2.5 p-3">
        {error && (
          <div className="rounded-xl border border-red-200 bg-red-50 p-3 text-xs font-medium text-red-700">
            {error}
          </div>
        )}
        {orderNotice && (
          <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-xs font-medium text-emerald-800">
            {orderNotice}
            <button type="button" onClick={() => setOrderNotice("")} className="ml-2 underline">Đóng</button>
          </div>
        )}
        {mergeError && (
          <div className="rounded-xl border border-red-200 bg-red-50 p-3 text-xs font-medium text-red-700">
            {mergeError}
          </div>
        )}

        {loading ? (
          <div className="flex items-center justify-center py-12 text-slate-500">
            <Loader2 size={24} className="animate-spin text-sky-600" />
          </div>
        ) : orders.length === 0 ? (
          <div className="rounded-2xl border border-slate-200 bg-white p-8 text-center">
            <ClipboardList size={32} className="mx-auto mb-2 text-slate-300" />
            <p className="text-sm font-semibold text-slate-700">
              Chưa có đơn hàng nào trong khoảng ngày này
            </p>
            <Link
              href="/m"
              className="mt-4 inline-flex items-center gap-1.5 rounded-xl bg-sky-600 px-4 py-2.5 text-xs font-bold text-white"
            >
              <Plus size={15} /> Bấm đơn mới ngay
            </Link>
          </div>
        ) : (
          orders.map((row, idx) => {
            const orderNo = strVal(row, "Số đơn hàng", "orderNumber", "order_number");
            const customerName = strVal(row, "Tên KH", "Tên khách hàng", "customerName", "customer_name");
            const customerCode = strVal(row, "Mã KH", "Mã khách hàng", "customerCode", "customer_code");
            const orderDateStr = strVal(row, "Ngày đơn hàng", "Ngày tạo", "orderDate", "order_date");
            const status = strVal(row, "Tình trạng xuất kho", "_delivery_status", "Trạng thái", "orderStatus");
            const productCount = numVal(row, "_product_count", "Số sản phẩm");
            const value = numVal(
              row,
              "Thành tiền",
              "Giá trị",
              "Tổng thanh toán",
              "Tổng tiền",
              "totalValue",
              "totalAmount",
              "total_amount",
              "amount",
            );
            const isManual = orderNo.toUpperCase().startsWith("TC-");
            const canManage = isEligibleManualOrder(row);
            const isMergeSelected = selectedMergeOrderNumbers.includes(orderNo);

            return (
              <article
                key={`${orderNo}-${idx}`}
                className="rounded-2xl border border-slate-200 bg-white p-3.5 shadow-xs dark:border-[#2a3547] dark:bg-[#151d2b]"
              >
                <div className="flex items-start justify-between gap-2">
                  {mergeSelectionMode && canManage && (
                    <button
                      type="button"
                      onClick={() => toggleMergeOrder(row)}
                      aria-label={isMergeSelected ? `Bỏ chọn ${orderNo}` : `Chọn ${orderNo} để ghép`}
                      className={cn(
                        "mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded border",
                        isMergeSelected
                          ? "border-sky-600 bg-sky-600 text-white"
                          : "border-slate-300 bg-white text-transparent",
                      )}
                    >
                      <CheckCircle2 size={14} />
                    </button>
                  )}
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className="rounded bg-[#14263d] px-1.5 py-0.5 font-mono text-[11px] font-bold text-white">
                        {orderNo || "—"}
                      </span>
                      {status && (
                        <span className="truncate rounded-full bg-sky-50 px-2 py-0.5 text-[10px] font-semibold text-sky-700">
                          {status}
                        </span>
                      )}
                    </div>
                    <h3 className="mt-1.5 truncate text-sm font-bold text-slate-900 dark:text-white">
                      {customerName || customerCode || "Khách hàng"}
                    </h3>
                    <div className="mt-0.5 flex items-center gap-2 text-[11px] text-slate-500">
                      <span className="inline-flex items-center gap-1">
                        <Calendar size={11} /> {orderDateStr || fromDate}
                      </span>
                      {productCount > 0 && <span>· {productCount} SKU</span>}
                    </div>
                  </div>

                  <div className="shrink-0 text-right">
                    <div className="text-sm font-extrabold text-sky-700">
                      {formatVNDFull(value)}
                    </div>
                  </div>
                </div>

                <div className="mt-3 flex items-center gap-2 border-t border-slate-100 pt-2.5">
                  <button
                    type="button"
                    onClick={() => void openDetail(orderNo)}
                    className="flex flex-1 items-center justify-center gap-1.5 rounded-xl border border-slate-200 bg-slate-50 py-2 text-xs font-semibold text-slate-700 active:scale-95"
                  >
                    <Eye size={14} /> Xem chi tiết
                  </button>
                  {isManual && isAdmin && (
                    <Link
                      href={`/m?edit=${encodeURIComponent(orderNo)}`}
                      className="flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-sky-600 py-2 text-xs font-bold text-white active:scale-95"
                    >
                      <Pencil size={14} /> Sửa đơn
                    </Link>
                  )}
                  {isManual && canManage && (
                    <button
                      type="button"
                      disabled={deletingOrderNo === orderNo}
                      onClick={() => void handleDeleteManualOrder(orderNo)}
                      className="flex flex-1 items-center justify-center gap-1.5 rounded-xl border border-red-200 bg-red-50 py-2 text-xs font-bold text-red-700 active:scale-95 disabled:opacity-50"
                    >
                      {deletingOrderNo === orderNo ? (
                        <Loader2 size={14} className="animate-spin" />
                      ) : (
                        <Trash2 size={14} />
                      )}
                      Xóa đơn
                    </button>
                  )}
                  {canManage && (
                    <button
                      type="button"
                      disabled={detailLoading}
                      onClick={() => void openSplitOrder(row)}
                      className="flex flex-1 items-center justify-center gap-1.5 rounded-xl border border-indigo-200 bg-indigo-50 py-2 text-xs font-bold text-indigo-700 active:scale-95 disabled:opacity-50"
                    >
                      {detailLoading ? <Loader2 size={14} className="animate-spin" /> : <Scissors size={14} />}
                      Chia đơn
                    </button>
                  )}
                </div>
              </article>
            );
          })
        )}
      </div>

      {mergeSelectionMode && (
        <div className="fixed bottom-[calc(4.5rem+env(safe-area-inset-bottom))] left-1/2 z-40 flex w-[calc(100%-1.5rem)] max-w-xl -translate-x-1/2 items-center justify-between gap-3 rounded-2xl bg-[#14263d] px-4 py-3 text-white shadow-2xl">
          <div className="min-w-0">
            <div className="text-xs font-bold">{selectedMergeOrderNumbers.length} đơn được chọn</div>
            <div className="truncate text-[10px] text-slate-300">Chỉ ghép đơn cùng khách hàng, ngày và loại đơn</div>
          </div>
          <button
            type="button"
            disabled={selectedMergeOrderNumbers.length < 2}
            onClick={() => {
              setMergeError("");
              setMergeConfirmOpen(true);
            }}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-xl bg-amber-500 px-3 py-2 text-xs font-bold text-white disabled:cursor-not-allowed disabled:bg-slate-600"
          >
            <Merge size={14} /> Ghép
          </button>
        </div>
      )}

      {mergeConfirmOpen && (
        <div className="fixed inset-0 z-[60] flex flex-col justify-end bg-black/55">
          <div className="flex-1" onClick={() => !mergeSubmitting && setMergeConfirmOpen(false)} />
          <div className="mx-auto flex max-h-[75dvh] w-full max-w-xl flex-col overflow-hidden rounded-t-2xl bg-white shadow-2xl dark:bg-[#151d2b]">
            <div className="flex items-center justify-between bg-[#14263d] px-4 py-3 text-white">
              <div>
                <div className="text-xs font-bold uppercase tracking-wide">Xác nhận ghép đơn</div>
                <div className="mt-0.5 text-[10px] text-slate-300">{selectedMergeOrderNumbers.length} đơn cùng khách hàng</div>
              </div>
              <button
                type="button"
                onClick={() => setMergeConfirmOpen(false)}
                disabled={mergeSubmitting}
                className="rounded-lg p-1.5 hover:bg-white/10 disabled:opacity-50"
                aria-label="Đóng"
              >
                <X size={18} />
              </button>
            </div>
            <div className="flex-1 space-y-2 overflow-y-auto p-3">
              {selectedManualOrders().map((row) => {
                const orderNo = strVal(row, "Số đơn hàng", "orderNumber", "order_number");
                return (
                  <div key={orderNo} className="flex items-center justify-between rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs">
                    <div className="min-w-0">
                      <div className="font-mono font-bold text-slate-800">{orderNo}</div>
                      <div className="truncate text-[10px] text-slate-500">{strVal(row, "Tên KH", "Tên khách hàng", "customerName", "customer_name")}</div>
                    </div>
                    <div className="font-bold text-sky-700">{formatVNDFull(numVal(row, "Thành tiền", "Giá trị", "Tổng tiền", "totalValue", "total_amount"))}</div>
                  </div>
                );
              })}
              <p className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-[11px] text-amber-900">
                Các đơn gốc sẽ được đánh dấu đã ghép; hệ thống tạo một đơn mới và giữ nguyên tổng số lượng, khuyến mãi, giá trị và chiết khấu.
              </p>
              {mergeError && <p role="alert" className="rounded-lg bg-red-50 p-2 text-xs text-red-700">{mergeError}</p>}
            </div>
            <div className="flex gap-2 border-t border-slate-200 bg-slate-50 p-3">
              <button
                type="button"
                onClick={() => setMergeConfirmOpen(false)}
                disabled={mergeSubmitting}
                className="flex-1 rounded-xl bg-red-700 px-3 py-2.5 text-xs font-bold text-white disabled:opacity-50"
              >
                Hủy
              </button>
              <button
                type="button"
                onClick={() => void submitMergeOrders()}
                disabled={mergeSubmitting || selectedMergeOrderNumbers.length < 2}
                className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-xl bg-sky-600 px-3 py-2.5 text-xs font-bold text-white disabled:bg-slate-300"
              >
                {mergeSubmitting ? <Loader2 size={14} className="animate-spin" /> : <CheckCircle2 size={14} />}
                {mergeSubmitting ? "Đang ghép..." : "Xác nhận ghép đơn"}
              </button>
            </div>
          </div>
        </div>
      )}

      {splitSourceOrderNumber && (
        <div className="fixed inset-0 z-[60] flex flex-col justify-end bg-black/55">
          <div className="flex-1" onClick={() => !splitSubmitting && setSplitSourceOrderNumber(null)} />
          <div className="mx-auto flex max-h-[88dvh] w-full max-w-xl flex-col overflow-hidden rounded-t-2xl bg-white shadow-2xl dark:bg-[#151d2b]">
            <div className="flex items-center justify-between bg-[#14263d] px-4 py-3 text-white">
              <div className="min-w-0">
                <div className="text-xs font-bold uppercase tracking-wide">Chia đơn · {splitSourceOrderNumber}</div>
                <div className="truncate text-[10px] text-slate-300">{splitCustomerName} · {splitCustomerCode}</div>
              </div>
              <button
                type="button"
                onClick={() => setSplitSourceOrderNumber(null)}
                disabled={splitSubmitting}
                className="rounded-lg p-1.5 hover:bg-white/10 disabled:opacity-50"
                aria-label="Đóng"
              >
                <X size={18} />
              </button>
            </div>
            <div className="flex-1 space-y-2 overflow-y-auto p-3">
              <p className="rounded-xl border border-sky-200 bg-sky-50 p-2.5 text-[11px] text-sky-900">
                Chia thành 2 đơn con cho cùng khách hàng; số lượng và khuyến mãi của từng SKU được phân bổ đủ, giá trị và chiết khấu tự tính theo đơn gốc.
              </p>
              {detailLoading && splitAllocations.length === 0 && (
                <div className="flex items-center justify-center gap-2 py-8 text-xs text-slate-500">
                  <Loader2 size={16} className="animate-spin text-sky-600" /> Đang tải sản phẩm...
                </div>
              )}
              {!isAdmin && (
                <p className="rounded-xl border border-amber-200 bg-amber-50 p-2.5 text-[11px] text-amber-900">
                  Yêu cầu chia đơn sẽ chờ Admin/Kế toán duyệt. Mỗi sản phẩm và khuyến mãi được phân bổ đủ giữa 2 đơn con.
                </p>
              )}
              {splitAllocations.map((line) => {
                const secondQuantity = Math.max(0, line.quantity - line.firstQuantity);
                const secondPromo = Math.max(0, line.promoQuantity - line.firstPromoQuantity);
                return (
                  <div key={line.snapshotId} className="rounded-xl border border-slate-200 bg-slate-50 p-3">
                    <div className="text-xs font-bold text-slate-800">{line.productName || line.productCode}</div>
                    <div className="mt-0.5 text-[10px] text-slate-500">
                      {line.productCode} · Tổng SL {formatNumber(line.quantity)}
                      {line.promoQuantity > 0 ? ` · KM ${formatNumber(line.promoQuantity)}` : ""}
                    </div>
                    <div className="mt-2 grid grid-cols-2 gap-2">
                      <label className="text-[10px] font-semibold text-slate-600">
                        Đơn con 1 · SL
                        <input
                          type="number"
                          min={0}
                          max={line.quantity}
                          step="any"
                          value={line.firstQuantity}
                          onChange={(event) => {
                            const value = Math.min(line.quantity, Math.max(0, Number(event.target.value) || 0));
                            setSplitAllocations((current) => current.map((item) =>
                              item.snapshotId === line.snapshotId ? { ...item, firstQuantity: value } : item,
                            ));
                          }}
                          className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-800"
                        />
                      </label>
                      <div className="text-[10px] font-semibold text-slate-600">
                        Đơn con 2 · SL
                        <div className="mt-1 rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-xs text-slate-700">
                          {formatNumber(secondQuantity)}
                        </div>
                      </div>
                      {line.promoQuantity > 0 && (
                        <>
                          <label className="text-[10px] font-semibold text-emerald-700">
                            Đơn con 1 · KM
                            <input
                              type="number"
                              min={0}
                              max={line.promoQuantity}
                              step="any"
                              value={line.firstPromoQuantity}
                              onChange={(event) => {
                                const value = Math.min(line.promoQuantity, Math.max(0, Number(event.target.value) || 0));
                                setSplitAllocations((current) => current.map((item) =>
                                  item.snapshotId === line.snapshotId ? { ...item, firstPromoQuantity: value } : item,
                                ));
                              }}
                              className="mt-1 w-full rounded-lg border border-emerald-200 bg-white px-2.5 py-2 text-xs text-slate-800"
                            />
                          </label>
                          <div className="text-[10px] font-semibold text-emerald-700">
                            Đơn con 2 · KM
                            <div className="mt-1 rounded-lg border border-emerald-100 bg-white px-2.5 py-2 text-xs text-slate-700">
                              {formatNumber(secondPromo)}
                            </div>
                          </div>
                        </>
                      )}
                    </div>
                  </div>
                );
              })}
              {splitError && <p role="alert" className="rounded-lg bg-red-50 p-2 text-xs text-red-700">{splitError}</p>}
            </div>
            <div className="flex gap-2 border-t border-slate-200 bg-slate-50 p-3">
              <button
                type="button"
                onClick={() => setSplitSourceOrderNumber(null)}
                disabled={splitSubmitting}
                className="flex-1 rounded-xl bg-red-700 px-3 py-2.5 text-xs font-bold text-white disabled:opacity-50"
              >
                Hủy
              </button>
              <button
                type="button"
                onClick={() => void submitSplitOrder()}
                disabled={splitSubmitting || detailLoading || splitAllocations.length === 0}
                className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-xl bg-sky-600 px-3 py-2.5 text-xs font-bold text-white disabled:bg-slate-300"
              >
                {splitSubmitting ? <Loader2 size={14} className="animate-spin" /> : <Scissors size={14} />}
                {splitSubmitting ? "Đang xử lý..." : isAdmin ? "Xác nhận chia đơn" : "Gửi duyệt chia đơn"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Bottom Sheet: Chi tiết đơn hàng */}
      {detailOrderNo && (() => {
        const headerRow =
          orders.find((row) => strVal(row, "Số đơn hàng", "orderNumber", "order_number") === detailOrderNo) ||
          detailLines[0] ||
          {};
        const detailCustCode = strVal(headerRow, "Mã KH", "Mã khách hàng", "customerCode", "customer_code");
        const detailCustName = strVal(headerRow, "Tên KH", "Tên khách hàng", "customerName", "customer_name");
        const detailAddress = strVal(headerRow, "Địa chỉ", "customerAddress", "customer_address");
        const detailOrderDate = strVal(
          headerRow,
          "Ngày đơn hàng",
          "Ngày tạo",
          "_order_created_date",
          "orderDate",
          "order_date",
        );
        const detailDeliveryDate = strVal(headerRow, "Ngày giao hàng", "Ngày giao", "deliveryDate", "delivery_date");
        const detailStaff = strVal(headerRow, "Tên NVBH", "Mã NVBH", "staffName", "staff_name");
        const detailDeliveryStaff = strVal(headerRow, "Tên NVGH", "Mã NVGH", "deliveryEmployeeName");
        const detailOrderType = strVal(headerRow, "_order_type", "Loại đơn", "Trạng thái tạo đơn");
        const detailStatus = strVal(headerRow, "Tình trạng xuất kho", "_delivery_status", "Trạng thái");
        const detailNote = strVal(headerRow, "Ghi chú", "note");
        const canEditDetail = isEligibleManualOrder(headerRow);

        let sumCartons = 0;
        let sumLoose = 0;
        let sumQty = 0;
        let sumPromo = 0;
        let sumGross = 0;
        let sumDiscount = 0;
        let sumNet = 0;

        const parsedDetailLines = detailLines.map((line) => {
          const sku = strVal(line, "Mã sản phẩm", "productCode", "product_code");
          const name = strVal(line, "Tên sản phẩm", "Sản phẩm", "productName", "product_name");
          const unit = strVal(line, "ĐVT", "unit", "unit_name") || "đơn vị";
          const bpc = Math.max(1, Math.floor(numVal(line, "_boxes_per_carton", "boxes_per_carton", "boxesPerCarton")));
          const qty = numVal(line, "Số lượng", "quantity");
          const promo = numVal(line, "Số lượng KM", "SL khuyến mãi", "promoQuantity", "promo_quantity");
          const price = numVal(line, "Giá bán", "Đơn giá", "unitPrice", "unit_price", "price");
          const discount = numVal(line, "Số tiền CK", "Chiết khấu", "discountAmount", "discount_amount", "discount");
          const rawNet = numVal(line, "Thành tiền", "Giá trị", "Tổng tiền", "amount", "totalAmount");
          const gross = price > 0 && qty > 0 ? price * qty : rawNet + discount;
          const net = rawNet > 0 ? rawNet : Math.max(0, gross - discount);
          const split = splitCartons(qty, bpc);
          sumCartons += split.cartons;
          sumLoose += split.looseBoxes;
          sumQty += qty;
          sumPromo += promo;
          sumGross += gross;
          sumDiscount += discount;
          sumNet += net;
          return { sku, name, unit, bpc, qty, promo, price, discount, net, split };
        });

        return (
          <div className="fixed inset-0 z-50 flex flex-col justify-end bg-black/60">
            <div className="flex-1" onClick={() => setDetailOrderNo(null)} />
            <div className="mobile-sheet-enter mx-auto flex max-h-[90dvh] w-full max-w-2xl flex-col overflow-hidden rounded-t-2xl border border-slate-400 bg-white shadow-2xl dark:border-[#2a3547] dark:bg-[#101827]">
              {/* Header chuẩn GEMINI.md (#14263d + icon đỏ) */}
              <div className="flex items-center justify-between bg-[#14263d] px-3.5 py-2.5 text-white">
                <div className="flex min-w-0 items-center gap-2">
                  <ClipboardList size={17} className="shrink-0 text-red-500" />
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-xs font-bold uppercase tracking-wide text-white">
                        Chi tiết đơn {detailOrderNo}
                      </span>
                      {detailStatus && (
                        <span className="shrink-0 rounded-full bg-sky-500/25 px-2 py-0.5 text-[10px] font-semibold text-sky-200">
                          {detailStatus}
                        </span>
                      )}
                    </div>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setDetailOrderNo(null)}
                  className="rounded p-1 text-white hover:bg-white/10"
                  aria-label="Đóng"
                >
                  <X size={16} />
                </button>
              </div>

              {/* Body */}
              <div className="flex-1 overflow-y-auto">
                {/* Khối thông tin chung đơn hàng */}
                <div className="border-b border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs dark:border-[#2a3547] dark:bg-[#151f31]">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="text-[10px] font-semibold uppercase text-slate-500 dark:text-slate-400">
                        Khách hàng
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-1.5">
                        {detailCustCode && (
                          <span className="rounded bg-[#14263d] px-1.5 py-0.5 font-mono text-[10px] font-bold text-white dark:bg-sky-600">
                            {detailCustCode}
                          </span>
                        )}
                        <span className="text-sm font-bold text-slate-900 dark:text-white">
                          {detailCustName || "Khách hàng"}
                        </span>
                      </div>
                      {detailAddress && (
                        <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">
                          {detailAddress}
                        </p>
                      )}
                    </div>
                  </div>

                  <div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1.5 border-t border-slate-200/80 pt-2 text-[11px] dark:border-[#2a3547]">
                    <div>
                      <span className="text-[10px] text-slate-500 dark:text-slate-400">Ngày đơn: </span>
                      <span className="font-semibold text-slate-800 dark:text-slate-200">
                        {detailOrderDate || "—"}
                      </span>
                    </div>
                    {detailDeliveryDate && (
                      <div>
                        <span className="text-[10px] text-slate-500 dark:text-slate-400">Ngày giao: </span>
                        <span className="font-semibold text-slate-800 dark:text-slate-200">
                          {detailDeliveryDate}
                        </span>
                      </div>
                    )}
                    {detailOrderType && (
                      <div>
                        <span className="text-[10px] text-slate-500 dark:text-slate-400">Loại đơn: </span>
                        <span className="font-semibold text-slate-800 dark:text-slate-200">
                          {detailOrderType}
                        </span>
                      </div>
                    )}
                    {detailStaff && (
                      <div>
                        <span className="text-[10px] text-slate-500 dark:text-slate-400">NVBH: </span>
                        <span className="font-semibold text-slate-800 dark:text-slate-200">
                          {detailStaff}
                        </span>
                      </div>
                    )}
                    {detailDeliveryStaff && (
                      <div>
                        <span className="text-[10px] text-slate-500 dark:text-slate-400">NVGH: </span>
                        <span className="font-semibold text-slate-800 dark:text-slate-200">
                          {detailDeliveryStaff}
                        </span>
                      </div>
                    )}
                  </div>

                  {detailNote && (
                    <div className="mt-2 rounded-lg border border-amber-200 bg-amber-50/80 px-2.5 py-1.5 text-[11px] text-amber-900 dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-200">
                      <span className="font-semibold">Ghi chú:</span> {detailNote}
                    </div>
                  )}
                </div>

                {/* Section danh sách sản phẩm dạng Bảng (chuẩn GEMINI.md 1.3) */}
                <div className="border-b border-sky-100 bg-sky-50/60 px-3.5 py-1.5 text-[11px] font-bold uppercase text-sky-800 dark:border-[#2a3547] dark:bg-sky-950/30 dark:text-sky-300">
                  Danh sách sản phẩm ({parsedDetailLines.length} mặt hàng)
                </div>

                {detailLoading ? (
                  <div className="flex items-center justify-center py-10">
                    <Loader2 size={22} className="animate-spin text-sky-600" />
                  </div>
                ) : parsedDetailLines.length === 0 ? (
                  <p className="py-8 text-center text-xs text-slate-500">
                    Không có dòng chi tiết sản phẩm.
                  </p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left">
                      <thead className="bg-slate-100 text-[10px] font-semibold uppercase text-slate-600 dark:bg-[#172133] dark:text-slate-300">
                        <tr className="border-b border-slate-200 dark:border-[#2a3547]">
                          <th className="w-7 px-2 py-2 text-center">#</th>
                          <th className="min-w-[140px] px-2 py-2">Sản phẩm</th>
                          <th className="whitespace-nowrap px-2 py-2 text-center">Thùng / Lẻ</th>
                          <th className="whitespace-nowrap px-2 py-2 text-center">KM</th>
                          <th className="whitespace-nowrap px-2 py-2 text-right">Đơn giá</th>
                          <th className="whitespace-nowrap px-2 py-2 text-right">CK</th>
                          <th className="whitespace-nowrap px-2.5 py-2 text-right">Thành tiền</th>
                        </tr>
                      </thead>
                      <tbody>
                        {parsedDetailLines.map((item, i) => (
                          <tr
                            key={`${item.sku}-${i}`}
                            className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50 dark:border-[#2a3547] dark:even:bg-[#151f31]/60 dark:hover:bg-sky-950/30"
                          >
                            <td className="px-2 py-2 text-center font-semibold text-slate-500 dark:text-slate-400">
                              {i + 1}
                            </td>
                            <td className="px-2 py-2">
                              <div className="font-semibold leading-snug text-slate-900 dark:text-white">
                                {item.name || item.sku}
                              </div>
                              <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[10px]">
                                <span className="rounded bg-slate-100 px-1 py-0.5 font-mono font-semibold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                                  {item.sku}
                                </span>
                                {item.bpc > 1 ? (
                                  <span className="text-slate-500 dark:text-slate-400">
                                    1T={item.bpc} {item.unit}
                                  </span>
                                ) : (
                                  <span className="font-semibold text-amber-600 dark:text-amber-400">
                                    ⚠ Chưa ĐK quy cách
                                  </span>
                                )}
                              </div>
                            </td>
                            <td className="whitespace-nowrap px-2 py-2 text-center font-semibold text-slate-900 dark:text-white">
                              <div>
                                {item.bpc > 1
                                  ? `${item.split.cartons > 0 ? `${item.split.cartons}T ` : ""}${item.split.looseBoxes > 0 || item.split.cartons === 0 ? `${item.split.looseBoxes} ${item.unit}` : ""}`.trim()
                                  : formatCartonBox(item.qty, item.bpc, item.unit)}
                              </div>
                              <div className="text-[10px] font-normal text-slate-500 dark:text-slate-400">
                                ({formatNumber(item.qty)} {item.unit})
                              </div>
                            </td>
                            <td className="whitespace-nowrap px-2 py-2 text-center font-semibold tabular-nums">
                              {item.promo > 0 ? (
                                <span className="text-emerald-600 dark:text-emerald-400">
                                  +{formatNumber(item.promo)}
                                </span>
                              ) : (
                                <span className="text-slate-400">—</span>
                              )}
                            </td>
                            <td className="whitespace-nowrap px-2 py-2 text-right font-medium tabular-nums text-slate-700 dark:text-slate-200">
                              {formatVNDFull(Math.round(item.price))}
                            </td>
                            <td className="whitespace-nowrap px-2 py-2 text-right font-medium tabular-nums">
                              {item.discount > 0 ? (
                                <span className="text-amber-600 dark:text-amber-400">
                                  -{formatVNDFull(Math.round(item.discount))}
                                </span>
                              ) : (
                                <span className="text-slate-400">—</span>
                              )}
                            </td>
                            <td className="whitespace-nowrap px-2.5 py-2 text-right font-bold tabular-nums text-sky-700 dark:text-sky-400">
                              {formatVNDFull(Math.round(item.net))}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                      <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600 dark:border-[#2a3547] dark:bg-[#172133] dark:text-slate-300">
                        <tr>
                          <td colSpan={2} className="px-2 py-2 uppercase">
                            Tổng cộng ({parsedDetailLines.length} SP)
                          </td>
                          <td className="whitespace-nowrap px-2 py-2 text-center text-slate-900 dark:text-white">
                            <div>{sumCartons}T {sumLoose} Lẻ</div>
                            <div className="text-[9px] font-normal text-slate-500 dark:text-slate-400">
                              SL: {formatNumber(sumQty)}
                            </div>
                          </td>
                          <td className="whitespace-nowrap px-2 py-2 text-center tabular-nums text-emerald-700 dark:text-emerald-400">
                            {sumPromo > 0 ? `+${formatNumber(sumPromo)}` : "—"}
                          </td>
                          <td className="px-2 py-2 text-right">—</td>
                          <td className="whitespace-nowrap px-2 py-2 text-right tabular-nums text-amber-700 dark:text-amber-400">
                            {sumDiscount > 0 ? `-${formatVNDFull(Math.round(sumDiscount))}` : "—"}
                          </td>
                          <td className="whitespace-nowrap px-2.5 py-2 text-right text-xs font-extrabold tabular-nums text-sky-700 dark:text-sky-400">
                            {formatVNDFull(Math.round(sumNet))}
                          </td>
                        </tr>
                      </tfoot>
                    </table>
                  </div>
                )}
              </div>

              {/* Footer tổng kết chuẩn GEMINI.md */}
              <div className="border-t border-slate-300 bg-slate-100 px-3.5 py-2.5 pb-[max(0.75rem,env(safe-area-inset-bottom))] dark:border-[#2a3547] dark:bg-[#151f31]">
                {!detailLoading && parsedDetailLines.length > 0 && (
                  <div className="mb-2.5 space-y-1 text-xs">
                    <div className="flex items-center justify-between text-[11px] text-slate-600 dark:text-slate-300">
                      <span>
                        Tổng Thùng / Lẻ:{" "}
                        <strong className="text-slate-900 dark:text-white">
                          {sumCartons}T {sumLoose} Lẻ
                        </strong>{" "}
                        (SL: {formatNumber(sumQty)}
                        {sumPromo > 0 ? ` + ${formatNumber(sumPromo)} KM` : ""})
                      </span>
                      {sumDiscount > 0 && (
                        <span className="font-semibold text-amber-700 dark:text-amber-400">
                          CK: -{formatVNDFull(Math.round(sumDiscount))}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center justify-between border-t border-slate-200 pt-1.5 dark:border-[#2a3547]">
                      <span className="text-xs font-bold uppercase text-slate-700 dark:text-slate-200">
                        Tổng thanh toán
                      </span>
                      <span className="text-base font-extrabold tabular-nums text-sky-700 dark:text-sky-400">
                        {formatVNDFull(Math.round(sumNet))}
                      </span>
                    </div>
                  </div>
                )}

                <div className="flex items-center justify-between gap-2">
                  <button
                    type="button"
                    onClick={() => setDetailOrderNo(null)}
                    className="flex-1 rounded bg-red-700 px-3 py-2 text-xs font-semibold text-white transition-colors hover:bg-red-800"
                  >
                    Đóng
                  </button>
                  {canEditDetail && (
                    <Link
                      href={`/m?edit=${encodeURIComponent(detailOrderNo)}`}
                      onClick={() => setDetailOrderNo(null)}
                      className="flex-1 inline-flex items-center justify-center gap-1.5 rounded bg-sky-600 px-3 py-2 text-xs font-semibold text-white transition-colors hover:bg-sky-700"
                    >
                      <Pencil size={13} /> Sửa đơn này
                    </Link>
                  )}
                </div>
              </div>
            </div>
          </div>
        );
      })()}
    </div>
  );
}

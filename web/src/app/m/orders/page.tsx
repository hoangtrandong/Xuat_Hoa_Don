"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  Building2,
  Calendar,
  CheckCircle2,
  ClipboardList,
  Eye,
  Loader2,
  Merge,
  Plus,
  RefreshCw,
  Scale,
  Scissors,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { useAuthSession } from "@/lib/auth-session";
import { useDistributorContext } from "@/lib/distributor-context";
import { formatCartonBox, formatCustomerCode, formatNumber, formatVNDFull, splitCartons } from "@/lib/format";
import {
  type MobileCurrentUser,
  type MobileCustomer,
  getCachedMasterData,
  normalizeSearchText,
  todayInputDate,
} from "@/lib/mobile-sales";
import { cn } from "@/lib/utils";
import FullOrderVarianceModal, {
  type VarianceOrderOption,
} from "@/components/sales/FullOrderVarianceModal";

type RemoteRow = Record<string, unknown>;

type MobileSplitSourceLine = {
  snapshotId: number;
  productCode: string;
  productName: string;
  quantity: number;
  promoQuantity: number;
  discountAmount: number;
  valueAmount: number;
};

type MobileSplitTarget = {
  id: string;
  customerCode: string;
  customerName: string;
  items: Record<number, { quantity: number; promoQuantity: number; discountAmount: number | null }>;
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
  const [mergeTargetCustomerCode, setMergeTargetCustomerCode] = useState("");
  const [mergeTargetCustomerName, setMergeTargetCustomerName] = useState("");
  const [mergeRepOrderNumber, setMergeRepOrderNumber] = useState("");
  const [splitSourceOrderNumber, setSplitSourceOrderNumber] = useState<string | null>(null);
  const [splitCustomerCode, setSplitCustomerCode] = useState("");
  const [splitCustomerName, setSplitCustomerName] = useState("");
  const [splitSourceLines, setSplitSourceLines] = useState<MobileSplitSourceLine[]>([]);
  const [splitTargets, setSplitTargets] = useState<MobileSplitTarget[]>([]);
  const [allowVarianceRemainder, setAllowVarianceRemainder] = useState(false);
  const [splitSubmitting, setSplitSubmitting] = useState(false);
  const [splitError, setSplitError] = useState("");
  const [deletingOrderNo, setDeletingOrderNo] = useState<string | null>(null);
  const [orderNotice, setOrderNotice] = useState("");
  const [varianceOpen, setVarianceOpen] = useState(false);
  const [varianceOrders, setVarianceOrders] = useState<VarianceOrderOption[]>([]);
  const [varianceInitialOrder, setVarianceInitialOrder] = useState("");
  const [varianceLoadingOrder, setVarianceLoadingOrder] = useState<string | null>(null);

  // Customer picker (dùng chung cho chọn KH mới khi Chia đơn & chọn KH đích khi Ghép đơn)
  const [customerOptions, setCustomerOptions] = useState<MobileCustomer[]>([]);
  const [customersLoaded, setCustomersLoaded] = useState(false);
  const [customerPickerContext, setCustomerPickerContext] = useState<
    { mode: "split"; targetId: string } | { mode: "merge" } | null
  >(null);
  const [customerPickerQuery, setCustomerPickerQuery] = useState("");

  async function ensureCustomerOptionsLoaded() {
    if (customersLoaded && customerOptions.length > 0) return;
    const distScopeKey =
      effectiveDistributorId != null
        ? `dist-${effectiveDistributorId}`
        : session.distributorCode || "all";
    const cached = getCachedMasterData(`${distScopeKey}:${session.username || "guest"}`);
    if (cached && cached.customers.length > 0) {
      setCustomerOptions(cached.customers);
      setCustomersLoaded(true);
      return;
    }
    try {
      const res = await apiFetch(`${API_URL}/customers/?limit=2000`);
      if (!res.ok) return;
      const rows = (await res.json()) as Array<Record<string, unknown>>;
      const mapped: MobileCustomer[] = rows
        .filter((r) => r.status !== "inactive")
        .map((r) => ({
          id: Number(r.id),
          code: String(r.code ?? ""),
          name: String(r.name ?? ""),
          type: String(r.type ?? ""),
          tier: String(r.tier ?? ""),
          status: String(r.status ?? "active"),
          staffCode: String(r.staff_code ?? ""),
          staffName: String(r.staff_name ?? ""),
          storeName: String(r.store_name ?? ""),
          salesRoute: String(r.store_route ?? ""),
          phone: String(r.phone ?? ""),
          address: String(r.address ?? ""),
        }));
      setCustomerOptions(mapped);
      setCustomersLoaded(true);
    } catch {
      // ignore
    }
  }

  const filteredPickerCustomers = useMemo(() => {
    const q = normalizeSearchText(customerPickerQuery.trim());
    const list = q
      ? customerOptions.filter((c) =>
          [c.storeName, c.code, c.name, c.phone, c.salesRoute, c.address].some((v) =>
            normalizeSearchText(v).includes(q),
          ),
        )
      : customerOptions;
    return list.slice(0, 120);
  }, [customerOptions, customerPickerQuery]);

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
        const d1 = strVal(first, "_distributor_code", "NPP").toUpperCase();
        const d2 = strVal(row, "_distributor_code", "NPP").toUpperCase();
        if (d1 && d2 && d1 !== d2) {
          setMergeError("Chỉ ghép được các đơn thuộc cùng Nhà phân phối.");
          return;
        }
      }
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

  async function openVariance(row?: RemoteRow) {
    if (!row) {
      setVarianceOrders([]);
      setVarianceInitialOrder("");
      setVarianceOpen(true);
      return;
    }
    const orderNo = strVal(row, "Số đơn hàng", "orderNumber", "order_number");
    setVarianceLoadingOrder(orderNo);
    try {
      const lines = await fetchOrderLines(orderNo);
      const statusText = strVal(row, "Trạng thái", "_processing_status", "Tình trạng xử lý đơn hàng");
      const replacedBy = row["_replaced_by_order_numbers"];
      setVarianceOrders([
        {
          orderNumber: orderNo,
          orderDate: strVal(row, "Ngày đơn hàng", "Ngày tạo", "orderDate") || fromDate,
          customerCode: strVal(row, "Mã KH", "Mã khách hàng", "customerCode"),
          customerName: strVal(row, "Tên KH", "Tên khách hàng", "customerName"),
          customerAddress: strVal(row, "Địa chỉ"),
          status: statusText,
          isVarianceOrder: statusText === "Đơn Âm_Dương" || row["_is_variance_order"] === true,
          isAlreadySplit: Array.isArray(replacedBy) && replacedBy.length > 0,
          performedBy: strVal(row, "Người thực hiện"),
          items: lines.map((line) => {
            const val = numVal(line, "Giá trị");
            const disc = numVal(line, "Số tiền CK");
            return {
              productCode: strVal(line, "Mã sản phẩm", "productCode", "product_code"),
              productName: strVal(line, "Tên sản phẩm", "Sản phẩm", "productName"),
              quantity: numVal(line, "_variance_qty", "Số lượng"),
              promoQuantity: numVal(line, "_variance_promo_qty", "Số lượng KM"),
              netAmount: line["_variance_amount"] != null ? numVal(line, "_variance_amount") : val - disc,
            };
          }),
        },
      ]);
      setVarianceInitialOrder(orderNo);
      setVarianceOpen(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tải chi tiết đơn hàng.");
    } finally {
      setVarianceLoadingOrder(null);
    }
  }

  async function openSplitOrder(row: RemoteRow) {
    const orderNo = strVal(row, "Số đơn hàng", "orderNumber", "order_number");
    const origCustCode = strVal(row, "Mã KH", "Mã khách hàng", "customerCode", "customer_code");
    const origCustName = strVal(row, "Tên KH", "Tên khách hàng", "customerName", "customer_name");
    setSplitError("");
    setSplitSourceOrderNumber(orderNo);
    setSplitCustomerCode(origCustCode);
    setSplitCustomerName(origCustName);
    setSplitSourceLines([]);
    setSplitTargets([]);
    setAllowVarianceRemainder(false);
    void ensureCustomerOptionsLoaded();
    try {
      const lines = await fetchOrderLines(orderNo);
      const parsed: MobileSplitSourceLine[] = lines.map((line) => {
        const quantity = numVal(line, "Số lượng", "quantity");
        const promoQuantity = numVal(line, "SL khuyến mãi", "Số lượng KM", "promoQuantity", "promo_quantity");
        const discountAmount = numVal(line, "Số tiền CK", "Chiết khấu", "discountAmount", "discount_amount");
        const snapshotId = numVal(line, "_local_id", "id");
        if (!snapshotId) throw new Error("Thiếu mã dòng đơn hàng, vui lòng tải lại danh sách.");
        return {
          snapshotId,
          productCode: strVal(line, "Mã sản phẩm", "productCode", "product_code"),
          productName: strVal(line, "Tên sản phẩm", "productName", "product_name", "Sản phẩm"),
          quantity,
          promoQuantity,
          discountAmount,
          valueAmount: numVal(line, "Giá trị", "Thành tiền", "valueAmount", "value_amount"),
        };
      });
      if (!parsed.length) throw new Error("Đơn không có dòng sản phẩm để chia.");
      setSplitSourceLines(parsed);
      const items1: Record<number, { quantity: number; promoQuantity: number; discountAmount: number | null }> = {};
      const items2: Record<number, { quantity: number; promoQuantity: number; discountAmount: number | null }> = {};
      for (const l of parsed) {
        const q1 = Math.floor(l.quantity / 2);
        const p1 = Math.floor(l.promoQuantity / 2);
        items1[l.snapshotId] = { quantity: q1, promoQuantity: p1, discountAmount: null };
        items2[l.snapshotId] = {
          quantity: Math.max(0, Math.round((l.quantity - q1) * 100) / 100),
          promoQuantity: Math.max(0, Math.round((l.promoQuantity - p1) * 100) / 100),
          discountAmount: null,
        };
      }
      setSplitTargets([
        { id: "split-1", customerCode: origCustCode, customerName: origCustName, items: items1 },
        { id: "split-2", customerCode: origCustCode, customerName: origCustName, items: items2 },
      ]);
      setSplitError("");
    } catch (err) {
      setSplitError(err instanceof Error ? err.message : "Không thể tải chi tiết đơn hàng.");
    }
  }

  function addSplitTarget() {
    const emptyItems: Record<number, { quantity: number; promoQuantity: number; discountAmount: number | null }> = {};
    for (const l of splitSourceLines) {
      emptyItems[l.snapshotId] = { quantity: 0, promoQuantity: 0, discountAmount: null };
    }
    setSplitTargets((prev) => [
      ...prev,
      {
        id: `split-${Date.now()}`,
        customerCode: splitCustomerCode,
        customerName: splitCustomerName,
        items: emptyItems,
      },
    ]);
  }

  function removeSplitTarget(targetId: string) {
    if (splitTargets.length <= 2) return;
    setSplitTargets((prev) => prev.filter((t) => t.id !== targetId));
  }

  function updateSplitTargetItem(
    targetId: string,
    snapshotId: number,
    field: "quantity" | "promoQuantity" | "discountAmount",
    val: number | null,
  ) {
    setSplitTargets((prev) =>
      prev.map((t) =>
        t.id === targetId
          ? {
              ...t,
              items: {
                ...t.items,
                [snapshotId]: {
                  ...(t.items[snapshotId] || { quantity: 0, promoQuantity: 0, discountAmount: null }),
                  [field]: val === null ? null : Math.max(0, val),
                },
              },
            }
          : t,
      ),
    );
  }

  async function submitSplitOrder() {
    if (!splitSourceOrderNumber) return;
    const splitsPayload = splitTargets.map((t) => ({
      customer_code: t.customerCode || splitCustomerCode,
      customer_name: t.customerName || splitCustomerName,
      items: splitSourceLines.map((l) => {
        const it = t.items[l.snapshotId];
        return {
          snapshot_id: l.snapshotId,
          quantity: it?.quantity ?? 0,
          promo_quantity: it?.promoQuantity ?? 0,
          ...(it?.discountAmount != null ? { discount_amount: it.discountAmount } : {}),
        };
      }),
    }));
    const hasEmptyTarget = splitsPayload.some(
      (s) => !s.items.some((item) => item.quantity > 0 || item.promo_quantity > 0),
    );
    if (hasEmptyTarget) {
      setSplitError("Mỗi đơn con sau khi chia phải có ít nhất một sản phẩm hoặc sản phẩm khuyến mãi.");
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
          source_order_number: splitSourceOrderNumber,
          order_number: splitSourceOrderNumber,
          splits: splitsPayload,
          allow_variance_remainder: allowVarianceRemainder,
        }),
      });
      const result = (await response.json().catch(() => ({}))) as {
        id?: number;
        source_order_number?: string;
        new_order_numbers?: string[];
        detail?: unknown;
      };
      if (!response.ok) throw new Error(formatApiError(result.detail, "Không thể gửi yêu cầu chia đơn."));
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

  function openMergeConfirmModal() {
    const selected = selectedManualOrders();
    const first = selected[0];
    setMergeRepOrderNumber(selectedMergeOrderNumbers[0] || "");
    setMergeTargetCustomerCode(
      first ? strVal(first, "Mã KH", "Mã khách hàng", "customerCode", "customer_code") : "",
    );
    setMergeTargetCustomerName(
      first ? strVal(first, "Tên KH", "Tên khách hàng", "customerName", "customer_name") : "",
    );
    setMergeError("");
    setMergeConfirmOpen(true);
    void ensureCustomerOptionsLoaded();
  }

  async function submitMergeOrders() {
    if (selectedMergeOrderNumbers.length < 2) {
      setMergeError("Chọn ít nhất 2 đơn để ghép.");
      return;
    }
    setMergeSubmitting(true);
    setMergeError("");
    try {
      const response = await apiFetch(`${API_URL}/sync/vinamilk-orders/${isAdmin ? "merge" : "merge-requests"}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source_order_numbers: selectedMergeOrderNumbers,
          representative_order_number: mergeRepOrderNumber || selectedMergeOrderNumbers[0],
          customer_code: mergeTargetCustomerCode || undefined,
          customer_name: mergeTargetCustomerName || undefined,
        }),
      });
      const result = (await response.json().catch(() => ({}))) as {
        id?: number;
        new_order_number?: string;
        detail?: unknown;
      };
      if (!response.ok) throw new Error(formatApiError(result.detail, "Không thể ghép đơn."));
      setMergeSelectionMode(false);
      setMergeConfirmOpen(false);
      setSelectedMergeOrderNumbers([]);
      setRefreshTick((tick) => tick + 1);
      setOrderNotice(
        isAdmin
          ? `Đã ghép thành đơn ${result.new_order_number || "mới"}.`
          : `Đã gửi yêu cầu ghép đơn (YC #${result.id}) chờ Kế toán duyệt.`,
      );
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
              onClick={() => void openVariance()}
              className="inline-flex h-8 items-center gap-1 rounded-xl border border-rose-200 bg-rose-50 px-2 text-[11px] font-semibold text-rose-700"
            >
              <Scale size={13} />
              Âm/Dương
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
                  {!isMergeSelected && (
                    <button
                      type="button"
                      disabled={varianceLoadingOrder === orderNo}
                      onClick={() => void openVariance(row)}
                      className="flex flex-1 items-center justify-center gap-1.5 rounded-xl border border-rose-200 bg-rose-50 py-2 text-xs font-bold text-rose-700 active:scale-95 disabled:opacity-50"
                    >
                      {varianceLoadingOrder === orderNo ? <Loader2 size={14} className="animate-spin" /> : <Scale size={14} />}
                      Âm/Dương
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
            <div className="truncate text-[10px] text-slate-300">Cho phép ghép cả các đơn khác khách hàng</div>
          </div>
          <button
            type="button"
            disabled={selectedMergeOrderNumbers.length < 2}
            onClick={openMergeConfirmModal}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-xl bg-amber-500 px-3 py-2 text-xs font-bold text-white disabled:cursor-not-allowed disabled:bg-slate-600"
          >
            <Merge size={14} /> Ghép
          </button>
        </div>
      )}

      {mergeConfirmOpen && (
        <div className="fixed inset-0 z-[60] flex flex-col justify-end bg-black/55">
          <div className="flex-1" onClick={() => !mergeSubmitting && setMergeConfirmOpen(false)} />
          <div className="mx-auto flex max-h-[82dvh] w-full max-w-xl flex-col overflow-hidden rounded-t-2xl bg-white shadow-2xl dark:bg-[#151d2b]">
            <div className="flex items-center justify-between bg-[#14263d] px-4 py-3 text-white">
              <div>
                <div className="text-xs font-bold uppercase tracking-wide">Xác nhận ghép đơn</div>
                <div className="mt-0.5 text-[10px] text-slate-300">{selectedMergeOrderNumbers.length} đơn được chọn (cùng hoặc khác KH)</div>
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
            <div className="flex-1 space-y-2.5 overflow-y-auto p-3">
              {/* Chọn Khách hàng nhận đơn gộp */}
              <div className="rounded-xl border border-sky-200 bg-sky-50/70 p-3 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] font-bold uppercase text-sky-900">
                    Khách hàng nhận đơn sau khi ghép
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      setCustomerPickerQuery("");
                      setCustomerPickerContext({ mode: "merge" });
                      void ensureCustomerOptionsLoaded();
                    }}
                    className="rounded-lg bg-sky-600 px-2.5 py-1 text-[11px] font-bold text-white"
                  >
                    Chọn KH khác
                  </button>
                </div>
                <div className="rounded-lg border border-sky-200 bg-white px-2.5 py-2 text-xs">
                  <span className="rounded bg-[#14263d] px-1.5 py-0.5 font-mono text-[10px] font-bold text-white mr-1.5">
                    {formatCustomerCode(mergeTargetCustomerCode) || mergeTargetCustomerCode || "—"}
                  </span>
                  <span className="font-bold text-slate-800">{mergeTargetCustomerName || "Chưa chọn KH"}</span>
                </div>
              </div>

              <div className="space-y-1.5">
                <div className="text-[10px] font-semibold uppercase text-slate-500">
                  Các đơn sẽ ghép (chạm để đặt làm KH đại diện):
                </div>
                {selectedManualOrders().map((row) => {
                  const orderNo = strVal(row, "Số đơn hàng", "orderNumber", "order_number");
                  const rCustCode = strVal(row, "Mã KH", "Mã khách hàng", "customerCode", "customer_code");
                  const rCustName = strVal(row, "Tên KH", "Tên khách hàng", "customerName", "customer_name");
                  const isRep = mergeRepOrderNumber === orderNo;
                  return (
                    <button
                      key={orderNo}
                      type="button"
                      onClick={() => {
                        setMergeRepOrderNumber(orderNo);
                        setMergeTargetCustomerCode(rCustCode);
                        setMergeTargetCustomerName(rCustName);
                      }}
                      className={cn(
                        "flex w-full items-center justify-between rounded-xl border p-3 text-left text-xs transition",
                        isRep
                          ? "border-sky-500 bg-sky-50/60"
                          : "border-slate-200 bg-slate-50",
                      )}
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono font-bold text-slate-800">{orderNo}</span>
                          {isRep && (
                            <span className="rounded bg-sky-600 px-1.5 py-0.5 text-[9px] font-bold text-white">
                              Đơn đại diện
                            </span>
                          )}
                        </div>
                        <div className="truncate text-[10px] text-slate-500">
                          {rCustCode} · {rCustName}
                        </div>
                      </div>
                      <div className="font-bold text-sky-700">
                        {formatVNDFull(numVal(row, "Thành tiền", "Giá trị", "Tổng tiền", "totalValue", "total_amount"))}
                      </div>
                    </button>
                  );
                })}
              </div>

              <p className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-[11px] text-amber-900">
                Các đơn gốc sẽ được đánh dấu đã ghép; hệ thống tạo một đơn mới cho khách hàng đã chọn và giữ nguyên tổng số lượng, khuyến mãi, giá trị và chiết khấu.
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
          <div className="mx-auto flex max-h-[90dvh] w-full max-w-xl flex-col overflow-hidden rounded-t-2xl bg-white shadow-2xl dark:bg-[#151d2b]">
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
            <div className="flex-1 space-y-3 overflow-y-auto p-3">
              {detailLoading && splitSourceLines.length === 0 && (
                <div className="flex items-center justify-center gap-2 py-8 text-xs text-slate-500">
                  <Loader2 size={16} className="animate-spin text-sky-600" /> Đang tải sản phẩm...
                </div>
              )}
              {!isAdmin && (
                <p className="rounded-xl border border-amber-200 bg-amber-50 p-2.5 text-[11px] text-amber-900">
                  Yêu cầu chia đơn sẽ chờ Admin/Kế toán duyệt. Bạn có thể chọn khách hàng khác nhau cho từng đơn con.
                </p>
              )}

              {/* Bảng tóm tắt SL còn lại của đơn gốc */}
              {splitSourceLines.length > 0 && (
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-2.5 space-y-1">
                  <div className="text-[10px] font-bold uppercase text-slate-600">
                    Đối chiếu tổng phân bổ / đơn gốc
                  </div>
                  {splitSourceLines.map((l) => {
                    const sumQ = splitTargets.reduce(
                      (acc, t) => acc + (t.items[l.snapshotId]?.quantity ?? 0),
                      0,
                    );
                    const diffQ = Math.round((sumQ - l.quantity) * 100) / 100;
                    return (
                      <div key={l.snapshotId} className="flex items-center justify-between gap-2 text-[11px]">
                        <span className="truncate text-slate-700 font-medium">
                          {l.productCode} · {l.productName}
                        </span>
                        <span
                          className={cn(
                            "shrink-0 font-mono font-bold",
                            Math.abs(diffQ) < 1e-6
                              ? "text-emerald-700"
                              : diffQ > 0
                                ? "text-amber-700"
                                : "text-red-700",
                          )}
                        >
                          {formatNumber(sumQ)} / {formatNumber(l.quantity)}
                          {Math.abs(diffQ) >= 1e-6 ? ` (${diffQ > 0 ? "+" : ""}${formatNumber(diffQ)})` : " ✓"}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}

              {/* Từng đơn con (hỗ trợ nhiều đơn con + chọn KH mới từng đơn con) */}
              {splitTargets.map((target, idx) => (
                <div
                  key={target.id}
                  className="rounded-xl border border-sky-200 bg-white overflow-hidden shadow-xs"
                >
                  <div className="flex items-center justify-between gap-2 bg-sky-50 px-3 py-2 border-b border-sky-100">
                    <span className="text-xs font-extrabold text-sky-900">
                      Đơn con #{idx + 1}
                    </span>
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => {
                          setCustomerPickerQuery("");
                          setCustomerPickerContext({ mode: "split", targetId: target.id });
                          void ensureCustomerOptionsLoaded();
                        }}
                        className="rounded-lg bg-sky-600 px-2 py-1 text-[10px] font-bold text-white"
                      >
                        Đổi khách hàng
                      </button>
                      {splitTargets.length > 2 && (
                        <button
                          type="button"
                          onClick={() => removeSplitTarget(target.id)}
                          className="rounded-lg bg-red-50 p-1 text-red-600"
                          title="Xóa đơn con này"
                        >
                          <Trash2 size={13} />
                        </button>
                      )}
                    </div>
                  </div>
                  <div className="px-3 py-2 border-b border-slate-100 bg-slate-50/50 text-xs">
                    <span className="rounded bg-[#14263d] px-1.5 py-0.5 font-mono text-[10px] font-bold text-white mr-1.5">
                      {formatCustomerCode(target.customerCode) || target.customerCode}
                    </span>
                    <span className="font-bold text-slate-800">{target.customerName}</span>
                  </div>
                  <div className="divide-y divide-slate-100 p-2.5 space-y-2">
                    {splitSourceLines.map((line) => {
                      const alloc = target.items[line.snapshotId] || {
                        quantity: 0,
                        promoQuantity: 0,
                        discountAmount: null,
                      };
                      return (
                        <div key={line.snapshotId} className="pt-1.5 first:pt-0">
                          <div className="text-[11px] font-bold text-slate-800">
                            {line.productName || line.productCode}
                          </div>
                          <div className="mt-1 grid grid-cols-3 gap-1.5">
                            <label className="text-[10px] font-semibold text-slate-600">
                              SL bán ({formatNumber(line.quantity)})
                              <input
                                type="number"
                                min={0}
                                step="any"
                                value={alloc.quantity}
                                onChange={(e) =>
                                  updateSplitTargetItem(
                                    target.id,
                                    line.snapshotId,
                                    "quantity",
                                    Number(e.target.value) || 0,
                                  )
                                }
                                className="mt-0.5 w-full rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-800"
                              />
                            </label>
                            <label className="text-[10px] font-semibold text-emerald-700">
                              SL KM ({formatNumber(line.promoQuantity)})
                              <input
                                type="number"
                                min={0}
                                step="any"
                                value={alloc.promoQuantity}
                                onChange={(e) =>
                                  updateSplitTargetItem(
                                    target.id,
                                    line.snapshotId,
                                    "promoQuantity",
                                    Number(e.target.value) || 0,
                                  )
                                }
                                className="mt-0.5 w-full rounded-lg border border-emerald-200 bg-white px-2 py-1.5 text-xs text-slate-800"
                              />
                            </label>
                            <label className="text-[10px] font-semibold text-amber-700">
                              Tiền CK ({formatNumber(line.discountAmount)})
                              <input
                                type="number"
                                min={0}
                                step="any"
                                placeholder="Tự chia"
                                value={alloc.discountAmount ?? ""}
                                onChange={(e) => {
                                  const raw = e.target.value.trim();
                                  updateSplitTargetItem(
                                    target.id,
                                    line.snapshotId,
                                    "discountAmount",
                                    raw === "" ? null : Number(raw) || 0,
                                  );
                                }}
                                className="mt-0.5 w-full rounded-lg border border-amber-200 bg-white px-2 py-1.5 text-xs text-slate-800"
                              />
                            </label>
                          </div>
                          {(() => {
                            const unitPrice = line.quantity > 0 ? line.valueAmount / line.quantity : 0;
                            return (
                              <div className="mt-1 flex items-center justify-between text-[10px] text-slate-600">
                                <span>
                                  Giá bán: <b className="tabular-nums">{formatNumber(Math.round(unitPrice))}</b>
                                </span>
                                <span>
                                  Thành tiền:{" "}
                                  <b className="tabular-nums text-sky-700">
                                    {formatNumber(Math.round(unitPrice * alloc.quantity))}
                                  </b>
                                </span>
                              </div>
                            );
                          })()}
                        </div>
                      );
                    })}
                  </div>
                </div>
              ))}

              <button
                type="button"
                onClick={addSplitTarget}
                className="flex w-full items-center justify-center gap-1.5 rounded-xl border border-dashed border-sky-400 bg-sky-50/50 py-2.5 text-xs font-bold text-sky-700"
              >
                <Plus size={14} /> Thêm đơn con (#{splitTargets.length + 1})
              </button>

              <label className="flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50/70 p-2.5 text-[11px] text-amber-900">
                <input
                  type="checkbox"
                  checked={allowVarianceRemainder}
                  onChange={(e) => setAllowVarianceRemainder(e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded border-amber-400 text-sky-600"
                />
                <span>
                  Cho phép tách lệch so với đơn gốc (phần chênh lệch tự đẩy vào <b>Đơn Âm_Dương NVBH</b>).
                </span>
              </label>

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
                disabled={splitSubmitting || detailLoading || splitSourceLines.length === 0}
                className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-xl bg-sky-600 px-3 py-2.5 text-xs font-bold text-white disabled:bg-slate-300"
              >
                {splitSubmitting ? <Loader2 size={14} className="animate-spin" /> : <Scissors size={14} />}
                {splitSubmitting ? "Đang xử lý..." : isAdmin ? "Xác nhận chia đơn" : "Gửi duyệt chia đơn"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Modal chọn Khách hàng mới (dùng cho Chia đơn & Ghép đơn) */}
      {customerPickerContext && (
        <div className="fixed inset-0 z-[70] flex flex-col justify-end bg-black/60">
          <div className="flex-1" onClick={() => setCustomerPickerContext(null)} />
          <div className="mx-auto flex max-h-[80dvh] w-full max-w-xl flex-col overflow-hidden rounded-t-2xl bg-white shadow-2xl dark:bg-[#151d2b]">
            <div className="flex items-center justify-between bg-[#14263d] px-4 py-3 text-white">
              <div className="text-xs font-bold uppercase tracking-wide">
                {customerPickerContext.mode === "split"
                  ? "Chọn khách hàng cho đơn con"
                  : "Chọn khách hàng nhận đơn gộp"}
              </div>
              <button
                type="button"
                onClick={() => setCustomerPickerContext(null)}
                className="rounded-lg p-1 hover:bg-white/10"
              >
                <X size={18} />
              </button>
            </div>
            <div className="border-b border-slate-200 p-3">
              <div className="relative">
                <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  type="search"
                  autoFocus
                  value={customerPickerQuery}
                  onChange={(e) => setCustomerPickerQuery(e.target.value)}
                  placeholder="Tìm theo cửa hàng, mã KH, tên KH, SĐT..."
                  className="w-full rounded-xl border border-slate-300 bg-white py-2 pl-9 pr-3 text-sm text-slate-900 focus:border-sky-500 focus:outline-none"
                />
              </div>
            </div>
            <div className="flex-1 overflow-y-auto divide-y divide-slate-100">
              {filteredPickerCustomers.length === 0 ? (
                <div className="p-6 text-center text-xs text-slate-500">
                  Không tìm thấy khách hàng phù hợp.
                </div>
              ) : (
                filteredPickerCustomers.map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    onClick={() => {
                      if (customerPickerContext.mode === "split") {
                        setSplitTargets((prev) =>
                          prev.map((t) =>
                            t.id === customerPickerContext.targetId
                              ? { ...t, customerCode: c.code, customerName: c.name }
                              : t,
                          ),
                        );
                      } else {
                        setMergeTargetCustomerCode(c.code);
                        setMergeTargetCustomerName(c.name);
                      }
                      setCustomerPickerContext(null);
                    }}
                    className="flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left hover:bg-sky-50"
                  >
                    <div className="min-w-0 flex-1">
                      {c.storeName && (
                        <div className="flex items-center gap-1 text-[10px] font-bold text-sky-700">
                          <Building2 size={10} /> {c.storeName}
                        </div>
                      )}
                      <div className="flex items-center gap-1.5 mt-0.5">
                        <span className="rounded bg-[#14263d] px-1.5 py-0.5 font-mono text-[10px] font-bold text-white">
                          {formatCustomerCode(c.code) || c.code}
                        </span>
                        <span className="truncate text-xs font-bold text-slate-900">{c.name}</span>
                      </div>
                      {c.address && (
                        <div className="mt-0.5 line-clamp-1 text-[10px] text-slate-500">
                          {c.address}
                        </div>
                      )}
                    </div>
                  </button>
                ))
              )}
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
                    <button
                      type="button"
                      disabled={deletingOrderNo === detailOrderNo}
                      onClick={async () => {
                        const target = detailOrderNo;
                        await handleDeleteManualOrder(target);
                        setDetailOrderNo(null);
                      }}
                      className="flex-1 inline-flex items-center justify-center gap-1.5 rounded bg-amber-600 px-3 py-2 text-xs font-semibold text-white transition-colors hover:bg-amber-700 disabled:opacity-50"
                    >
                      <Trash2 size={13} /> Xóa đơn này
                    </button>
                  )}
                </div>
              </div>
            </div>
          </div>
        );
      })()}

      <FullOrderVarianceModal
        open={varianceOpen}
        orders={varianceOrders}
        initialOrderNumber={varianceInitialOrder}
        onClose={() => setVarianceOpen(false)}
        onSuccess={(msg) => {
          setOrderNotice(msg);
          setRefreshTick((t) => t + 1);
        }}
      />
    </div>
  );
}

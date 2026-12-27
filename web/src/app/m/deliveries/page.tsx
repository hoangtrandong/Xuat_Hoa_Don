"use client";

import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Banknote,
  Camera,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  CreditCard,
  Loader2,
  MapPin,
  Package,
  PackageMinus,
  QrCode,
  RefreshCw,
  RotateCcw,
  Truck,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { useDistributorContext } from "@/lib/distributor-context";
import { formatCartonBox, formatNumber, formatVND, formatVNDFull } from "@/lib/format";
import PodCaptureWidget, { type PodCaptureResult } from "@/components/mobile/PodCaptureWidget";

type TripSummary = {
  id: number;
  code: string;
  status: string;
  vehicle_plate_number?: string | null;
  driver_name?: string | null;
  route_code?: string | null;
  planned_weight_kg?: number;
  note?: string | null;
  created_at: string;
};

type TripOrderItem = {
  id?: number;
  product_id: number;
  sku?: string | null;
  product_name?: string | null;
  ordered_qty: number;
  delivered_qty?: number;
  returned_qty?: number;
  unit_price: number;
  line_total: number;
};

type TripOrder = {
  id: number;
  order_number: string;
  employee_id: number | null;
  employee_code: string;
  store_id?: number | null;
  customer_code?: string | null;
  customer_name?: string | null;
  amount: number;
  returned_amount?: number;
  net_amount?: number | null;
  delivery_status?: string;
  payment_status: string;
  payment_method?: string | null;
  einvoice_status?: string;
  note?: string | null;
  order_items?: TripOrderItem[];
};

type MultiReturnLine = {
  product_id: number;
  sku: string;
  product_name: string;
  max_qty: number;
  qty: number;
  unit_price: number;
  condition: "GOOD" | "DAMAGED" | "EXPIRED";
};

type TripItem = {
  product_id: number;
  sku: string;
  product_name: string;
  quantity: number;
  boxes_per_carton: number;
};

type TripDetail = {
  request_id: number;
  request_code: string;
  request_status: string;
  orders: TripOrder[];
  items?: TripItem[];
};

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2.5 py-2 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 dark:border-[#2a3547] dark:bg-[#0f172a] dark:text-slate-100";

export default function MobileDeliveriesPage() {
  const { effectiveDistributorId } = useDistributorContext();
  const [trips, setTrips] = useState<TripSummary[]>([]);
  const [tripTab, setTripTab] = useState<"active" | "completed">("active");
  const [selectedTripId, setSelectedTripId] = useState<number | null>(null);
  const [tripDetail, setTripDetail] = useState<TripDetail | null>(null);
  const [expandedOrderIds, setExpandedOrderIds] = useState<Set<number>>(new Set());
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Modal Ghi nợ Cửa hàng (2 bước + POD thật)
  const [debtOrder, setDebtOrder] = useState<TripOrder | null>(null);
  const [podCapture, setPodCapture] = useState<PodCaptureResult>({ podImageUrl: "" });
  const [debtReason, setDebtReason] = useState("");

  // Modal VietQR thu chuyển khoản tại điểm bán
  const [qrOrder, setQrOrder] = useState<TripOrder | null>(null);

  // Modal Trả hàng / Giao một phần đa SKU (2 bước chờ Thủ kho)
  const [returnOrder, setReturnOrder] = useState<TripOrder | null>(null);
  const [returnLines, setReturnLines] = useState<MultiReturnLine[]>([]);
  const [returnReason, setReturnReason] = useState("Khách từ chối nhận");

  function openMultiReturnModal(ord: TripOrder) {
    const orderItems = ord.order_items && ord.order_items.length > 0 ? ord.order_items : null;
    const itemMetaById = new Map((tripDetail?.items || []).map((it) => [it.product_id, it]));
    const lines: MultiReturnLine[] = orderItems
      ? orderItems.map((oi) => {
          const meta = itemMetaById.get(oi.product_id);
          const unitPrice =
            oi.unit_price > 0
              ? oi.unit_price
              : oi.ordered_qty > 0
              ? Math.round(oi.line_total / oi.ordered_qty)
              : 0;
          return {
            product_id: oi.product_id,
            sku: oi.sku || meta?.sku || `#${oi.product_id}`,
            product_name: oi.product_name || meta?.product_name || `SP #${oi.product_id}`,
            max_qty: Math.max(1, oi.ordered_qty - (oi.returned_qty || 0)),
            qty: 0,
            unit_price: unitPrice,
            condition: "GOOD",
          };
        })
      : (tripDetail?.items || []).map((it) => ({
          product_id: it.product_id,
          sku: it.sku,
          product_name: it.product_name,
          max_qty: Math.max(1, it.quantity),
          qty: 0,
          unit_price: 0,
          condition: "GOOD",
        }));
    setReturnLines(lines);
    setReturnReason("Khách từ chối nhận");
    setReturnOrder(ord);
  }

  const activeTripsList = trips.filter((t) => (t.status || "").toUpperCase() !== "COMPLETED");
  const completedTripsList = trips.filter((t) => (t.status || "").toUpperCase() === "COMPLETED");
  const visibleTrips = tripTab === "active" ? activeTripsList : completedTripsList;

  const loadTrips = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-requests/?limit=30`);
      if (!res.ok) throw new Error("Không thể tải danh sách chuyến giao hàng.");
      const data = (await res.json()) as TripSummary[];
      const nonCancelled = data.filter((t) => (t.status || "").toUpperCase() !== "CANCELLED");
      setTrips(nonCancelled);
      const activeOnly = nonCancelled.filter((t) => (t.status || "").toUpperCase() !== "COMPLETED");
      const targetList = activeOnly.length > 0 ? activeOnly : nonCancelled;
      if (activeOnly.length === 0 && nonCancelled.length > 0) {
        setTripTab("completed");
      }
      if (targetList.length > 0) {
        setSelectedTripId((prev) =>
          prev && targetList.some((t) => t.id === prev) ? prev : targetList[0].id,
        );
      } else {
        setSelectedTripId(null);
        setTripDetail(null);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi tải chuyến xe.");
    } finally {
      setLoading(false);
    }
  }, [effectiveDistributorId]);

  function handleSwitchTripTab(nextTab: "active" | "completed") {
    setTripTab(nextTab);
    const nextList = nextTab === "active" ? activeTripsList : completedTripsList;
    if (nextList.length > 0) {
      setSelectedTripId(nextList[0].id);
    } else {
      setSelectedTripId(null);
      setTripDetail(null);
    }
  }

  function toggleOrderExpanded(orderId: number) {
    setExpandedOrderIds((prev) => {
      const next = new Set(prev);
      if (next.has(orderId)) next.delete(orderId);
      else next.add(orderId);
      return next;
    });
  }

  const loadTripDetail = useCallback(async (tripId: number) => {
    setLoading(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-requests/${tripId}/settlement`);
      if (!res.ok) throw new Error("Không thể tải danh sách đơn trên chuyến xe.");
      setTripDetail((await res.json()) as TripDetail);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi tải chi tiết chuyến xe.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadTrips();
  }, [loadTrips]);

  useEffect(() => {
    if (selectedTripId) {
      void loadTripDetail(selectedTripId);
    }
  }, [selectedTripId, loadTripDetail]);

  function getOrderNet(o: TripOrder): number {
    if (o.net_amount != null) return Number(o.net_amount);
    return Math.max(0, Number(o.amount || 0) - Number(o.returned_amount || 0));
  }

  async function handleQuickPay(order: TripOrder, method: "CASH" | "BANK") {
    if (!selectedTripId) return;
    setSubmitting(true);
    setError("");
    setNotice("");
    try {
      const res = await apiFetch(
        `${API_URL}/delivery-requests/${selectedTripId}/settlement/orders/${order.id}/pay`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            payment_method: method,
            paid_amount: getOrderNet(order),
            note: method === "CASH" ? "NVGH thu tiền mặt tại điểm bán" : "Khách chuyển khoản tại điểm bán",
          }),
        }
      );
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || "Không thể xác nhận thanh toán đơn.");
      }
      setNotice(
        `Đã chốt giao ${order.order_number} (${method === "CASH" ? "Tiền mặt" : "Chuyển khoản"} ${formatVND(getOrderNet(order))}).`
      );
      await loadTripDetail(selectedTripId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi cập nhật thanh toán.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleSubmitDebtTransfer() {
    if (!debtOrder || !selectedTripId) return;
    if (!debtOrder.employee_id || !debtOrder.store_id) {
      setError("Đơn hàng chưa gắn đủ mã NVGH hoặc mã Cửa hàng để chuyển công nợ.");
      return;
    }
    if (!podCapture.podImageUrl.trim()) {
      setError("Bắt buộc chụp ảnh biên bản ký nhận (POD) khi chuyển công nợ sang Cửa hàng.");
      return;
    }
    setSubmitting(true);
    setError("");
    setNotice("");
    try {
      // 1. Lưu ảnh POD + chữ ký + GPS vào đơn giao hàng
      await apiFetch(`${API_URL}/delivery-requests/${selectedTripId}/orders/${debtOrder.id}/pod`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          pod_image_url: podCapture.podImageUrl.trim(),
          pod_signature_url: podCapture.podSignatureUrl,
          pod_gps_lat: podCapture.gpsLat,
          pod_gps_lng: podCapture.gpsLng,
        }),
      });

      // 2. Tạo yêu cầu chuyển nợ chờ Kế toán duyệt
      const res = await apiFetch(`${API_URL}/debt-transfers`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": `mobile-dt-${debtOrder.id}-${Date.now()}`,
        },
        body: JSON.stringify({
          from_party_type: "EMPLOYEE",
          from_party_id: debtOrder.employee_id,
          to_party_type: "STORE",
          to_party_id: debtOrder.store_id,
          amount: getOrderNet(debtOrder),
          delivery_request_order_id: debtOrder.id,
          pod_image_url: podCapture.podImageUrl.trim(),
          require_approval: true,
          reason: debtReason.trim() || `Chuyển nợ đơn ${debtOrder.order_number} từ Mobile`,
        }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || "Không thể gửi yêu cầu chuyển công nợ.");
      }
      setNotice(`Đã gửi yêu cầu chuyển nợ đơn ${debtOrder.order_number} (kèm ảnh POD & chữ ký) chờ Kế toán duyệt.`);
      setDebtOrder(null);
      setPodCapture({ podImageUrl: "" });
      setDebtReason("");
      await loadTripDetail(selectedTripId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi gửi yêu cầu chuyển nợ.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleSubmitReturn() {
    if (!returnOrder || !selectedTripId || !returnOrder.employee_id) return;
    const activeLines = returnLines.filter((l) => l.qty > 0);
    if (activeLines.length === 0) {
      setError("Vui lòng nhập số lượng trả (> 0) cho ít nhất 1 sản phẩm.");
      return;
    }
    const totalReturnAmt = activeLines.reduce((sum, l) => sum + l.qty * l.unit_price, 0);
    const effectiveAmt = totalReturnAmt > 0 ? totalReturnAmt : getOrderNet(returnOrder);
    setSubmitting(true);
    setError("");
    setNotice("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-returns`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": `mobile-ret-${returnOrder.id}-${Date.now()}`,
        },
        body: JSON.stringify({
          delivery_request_id: selectedTripId,
          employee_id: returnOrder.employee_id,
          order_id: returnOrder.id,
          amount: effectiveAmt,
          restore_stock: true,
          auto_receive: false,
          note: `NVGH báo trả từ Mobile (${activeLines.length} SP): ${returnReason}`,
          items: activeLines.map((l) => ({
            product_id: l.product_id,
            quantity: l.qty,
            unit_price: l.unit_price,
            amount: l.qty * l.unit_price,
            item_condition: l.condition,
            reason: returnReason,
          })),
        }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || "Không thể lập phiếu trả hàng.");
      }
      setNotice(
        `Đã gửi phiếu trả hàng đơn ${returnOrder.order_number} (${activeLines.length} SP · ${formatVND(effectiveAmt)}) — Chờ Thủ kho kiểm đếm nhập kho FEFO.`
      );
      setReturnOrder(null);
      await loadTripDetail(selectedTripId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi lập phiếu trả hàng.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="flex flex-1 flex-col gap-3 p-3">
      {/* Chọn chuyến xe + Tab Đang giao / Đã hoàn tất */}
      <div className="rounded-lg border border-slate-300 bg-white p-3 shadow-sm dark:border-[#2a3547] dark:bg-[#151d2b]">
        <div className="mb-2 flex items-center justify-between">
          <div className="flex items-center gap-1.5 text-xs font-bold uppercase text-slate-700 dark:text-slate-200">
            <Truck size={15} className="text-red-500" />
            Chuyến Giao Hàng Của Tôi
          </div>
          <button
            type="button"
            onClick={() => (selectedTripId ? void loadTripDetail(selectedTripId) : void loadTrips())}
            className="rounded border border-slate-200 p-1 text-slate-600 hover:bg-slate-50 dark:border-[#2a3547] dark:text-slate-300 dark:hover:bg-slate-800"
            aria-label="Tải lại chuyến giao hàng"
          >
            <RefreshCw size={13} className={loading ? "animate-spin" : ""} />
          </button>
        </div>

        {/* Tab trạng thái chuyến */}
        <div className="mb-2 grid grid-cols-2 gap-1.5">
          <button
            type="button"
            onClick={() => handleSwitchTripTab("active")}
            className={`rounded-lg px-2.5 py-1.5 text-[11px] font-bold transition-colors ${
              tripTab === "active"
                ? "bg-[#14263d] text-white dark:bg-sky-600"
                : "border border-slate-200 bg-slate-50 text-slate-600 dark:border-[#2a3547] dark:bg-[#0f172a] dark:text-slate-300"
            }`}
          >
            Đang giao / Chờ giao ({activeTripsList.length})
          </button>
          <button
            type="button"
            onClick={() => handleSwitchTripTab("completed")}
            className={`rounded-lg px-2.5 py-1.5 text-[11px] font-bold transition-colors ${
              tripTab === "completed"
                ? "bg-[#14263d] text-white dark:bg-sky-600"
                : "border border-slate-200 bg-slate-50 text-slate-600 dark:border-[#2a3547] dark:bg-[#0f172a] dark:text-slate-300"
            }`}
          >
            Đã hoàn tất ({completedTripsList.length})
          </button>
        </div>

        <select
          value={selectedTripId ?? ""}
          onChange={(e) => setSelectedTripId(e.target.value ? Number(e.target.value) : null)}
          className={inputCls}
        >
          {visibleTrips.length === 0 && (
            <option value="">
              {tripTab === "active"
                ? "Không có chuyến đang giao / chờ giao"
                : "Chưa có chuyến nào đã hoàn tất"}
            </option>
          )}
          {visibleTrips.map((t) => (
            <option key={t.id} value={t.id}>
              {t.code} {t.vehicle_plate_number ? `· ${t.vehicle_plate_number}` : ""}{" "}
              {t.route_code ? `· ${t.route_code}` : ""} ({t.status})
            </option>
          ))}
        </select>
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-800">
          <AlertTriangle size={14} className="shrink-0 text-red-600" />
          <span>{error}</span>
        </div>
      )}
      {notice && (
        <div className="flex items-center gap-2 rounded border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
          <CheckCircle2 size={14} className="shrink-0 text-emerald-600" />
          <span>{notice}</span>
        </div>
      )}

      {/* Danh sách đơn hàng trên chuyến xe */}
      {loading && !tripDetail ? (
        <div className="flex items-center justify-center py-10 text-slate-500">
          <Loader2 size={22} className="animate-spin text-sky-600" />
        </div>
      ) : (
        <div className="space-y-2.5">
          {(tripDetail?.orders || []).map((ord) => {
            const netAmt = getOrderNet(ord);
            const isSettled = ["PAID", "PAID_BANK", "PAID_CASH", "TRANSFERRED_DEBT", "RETURNED"].includes(
              ord.payment_status
            );
            const isExpanded = expandedOrderIds.has(ord.id);
            const orderItems = ord.order_items || [];
            const tripItemByProductId = new Map((tripDetail?.items || []).map((it) => [it.product_id, it]));

            return (
              <div
                key={ord.id}
                className="rounded-lg border border-slate-300 bg-white p-3 shadow-sm dark:border-[#2a3547] dark:bg-[#151d2b]"
              >
                <div
                  role="button"
                  tabIndex={0}
                  onClick={() => toggleOrderExpanded(ord.id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      toggleOrderExpanded(ord.id);
                    }
                  }}
                  className="flex cursor-pointer items-start justify-between gap-2"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="rounded bg-[#14263d] px-1.5 py-0.5 font-mono text-[11px] font-bold text-white dark:bg-sky-600">
                        {ord.order_number}
                      </span>
                      {ord.delivery_status === "PARTIAL_DELIVERED" && (
                        <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-bold text-amber-800 dark:bg-amber-900/60 dark:text-amber-200">
                          Giao 1 phần
                        </span>
                      )}
                      {ord.einvoice_status === "ADJUSTMENT_REQUIRED" && (
                        <span className="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-bold text-red-700 dark:bg-red-900/60 dark:text-red-200">
                          Cần HĐ ĐC giảm
                        </span>
                      )}
                    </div>
                    <p className="mt-1 truncate text-xs font-bold text-slate-900 dark:text-white">
                      {ord.customer_name || ord.customer_code || "Khách lẻ"}
                    </p>
                    <div className="mt-0.5 inline-flex items-center gap-1 text-[10px] font-semibold text-sky-700 dark:text-sky-400">
                      <Package size={11} />
                      <span>
                        {orderItems.length > 0
                          ? `Xem chi tiết ${orderItems.length} sản phẩm`
                          : "Xem chi tiết hàng hóa"}
                      </span>
                      {isExpanded ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                    </div>
                  </div>
                  <div className="shrink-0 text-right">
                    <div className="text-sm font-extrabold tabular-nums text-sky-700 dark:text-sky-400">
                      {formatVNDFull(Math.round(netAmt))}
                    </div>
                    {Number(ord.returned_amount || 0) > 0 && (
                      <div className="text-[10px] font-semibold text-rose-600 dark:text-rose-400">
                        Đã trả: -{formatVND(Number(ord.returned_amount))}
                      </div>
                    )}
                  </div>
                </div>

                {/* Bảng chi tiết sản phẩm khi chạm mở rộng */}
                {isExpanded && (
                  <div className="mt-2.5 overflow-x-auto rounded-lg border border-slate-200 dark:border-[#2a3547]">
                    {orderItems.length === 0 ? (
                      <p className="bg-slate-50 px-3 py-2.5 text-center text-[11px] text-slate-500 dark:bg-[#0f172a] dark:text-slate-400">
                        Chưa có chi tiết dòng sản phẩm cho đơn này.
                      </p>
                    ) : (
                      <table className="w-full border-collapse text-left">
                        <thead className="bg-slate-100 text-[10px] font-semibold uppercase text-slate-600 dark:bg-[#172133] dark:text-slate-300">
                          <tr className="border-b border-slate-200 dark:border-[#2a3547]">
                            <th className="w-6 px-2 py-1.5 text-center">#</th>
                            <th className="px-2 py-1.5">Sản phẩm</th>
                            <th className="whitespace-nowrap px-2 py-1.5 text-center">Thùng / Lẻ</th>
                            <th className="whitespace-nowrap px-2 py-1.5 text-right">Thành tiền</th>
                          </tr>
                        </thead>
                        <tbody>
                          {orderItems.map((oi, idx) => {
                            const meta = tripItemByProductId.get(oi.product_id);
                            const bpc = Math.max(1, Number(meta?.boxes_per_carton || 1));
                            const sku = oi.sku || meta?.sku || `#${oi.product_id}`;
                            const name = oi.product_name || meta?.product_name || sku;
                            const netQty = Math.max(0, Number(oi.ordered_qty || 0) - Number(oi.returned_qty || 0));
                            return (
                              <tr
                                key={`${oi.product_id}-${idx}`}
                                className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 dark:border-[#2a3547] dark:even:bg-[#172133]/50"
                              >
                                <td className="px-2 py-1.5 text-center text-slate-500 dark:text-slate-400">
                                  {idx + 1}
                                </td>
                                <td className="px-2 py-1.5">
                                  <div className="font-semibold text-slate-900 dark:text-white">
                                    {name}
                                  </div>
                                  <div className="font-mono text-[10px] text-slate-500 dark:text-slate-400">
                                    {sku}
                                    {oi.unit_price > 0 ? ` · ${formatVNDFull(Math.round(oi.unit_price))}` : ""}
                                  </div>
                                </td>
                                <td className="whitespace-nowrap px-2 py-1.5 text-center font-semibold text-slate-900 dark:text-white">
                                  <div>{formatCartonBox(netQty, bpc, "đơn vị")}</div>
                                  {Number(oi.returned_qty || 0) > 0 && (
                                    <div className="text-[10px] text-rose-600 dark:text-rose-400">
                                      Trả: -{formatNumber(Number(oi.returned_qty))}
                                    </div>
                                  )}
                                </td>
                                <td className="whitespace-nowrap px-2 py-1.5 text-right font-bold tabular-nums text-sky-700 dark:text-sky-400">
                                  {formatVNDFull(Math.round(Number(oi.line_total || 0)))}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    )}
                  </div>
                )}

                {isSettled ? (
                  <div className="mt-2.5 flex items-center justify-between rounded bg-emerald-50 px-2.5 py-1.5 text-[11px] font-semibold text-emerald-800">
                    <span className="inline-flex items-center gap-1">
                      <CheckCircle2 size={13} /> Đã chốt ({ord.payment_status})
                    </span>
                    <span>{ord.payment_method || ""}</span>
                  </div>
                ) : (
                  <div className="mt-2.5 grid grid-cols-2 gap-1.5">
                    <button
                      type="button"
                      disabled={submitting}
                      onClick={() => void handleQuickPay(ord, "CASH")}
                      className="inline-flex items-center justify-center gap-1 rounded bg-emerald-600 px-2 py-2 text-[11px] font-semibold text-white hover:bg-emerald-700 disabled:bg-slate-300"
                    >
                      <Banknote size={13} /> Thu Tiền mặt
                    </button>
                    <button
                      type="button"
                      disabled={submitting}
                      onClick={() => void handleQuickPay(ord, "BANK")}
                      className="inline-flex items-center justify-center gap-1 rounded bg-sky-600 px-2 py-2 text-[11px] font-semibold text-white hover:bg-sky-700 disabled:bg-slate-300"
                    >
                      <CreditCard size={13} /> Chuyển khoản
                    </button>
                    <button
                      type="button"
                      disabled={submitting}
                      onClick={() => {
                        setDebtOrder(ord);
                        setPodCapture({ podImageUrl: "" });
                        setDebtReason("");
                      }}
                      className="inline-flex items-center justify-center gap-1 rounded border border-indigo-300 bg-indigo-50 px-2 py-2 text-[11px] font-semibold text-indigo-800 hover:bg-indigo-100"
                    >
                      <Camera size={13} /> Ghi nợ (POD)
                    </button>
                    <button
                      type="button"
                      disabled={submitting}
                      onClick={() => openMultiReturnModal(ord)}
                      className="inline-flex items-center justify-center gap-1 rounded border border-rose-300 bg-rose-50 px-2 py-2 text-[11px] font-semibold text-rose-800 hover:bg-rose-100"
                    >
                      <RotateCcw size={13} /> Giao thiếu / Trả
                    </button>
                    <button
                      type="button"
                      onClick={() => setQrOrder(ord)}
                      className="inline-flex items-center justify-center gap-1 rounded border border-sky-300 bg-sky-50 px-2 py-1.5 text-[11px] font-semibold text-sky-800 hover:bg-sky-100"
                    >
                      <QrCode size={13} /> Hiện mã VietQR
                    </button>
                    <a
                      href={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(ord.customer_name || ord.customer_code || "")}`}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center justify-center gap-1 rounded border border-slate-300 bg-slate-50 px-2 py-1.5 text-[11px] font-semibold text-slate-700 hover:bg-slate-100"
                    >
                      <MapPin size={13} /> Chỉ đường
                    </a>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Modal Chuyển nợ Cửa hàng (2 bước + Chụp ảnh POD & Chữ ký thật) */}
      {debtOrder && (
        <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/60 sm:items-center sm:p-4">
          <div className="max-h-[92vh] w-full max-w-md overflow-y-auto rounded-t-xl border border-slate-400 bg-white shadow-xl sm:rounded-lg">
            <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <Camera size={16} className="text-red-500" />
                <span className="text-xs font-bold uppercase">
                  Chuyển nợ Cửa hàng · {debtOrder.order_number}
                </span>
              </div>
              <button type="button" onClick={() => setDebtOrder(null)} className="p-1 text-white">
                <X size={16} />
              </button>
            </div>
            <div className="space-y-2.5 p-3">
              <div className="rounded bg-slate-50 p-2 text-xs text-slate-700">
                Số tiền chuyển nợ: <strong className="text-sky-700">{formatVND(getOrderNet(debtOrder))}</strong>
              </div>
              <PodCaptureWidget
                orderNumber={debtOrder.order_number}
                value={podCapture}
                onChange={setPodCapture}
              />
              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Ghi chú chuyển nợ
                </label>
                <input
                  type="text"
                  value={debtReason}
                  onChange={(e) => setDebtReason(e.target.value)}
                  placeholder="Khách hẹn thanh toán sau 7 ngày..."
                  className={inputCls}
                />
              </div>
            </div>
            <div className="flex items-center justify-between border-t border-slate-300 bg-slate-100 px-3 py-2">
              <button
                type="button"
                onClick={() => setDebtOrder(null)}
                className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white"
              >
                Hủy
              </button>
              <button
                type="button"
                disabled={submitting || !podCapture.podImageUrl}
                onClick={() => void handleSubmitDebtTransfer()}
                className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white disabled:bg-slate-300"
              >
                <CheckCircle2 size={13} /> Gửi Kế toán duyệt
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Modal Trả hàng / Giao một phần đa SKU (2 bước chờ Thủ kho) */}
      {returnOrder && (
        <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/60 sm:items-center sm:p-4">
          <div className="flex max-h-[92vh] w-full max-w-lg flex-col overflow-hidden rounded-t-xl border border-slate-400 bg-white shadow-xl sm:rounded-lg">
            <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <PackageMinus size={16} className="text-red-500" />
                <span className="text-xs font-bold uppercase">
                  Báo Giao Thiếu / Trả Hàng (Đa SKU) · {returnOrder.order_number}
                </span>
              </div>
              <button type="button" onClick={() => setReturnOrder(null)} className="p-1 text-white">
                <X size={16} />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto space-y-2.5 p-3">
              <div className="space-y-2">
                {returnLines.map((line, idx) => (
                  <div
                    key={line.product_id}
                    className={`rounded border p-2 text-xs ${line.qty > 0 ? "border-rose-300 bg-rose-50/40" : "border-slate-200 bg-white"}`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="min-w-0">
                        <div className="truncate font-semibold text-slate-800">{line.product_name}</div>
                        <div className="text-[10px] text-slate-500">
                          {line.sku} · Tối đa: {line.max_qty} · Giá gốc: {formatVND(line.unit_price)}
                        </div>
                      </div>
                      <input
                        type="number"
                        min={0}
                        max={line.max_qty}
                        value={line.qty}
                        onChange={(e) => {
                          const v = Math.max(0, Math.min(line.max_qty, Number(e.target.value) || 0));
                          setReturnLines((prev) => prev.map((it, i) => (i === idx ? { ...it, qty: v } : it)));
                        }}
                        className="w-16 rounded border border-slate-300 px-2 py-1 text-center text-xs font-bold"
                        placeholder="0"
                      />
                    </div>
                    {line.qty > 0 && (
                      <div className="mt-1.5 grid grid-cols-2 gap-1.5">
                        <select
                          value={line.condition}
                          onChange={(e) => {
                            const c = e.target.value as "GOOD" | "DAMAGED" | "EXPIRED";
                            setReturnLines((prev) => prev.map((it, i) => (i === idx ? { ...it, condition: c } : it)));
                          }}
                          className="rounded border border-slate-300 bg-white px-1.5 py-1 text-[11px]"
                        >
                          <option value="GOOD">GOOD - Nguyên vẹn</option>
                          <option value="DAMAGED">DAMAGED - Hỏng</option>
                          <option value="EXPIRED">EXPIRED - Hết hạn</option>
                        </select>
                        <input
                          type="number"
                          min={0}
                          value={line.unit_price}
                          onChange={(e) => {
                            const p = Math.max(0, Number(e.target.value) || 0);
                            setReturnLines((prev) => prev.map((it, i) => (i === idx ? { ...it, unit_price: p } : it)));
                          }}
                          className="rounded border border-slate-300 bg-white px-2 py-1 text-right text-[11px]"
                          placeholder="Đơn giá"
                        />
                      </div>
                    )}
                  </div>
                ))}
              </div>
              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Lý do trả hàng
                </label>
                <input
                  type="text"
                  value={returnReason}
                  onChange={(e) => setReturnReason(e.target.value)}
                  className={inputCls}
                />
              </div>
              <div className="flex items-center justify-between rounded border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs">
                <span className="text-slate-700">Tổng tiền hàng trả:</span>
                <strong className="text-rose-700">
                  {formatVND(returnLines.reduce((s, l) => s + l.qty * l.unit_price, 0))}
                </strong>
              </div>
            </div>
            <div className="flex items-center justify-between border-t border-slate-300 bg-slate-100 px-3 py-2">
              <button
                type="button"
                onClick={() => setReturnOrder(null)}
                className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white"
              >
                Hủy
              </button>
              <button
                type="button"
                disabled={submitting || returnLines.every((l) => l.qty <= 0)}
                onClick={() => void handleSubmitReturn()}
                className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white disabled:bg-slate-300"
              >
                <CheckCircle2 size={13} /> Gửi phiếu chờ Thủ kho nhận
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Modal Hiện mã VietQR thu tiền chuyển khoản */}
      {qrOrder && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <div className="w-full max-w-sm overflow-hidden rounded-lg border border-slate-400 bg-white shadow-xl">
            <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <QrCode size={16} className="text-red-500" />
                <span className="text-xs font-bold uppercase">
                  VietQR Thanh toán · {qrOrder.order_number}
                </span>
              </div>
              <button type="button" onClick={() => setQrOrder(null)} className="p-1 text-white">
                <X size={16} />
              </button>
            </div>
            <div className="space-y-2 p-4 text-center">
              <p className="text-xs font-semibold text-slate-800">{qrOrder.customer_name || qrOrder.customer_code}</p>
              <p className="text-base font-bold text-sky-700">{formatVND(getOrderNet(qrOrder))}</p>
              <p className="rounded bg-slate-100 px-2 py-1 font-mono text-[11px] text-slate-700">
                Nội dung CK: <strong>TT {qrOrder.order_number}</strong>
              </p>
              <p className="text-[10px] text-slate-500">
                Đưa khách hàng quét mã bằng ứng dụng ngân hàng để tự động đối soát sao kê.
              </p>
            </div>
            <div className="flex justify-end border-t border-slate-300 bg-slate-100 px-3 py-2">
              <button
                type="button"
                onClick={() => setQrOrder(null)}
                className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white"
              >
                Đóng
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

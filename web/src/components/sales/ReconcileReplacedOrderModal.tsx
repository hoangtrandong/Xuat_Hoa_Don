"use client";

import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  GitMerge,
  Loader2,
  Search,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";

interface ReconcileCandidate {
  order_number: string;
  order_date: string | null;
  customer_code: string;
  customer_name: string;
  parent_order_number: string | null;
  is_split_child: boolean;
  delivery_status?: string;
  delivery_employee_id?: number | null;
  delivery_employee_code?: string | null;
  delivery_employee_name?: string | null;
  total_qty: number;
  total_amount: number;
  line_count: number;
}

interface ComparisonLine {
  sku: string;
  product_name: string;
  new_qty: number;
  target_qty: number;
  diff_qty: number;
  new_amount: number;
  target_amount: number;
  diff_amount: number;
  is_matched: boolean;
}

interface ReconcilePreview {
  new_order_number: string;
  target_order_numbers: string[];
  delivery_employee_id?: number | null;
  delivery_employee_code?: string | null;
  delivery_employee_name?: string | null;
  new_order_employee_id?: number | null;
  new_order_employee_code?: string | null;
  new_order_employee_name?: string | null;
  total_new_qty: number;
  total_target_qty: number;
  diff_qty: number;
  total_new_amount: number;
  total_target_amount: number;
  diff_amount: number;
  comparison_lines: ComparisonLine[];
  errors: string[];
  warnings: string[];
  can_confirm: boolean;
}

interface ReconcileReplacedOrderModalProps {
  isOpen: boolean;
  onClose: () => void;
  newOrderNumber: string;
  onSuccess: (message: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100 dark:placeholder:text-slate-500 dark:disabled:bg-slate-800/60";

export default function ReconcileReplacedOrderModal({
  isOpen,
  onClose,
  newOrderNumber,
  onSuccess,
}: ReconcileReplacedOrderModalProps) {
  const [sessionKey, setSessionKey] = useState("");
  const [search, setSearch] = useState("");
  const [includeInProgress, setIncludeInProgress] = useState(false);
  const [candidates, setCandidates] = useState<ReconcileCandidate[]>([]);
  const [loadingCandidates, setLoadingCandidates] = useState(false);
  const [selectedTargets, setSelectedTargets] = useState<string[]>([]);

  const [preview, setPreview] = useState<ReconcilePreview | null>(null);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");

  const currentKey = isOpen ? newOrderNumber : "";
  if (currentKey !== sessionKey) {
    setSessionKey(currentKey);
    if (isOpen) {
      setSearch("");
      setIncludeInProgress(false);
      setSelectedTargets([]);
      setPreview(null);
      setErrorMsg("");
    }
  }

  const loadCandidates = useCallback(
    async (q: string, showInProgress: boolean) => {
      if (!newOrderNumber) return;
      setLoadingCandidates(true);
      setErrorMsg("");
      try {
        const res = await apiFetch(
          `${API_URL}/sync/vinamilk-orders/reconcile-candidates?new_order_number=${encodeURIComponent(
            newOrderNumber
          )}&search=${encodeURIComponent(q)}&include_in_progress=${showInProgress ? "true" : "false"}&limit=80`
        );
        const data = (await res.json().catch(() => ({}))) as {
          items?: ReconcileCandidate[];
          detail?: string;
        };
        if (!res.ok) throw new Error(data.detail || "Không thể tải danh sách đơn đã giao thành công.");
        setCandidates(Array.isArray(data.items) ? data.items : []);
      } catch (e) {
        setErrorMsg(e instanceof Error ? e.message : "Lỗi tải danh sách đơn đã giao.");
      } finally {
        setLoadingCandidates(false);
      }
    },
    [newOrderNumber]
  );

  useEffect(() => {
    if (!isOpen) return;
    const delay = search === "" ? 0 : 250;
    const timer = setTimeout(() => {
      void loadCandidates(search, includeInProgress);
    }, delay);
    return () => clearTimeout(timer);
  }, [search, includeInProgress, isOpen, loadCandidates]);

  useEffect(() => {
    if (!isOpen || selectedTargets.length === 0) {
      return;
    }
    let cancelled = false;
    async function runPreview() {
      setLoadingPreview(true);
      setErrorMsg("");
      try {
        const res = await apiFetch(`${API_URL}/sync/vinamilk-orders/reconcile-preview`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            new_order_number: newOrderNumber,
            target_order_numbers: selectedTargets,
          }),
        });
        const data = (await res.json().catch(() => ({}))) as ReconcilePreview & { detail?: string };
        if (!res.ok) throw new Error(data.detail || "Không thể đối chiếu đơn hàng.");
        if (!cancelled) setPreview(data);
      } catch (e) {
        if (!cancelled) {
          setErrorMsg(e instanceof Error ? e.message : "Lỗi đối chiếu đơn hàng.");
          setPreview(null);
        }
      } finally {
        if (!cancelled) setLoadingPreview(false);
      }
    }
    void runPreview();
    return () => {
      cancelled = true;
    };
  }, [isOpen, newOrderNumber, selectedTargets]);

  const activePreview = selectedTargets.length > 0 ? preview : null;

  if (!isOpen) return null;

  function toggleTarget(orderNum: string) {
    setSelectedTargets((prev) =>
      prev.includes(orderNum) ? prev.filter((x) => x !== orderNum) : [...prev, orderNum]
    );
  }

  function selectSameParent(parentNum: string, empId?: number | null) {
    const siblings = candidates
      .filter(
        (c) =>
          c.parent_order_number === parentNum &&
          (c.delivery_status || "DELIVERED") === "DELIVERED" &&
          (empId == null || c.delivery_employee_id === empId)
      )
      .map((c) => c.order_number);
    setSelectedTargets((prev) => Array.from(new Set([...prev, ...siblings])));
  }

  async function handleConfirm() {
    if (!activePreview?.can_confirm) return;
    setSubmitting(true);
    setErrorMsg("");
    try {
      const res = await apiFetch(`${API_URL}/sync/vinamilk-orders/reconcile-confirm`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          new_order_number: newOrderNumber,
          target_order_numbers: selectedTargets,
        }),
      });
      const data = (await res.json().catch(() => ({}))) as { message?: string; detail?: string };
      if (!res.ok) throw new Error(data.detail || "Không thể xác nhận khớp đơn.");
      onSuccess(
        data.message || `Đã khớp đơn DMS ${newOrderNumber} với ${selectedTargets.length} đơn đã giao.`
      );
      onClose();
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : "Lỗi xác nhận khớp đơn.");
    } finally {
      setSubmitting(false);
    }
  }

  function renderDeliveryStatusBadge(status?: string) {
    const st = (status || "DELIVERED").toUpperCase();
    if (st === "DELIVERED") {
      return (
        <span className="inline-flex rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300">
          Đã giao
        </span>
      );
    }
    if (st === "PARTIAL_DELIVERED") {
      return (
        <span className="inline-flex rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800 dark:bg-amber-950/60 dark:text-amber-300">
          Giao 1 phần
        </span>
      );
    }
    return (
      <span className="inline-flex rounded bg-sky-100 px-1.5 py-0.5 text-[10px] font-semibold text-sky-800 dark:bg-sky-950/60 dark:text-sky-300">
        Đang giao
      </span>
    );
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 p-3 backdrop-blur-[1px]">
      <div className="flex max-h-[90vh] w-full max-w-5xl flex-col overflow-hidden border border-slate-400 bg-white shadow-xl dark:border-slate-600 dark:bg-slate-900">
        {/* Header - GEMINI.md standard */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <GitMerge size={17} className="text-red-500" />
            <span className="text-xs font-bold uppercase tracking-wide text-white">
              Khớp đơn DMS đánh lại ({newOrderNumber}) với các đơn đã giao thành công
            </span>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-white hover:bg-white/10"
            aria-label="Đóng"
          >
            <X size={16} />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto">
          {errorMsg && (
            <div className="mx-3 mt-2.5 flex items-center gap-2 rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-700 dark:border-red-500/40 dark:bg-red-950/40 dark:text-red-200">
              <AlertTriangle size={14} className="shrink-0" />
              <span>{errorMsg}</span>
            </div>
          )}

          {/* Section 1: Chọn 1 hoặc nhiều đơn con đã giao */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2 dark:border-slate-700 dark:bg-slate-800/80">
            <span className="text-[11px] font-bold uppercase text-sky-800 dark:text-sky-300">
              1. Chọn các đơn đã giao thành công (DELIVERED) cùng NVGH ({selectedTargets.length} đã chọn)
            </span>
            <div className="flex flex-wrap items-center gap-3">
              <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] font-medium text-slate-600 dark:text-slate-300">
                <input
                  type="checkbox"
                  checked={includeInProgress}
                  onChange={(e) => setIncludeInProgress(e.target.checked)}
                  className="rounded border-slate-300"
                />
                Hiện cả đơn đang giao / giao 1 phần
              </label>
              <div className="relative w-60">
                <Search size={12} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Tìm mã đơn, mã KH, tên KH..."
                  className={`${inputCls} pl-6 font-normal normal-case`}
                />
              </div>
            </div>
          </div>

          <div className="max-h-60 overflow-y-auto border-b border-slate-200 dark:border-slate-700">
            <table className="w-full border-collapse text-left">
              <thead className="sticky top-0 bg-slate-100 text-[10px] font-semibold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                <tr className="border-b border-slate-200 dark:border-slate-700">
                  <th className="w-10 px-2 py-1.5 text-center">Chọn</th>
                  <th className="px-2 py-1.5">Mã đơn đã giao</th>
                  <th className="px-2 py-1.5 text-center">Trạng thái</th>
                  <th className="px-2 py-1.5">NVGH</th>
                  <th className="px-2 py-1.5">Đơn gốc tách</th>
                  <th className="px-2 py-1.5">Khách hàng</th>
                  <th className="px-2 py-1.5 text-center">Ngày</th>
                  <th className="px-2 py-1.5 text-center">Tổng SL</th>
                  <th className="px-2 py-1.5 text-right">Thành tiền</th>
                </tr>
              </thead>
              <tbody>
                {loadingCandidates ? (
                  <tr>
                    <td colSpan={9} className="px-3 py-6 text-center text-xs text-slate-500 dark:text-slate-400">
                      <Loader2 size={14} className="mr-1.5 inline animate-spin text-sky-600" />
                      Đang tải danh sách đơn hàng...
                    </td>
                  </tr>
                ) : candidates.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="px-4 py-6 text-center text-xs text-slate-500 dark:text-slate-400">
                      <div>
                        Không tìm thấy đơn {includeInProgress ? "đã giao / đang giao" : "đã giao thành công (DELIVERED)"} nào khả dụng để khớp.
                      </div>
                      {!includeInProgress && (
                        <div className="mt-1 text-[11px] text-slate-400 dark:text-slate-500">
                          Gợi ý: Nếu đơn Ngày 1 chưa bấm xác nhận giao xong (hoặc chưa bấm &ldquo;Chốt giao 1 phần&rdquo;), hãy tick ô &ldquo;Hiện cả đơn đang giao / giao 1 phần&rdquo; ở góc trên để kiểm tra.
                        </div>
                      )}
                    </td>
                  </tr>
                ) : (
                  candidates.map((c) => {
                    const isDelivered = (c.delivery_status || "DELIVERED") === "DELIVERED";
                    const checked = selectedTargets.includes(c.order_number);
                    return (
                      <tr
                        key={c.order_number}
                        onClick={() => isDelivered && toggleTarget(c.order_number)}
                        className={`border-b border-slate-100 text-[11px] even:bg-amber-50/40 dark:border-slate-800 dark:even:bg-slate-800/35 ${
                          isDelivered
                            ? "cursor-pointer hover:bg-sky-50/50 dark:hover:bg-slate-800/75"
                            : "opacity-65"
                        } ${checked ? "bg-sky-50 dark:bg-sky-950/35" : ""}`}
                        title={
                          isDelivered
                            ? undefined
                            : "Đơn này chưa ở trạng thái Đã giao (DELIVERED) — cần xác nhận giao xong hoặc Chốt giao 1 phần trước khi khớp"
                        }
                      >
                        <td className="px-2 py-1.5 text-center" onClick={(e) => e.stopPropagation()}>
                          <input
                            type="checkbox"
                            disabled={!isDelivered}
                            checked={checked}
                            onChange={() => toggleTarget(c.order_number)}
                          />
                        </td>
                        <td className="px-2 py-1.5 font-mono font-semibold text-slate-800 dark:text-slate-100">
                          {c.order_number}
                        </td>
                        <td className="px-2 py-1.5 text-center">
                          {renderDeliveryStatusBadge(c.delivery_status)}
                        </td>
                        <td className="px-2 py-1.5 text-slate-700 dark:text-slate-200">
                          {c.delivery_employee_code || c.delivery_employee_name ? (
                            <span className="text-[11px] font-medium">
                              <span className="font-mono text-[10px] text-slate-500 dark:text-slate-400">
                                {c.delivery_employee_code}
                              </span>
                              {c.delivery_employee_name ? ` - ${c.delivery_employee_name}` : ""}
                            </span>
                          ) : (
                            <span className="text-[10px] text-red-500">Chưa gắn NVGH</span>
                          )}
                        </td>
                        <td className="px-2 py-1.5">
                          {c.parent_order_number ? (
                            <div className="flex items-center gap-1.5">
                              <span className="font-mono text-[10px] font-semibold text-purple-700 dark:text-purple-400">
                                {c.parent_order_number}
                              </span>
                              {isDelivered && (
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    selectSameParent(c.parent_order_number!, c.delivery_employee_id);
                                  }}
                                  className="rounded border border-purple-200 bg-purple-50 px-1.5 py-0.5 text-[9px] font-semibold text-purple-700 hover:bg-purple-100 dark:border-purple-500/40 dark:bg-purple-950/50 dark:text-purple-300"
                                >
                                  Chọn cả nhóm
                                </button>
                              )}
                            </div>
                          ) : (
                            <span className="text-slate-400 dark:text-slate-500">—</span>
                          )}
                        </td>
                        <td className="px-2 py-1.5 text-slate-700 dark:text-slate-200">
                          <span className="mr-1 font-mono text-[10px] text-slate-500 dark:text-slate-400">
                            {c.customer_code}
                          </span>
                          {c.customer_name}
                        </td>
                        <td className="px-2 py-1.5 text-center tabular-nums text-slate-600 dark:text-slate-300">
                          {c.order_date || "—"}
                        </td>
                        <td className="px-2 py-1.5 text-center font-semibold tabular-nums text-slate-800 dark:text-slate-100">
                          {formatNumber(c.total_qty)}
                        </td>
                        <td className="px-2 py-1.5 text-right font-medium tabular-nums text-slate-700 dark:text-slate-200">
                          {formatNumber(c.total_amount)}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>

          {/* Section 2: Bảng đối chiếu từng SKU */}
          <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold uppercase text-sky-800 dark:border-slate-700 dark:bg-slate-800/80 dark:text-sky-300">
            2. Đối chiếu từng sản phẩm: Đơn DMS mới ({newOrderNumber}) ↔ Tổng {selectedTargets.length} đơn đã giao
          </div>

          <div className="px-3 py-2.5">
            {selectedTargets.length === 0 ? (
              <p className="py-4 text-center text-xs text-slate-500 dark:text-slate-400">
                Tick chọn ít nhất 1 đơn đã giao ở bảng trên để hệ thống tự động đối chiếu số lượng &amp; thành tiền.
              </p>
            ) : loadingPreview ? (
              <p className="py-4 text-center text-xs text-slate-500 dark:text-slate-400">
                <Loader2 size={14} className="mr-1.5 inline animate-spin text-sky-600" />
                Đang đối chiếu từng sản phẩm...
              </p>
            ) : activePreview ? (
              <div className="space-y-2">
                {activePreview.errors.length > 0 && (
                  <div className="space-y-0.5 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-[11px] text-red-700 dark:border-red-500/40 dark:bg-red-950/40 dark:text-red-200">
                    {activePreview.errors.map((err, i) => (
                      <div key={i}>• {err}</div>
                    ))}
                  </div>
                )}
                {activePreview.warnings.length > 0 && (
                  <div className="space-y-0.5 rounded border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800 dark:border-amber-500/40 dark:bg-amber-950/40 dark:text-amber-200">
                    {activePreview.warnings.map((w, i) => (
                      <div key={i}>• {w}</div>
                    ))}
                  </div>
                )}

                {activePreview.delivery_employee_id && (
                  <div
                    className={`flex flex-wrap items-center justify-between gap-2 rounded border px-2.5 py-1.5 text-[11px] ${
                      activePreview.diff_amount >= 1
                        ? "border-rose-200 bg-rose-50 text-rose-800 dark:border-rose-500/40 dark:bg-rose-950/40 dark:text-rose-200"
                        : activePreview.diff_amount <= -1
                        ? "border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-500/40 dark:bg-emerald-950/40 dark:text-emerald-200"
                        : "border-slate-200 bg-slate-50 text-slate-700 dark:border-slate-700 dark:bg-slate-800/60 dark:text-slate-200"
                    }`}
                  >
                    <div>
                      <span className="font-semibold">NVGH áp dụng:</span>{" "}
                      <span className="font-mono font-bold">
                        {activePreview.delivery_employee_code}
                      </span>{" "}
                      - {activePreview.delivery_employee_name}
                    </div>
                    <div className="font-semibold tabular-nums">
                      {activePreview.diff_amount >= 1 ? (
                        <>Ghi TĂNG công nợ NVGH: +{formatNumber(activePreview.diff_amount)}đ</>
                      ) : activePreview.diff_amount <= -1 ? (
                        <>GIẢM TRỪ công nợ NVGH: -{formatNumber(Math.abs(activePreview.diff_amount))}đ</>
                      ) : (
                        <>Không phát sinh chênh lệch công nợ (0đ)</>
                      )}
                    </div>
                  </div>
                )}

                <div className="overflow-x-auto border border-slate-200 dark:border-slate-700">
                  <table className="w-full border-collapse text-left">
                    <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                      <tr>
                        <th className="px-2 py-1.5">Mã SP</th>
                        <th className="px-2 py-1.5">Tên sản phẩm</th>
                        <th className="px-2 py-1.5 text-center">SL Đơn mới</th>
                        <th className="px-2 py-1.5 text-center">SL Tổng đã giao</th>
                        <th className="px-2 py-1.5 text-center">Chênh lệch SL</th>
                        <th className="px-2 py-1.5 text-right">Tiền Đơn mới</th>
                        <th className="px-2 py-1.5 text-right">Tiền Tổng đã giao</th>
                        <th className="px-2 py-1.5 text-center">Kết quả</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activePreview.comparison_lines.map((ln) => (
                        <tr
                          key={ln.sku}
                          className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 dark:border-slate-800 dark:even:bg-slate-800/35"
                        >
                          <td className="px-2 py-1 font-mono font-semibold text-slate-700 dark:text-slate-200">
                            {ln.sku}
                          </td>
                          <td className="px-2 py-1 text-slate-800 dark:text-slate-100">{ln.product_name}</td>
                          <td className="px-2 py-1 text-center font-semibold tabular-nums text-slate-800 dark:text-slate-100">
                            {formatNumber(ln.new_qty)}
                          </td>
                          <td className="px-2 py-1 text-center font-semibold tabular-nums text-slate-800 dark:text-slate-100">
                            {formatNumber(ln.target_qty)}
                          </td>
                          <td
                            className={`px-2 py-1 text-center font-bold tabular-nums ${
                              Math.abs(ln.diff_qty) > 1e-4
                                ? "text-red-600 dark:text-red-400"
                                : "text-emerald-700 dark:text-emerald-400"
                            }`}
                          >
                            {ln.diff_qty === 0 ? "0" : formatNumber(ln.diff_qty)}
                          </td>
                          <td className="px-2 py-1 text-right font-medium tabular-nums text-slate-700 dark:text-slate-200">
                            {formatNumber(ln.new_amount)}
                          </td>
                          <td className="px-2 py-1 text-right font-medium tabular-nums text-slate-700 dark:text-slate-200">
                            {formatNumber(ln.target_amount)}
                          </td>
                          <td className="px-2 py-1 text-center">
                            {Math.abs(ln.diff_qty) <= 1e-4 ? (
                              <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-bold text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300">
                                Khớp
                              </span>
                            ) : (
                              <span className="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-bold text-red-700 dark:bg-red-950/60 dark:text-red-300">
                                Lệch SL
                              </span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                    <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-700 dark:border-slate-700 dark:bg-slate-800/80 dark:text-slate-200">
                      <tr>
                        <td colSpan={2} className="px-2 py-1.5 text-right uppercase">
                          Tổng cộng
                        </td>
                        <td className="px-2 py-1.5 text-center font-bold tabular-nums">
                          {formatNumber(activePreview.total_new_qty)}
                        </td>
                        <td className="px-2 py-1.5 text-center font-bold tabular-nums">
                          {formatNumber(activePreview.total_target_qty)}
                        </td>
                        <td
                          className={`px-2 py-1.5 text-center font-bold tabular-nums ${
                            Math.abs(activePreview.diff_qty) > 1e-4
                              ? "text-red-600 dark:text-red-400"
                              : "text-emerald-700 dark:text-emerald-400"
                          }`}
                        >
                          {activePreview.diff_qty === 0 ? "0" : formatNumber(activePreview.diff_qty)}
                        </td>
                        <td className="px-2 py-1.5 text-right font-bold tabular-nums">
                          {formatNumber(activePreview.total_new_amount)}
                        </td>
                        <td className="px-2 py-1.5 text-right font-bold tabular-nums">
                          {formatNumber(activePreview.total_target_amount)}
                        </td>
                        <td className="px-2 py-1.5 text-center">
                          {activePreview.can_confirm ? (
                            <span className="font-bold text-emerald-700 dark:text-emerald-400">✓ Sẵn sàng</span>
                          ) : (
                            <span className="font-bold text-red-600 dark:text-red-400">✕ Chưa khớp</span>
                          )}
                        </td>
                      </tr>
                    </tfoot>
                  </table>
                </div>
              </div>
            ) : null}
          </div>
        </div>

        {/* Footer - GEMINI.md standard */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2 dark:border-slate-700 dark:bg-slate-800/90">
          <span className="text-[10px] text-slate-500 dark:text-slate-400">
            Xác nhận sẽ chuyển đơn {newOrderNumber} sang &ldquo;Giao 1 phần/ Đã hủy&rdquo;, tự hủy DO nháp và hạch toán chênh lệch giá (nếu có) vào công nợ NVGH.
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              disabled={submitting}
              className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
            >
              Đóng
            </button>
            <button
              type="button"
              disabled={!activePreview?.can_confirm || submitting}
              onClick={() => void handleConfirm()}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300 dark:disabled:bg-slate-700 dark:disabled:text-slate-400"
            >
              {submitting ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
              {submitting ? "Đang xác nhận..." : "Xác nhận khớp đơn"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

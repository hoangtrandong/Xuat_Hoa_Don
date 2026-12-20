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
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function ReconcileReplacedOrderModal({
  isOpen,
  onClose,
  newOrderNumber,
  onSuccess,
}: ReconcileReplacedOrderModalProps) {
  const [search, setSearch] = useState("");
  const [candidates, setCandidates] = useState<ReconcileCandidate[]>([]);
  const [loadingCandidates, setLoadingCandidates] = useState(false);
  const [selectedTargets, setSelectedTargets] = useState<string[]>([]);

  const [preview, setPreview] = useState<ReconcilePreview | null>(null);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");

  const loadCandidates = useCallback(
    async (q: string) => {
      if (!newOrderNumber) return;
      setLoadingCandidates(true);
      setErrorMsg("");
      try {
        const res = await apiFetch(
          `${API_URL}/sync/vinamilk-orders/reconcile-candidates?new_order_number=${encodeURIComponent(
            newOrderNumber
          )}&search=${encodeURIComponent(q)}&limit=80`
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
    setSearch("");
    setSelectedTargets([]);
    setPreview(null);
    setErrorMsg("");
    void loadCandidates("");
  }, [isOpen, newOrderNumber, loadCandidates]);

  useEffect(() => {
    if (!isOpen) return;
    const timer = setTimeout(() => {
      void loadCandidates(search);
    }, 250);
    return () => clearTimeout(timer);
  }, [search, isOpen, loadCandidates]);

  useEffect(() => {
    if (!isOpen || selectedTargets.length === 0) {
      setPreview(null);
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

  if (!isOpen) return null;

  function toggleTarget(orderNum: string) {
    setSelectedTargets((prev) =>
      prev.includes(orderNum) ? prev.filter((x) => x !== orderNum) : [...prev, orderNum]
    );
  }

  function selectSameParent(parentNum: string) {
    const siblings = candidates
      .filter((c) => c.parent_order_number === parentNum)
      .map((c) => c.order_number);
    setSelectedTargets((prev) => Array.from(new Set([...prev, ...siblings])));
  }

  async function handleConfirm() {
    if (!preview?.can_confirm) return;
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

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-3">
      <div className="flex max-h-[90vh] w-full max-w-5xl flex-col overflow-hidden border border-slate-400 bg-white shadow-lg">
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
          >
            <X size={16} />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto">
          {errorMsg && (
            <div className="mx-3 mt-2 flex items-center gap-2 border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
              <AlertTriangle size={14} className="shrink-0" />
              <span>{errorMsg}</span>
            </div>
          )}

          {/* Section 1: Chọn 1 hoặc nhiều đơn con đã giao */}
          <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold uppercase text-sky-800 flex items-center justify-between gap-2">
            <span>1. Chọn các đơn đã giao thành công (DELIVERED) cần khớp ({selectedTargets.length} đã chọn)</span>
            <div className="relative w-64">
              <Search size={12} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Tìm mã đơn, mã KH, tên KH..."
                className={`${inputCls} pl-6 font-normal normal-case`}
              />
            </div>
          </div>

          <div className="border-b border-slate-200 max-h-56 overflow-y-auto">
            <table className="w-full border-collapse text-left">
              <thead className="sticky top-0 bg-slate-100 text-[10px] font-semibold text-slate-600">
                <tr>
                  <th className="px-2 py-1.5 w-8 text-center">Chọn</th>
                  <th className="px-2 py-1.5">Mã đơn đã giao</th>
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
                    <td colSpan={7} className="px-3 py-6 text-center text-xs text-slate-500">
                      <Loader2 size={14} className="inline animate-spin mr-1.5 text-sky-600" />
                      Đang tải các đơn đã giao thành công...
                    </td>
                  </tr>
                ) : candidates.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="px-3 py-6 text-center text-xs text-slate-500">
                      Không tìm thấy đơn đã giao thành công nào khả dụng để khớp.
                    </td>
                  </tr>
                ) : (
                  candidates.map((c) => {
                    const checked = selectedTargets.includes(c.order_number);
                    return (
                      <tr
                        key={c.order_number}
                        onClick={() => toggleTarget(c.order_number)}
                        className={`cursor-pointer border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50 ${
                          checked ? "bg-sky-50" : ""
                        }`}
                      >
                        <td className="px-2 py-1.5 text-center" onClick={(e) => e.stopPropagation()}>
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleTarget(c.order_number)}
                          />
                        </td>
                        <td className="px-2 py-1.5 font-mono font-semibold text-slate-800">
                          {c.order_number}
                        </td>
                        <td className="px-2 py-1.5">
                          {c.parent_order_number ? (
                            <div className="flex items-center gap-1.5">
                              <span className="font-mono text-[10px] text-purple-700 font-semibold">
                                {c.parent_order_number}
                              </span>
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  selectSameParent(c.parent_order_number!);
                                }}
                                className="rounded border border-purple-200 bg-purple-50 px-1.5 py-0.5 text-[9px] font-semibold text-purple-700 hover:bg-purple-100"
                              >
                                Chọn cả nhóm
                              </button>
                            </div>
                          ) : (
                            <span className="text-slate-400">—</span>
                          )}
                        </td>
                        <td className="px-2 py-1.5 text-slate-700">
                          <span className="font-mono text-[10px] text-slate-500 mr-1">{c.customer_code}</span>
                          {c.customer_name}
                        </td>
                        <td className="px-2 py-1.5 text-center text-slate-600">{c.order_date || "—"}</td>
                        <td className="px-2 py-1.5 text-center font-semibold">{formatNumber(c.total_qty)}</td>
                        <td className="px-2 py-1.5 text-right font-medium text-slate-700">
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
          <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold uppercase text-sky-800">
            2. Đối chiếu từng sản phẩm: Đơn DMS mới ({newOrderNumber}) ↔ Tổng {selectedTargets.length} đơn đã giao
          </div>

          <div className="px-3 py-2.5">
            {selectedTargets.length === 0 ? (
              <p className="py-4 text-center text-xs text-slate-500">
                Tick chọn ít nhất 1 đơn đã giao ở bảng trên để hệ thống tự động đối chiếu số lượng & thành tiền.
              </p>
            ) : loadingPreview ? (
              <p className="py-4 text-center text-xs text-slate-500">
                <Loader2 size={14} className="inline animate-spin mr-1.5 text-sky-600" />
                Đang đối chiếu từng sản phẩm...
              </p>
            ) : preview ? (
              <div className="space-y-2">
                {preview.errors.length > 0 && (
                  <div className="rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-[11px] text-red-700 space-y-0.5">
                    {preview.errors.map((err, i) => (
                      <div key={i}>• {err}</div>
                    ))}
                  </div>
                )}
                {preview.warnings.length > 0 && (
                  <div className="rounded border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800 space-y-0.5">
                    {preview.warnings.map((w, i) => (
                      <div key={i}>• {w}</div>
                    ))}
                  </div>
                )}

                <div className="overflow-x-auto border border-slate-200">
                  <table className="w-full border-collapse text-left">
                    <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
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
                      {preview.comparison_lines.map((ln) => (
                        <tr
                          key={ln.sku}
                          className="border-b border-slate-100 text-[11px] even:bg-amber-50/40"
                        >
                          <td className="px-2 py-1 font-mono font-semibold text-slate-700">{ln.sku}</td>
                          <td className="px-2 py-1 text-slate-800">{ln.product_name}</td>
                          <td className="px-2 py-1 text-center font-semibold">{formatNumber(ln.new_qty)}</td>
                          <td className="px-2 py-1 text-center font-semibold">{formatNumber(ln.target_qty)}</td>
                          <td
                            className={`px-2 py-1 text-center font-bold ${
                              Math.abs(ln.diff_qty) > 1e-4 ? "text-red-600" : "text-emerald-700"
                            }`}
                          >
                            {ln.diff_qty === 0 ? "0" : formatNumber(ln.diff_qty)}
                          </td>
                          <td className="px-2 py-1 text-right font-medium text-slate-700">
                            {formatNumber(ln.new_amount)}
                          </td>
                          <td className="px-2 py-1 text-right font-medium text-slate-700">
                            {formatNumber(ln.target_amount)}
                          </td>
                          <td className="px-2 py-1 text-center">
                            {Math.abs(ln.diff_qty) <= 1e-4 ? (
                              <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-bold text-emerald-700">
                                Khớp
                              </span>
                            ) : (
                              <span className="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-bold text-red-700">
                                Lệch SL
                              </span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                    <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-700">
                      <tr>
                        <td colSpan={2} className="px-2 py-1.5 text-right uppercase">
                          Tổng cộng
                        </td>
                        <td className="px-2 py-1.5 text-center font-bold">{formatNumber(preview.total_new_qty)}</td>
                        <td className="px-2 py-1.5 text-center font-bold">{formatNumber(preview.total_target_qty)}</td>
                        <td
                          className={`px-2 py-1.5 text-center font-bold ${
                            Math.abs(preview.diff_qty) > 1e-4 ? "text-red-600" : "text-emerald-700"
                          }`}
                        >
                          {preview.diff_qty === 0 ? "0" : formatNumber(preview.diff_qty)}
                        </td>
                        <td className="px-2 py-1.5 text-right font-bold">{formatNumber(preview.total_new_amount)}</td>
                        <td className="px-2 py-1.5 text-right font-bold">{formatNumber(preview.total_target_amount)}</td>
                        <td className="px-2 py-1.5 text-center">
                          {preview.can_confirm ? (
                            <span className="text-emerald-700 font-bold">✓ Sẵn sàng</span>
                          ) : (
                            <span className="text-red-600 font-bold">✕ Chưa khớp</span>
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
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">
            Xác nhận sẽ tự hủy DO nháp của đơn {newOrderNumber}, không xuất kho lần 2 và không xuất trùng HĐĐT.
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              disabled={submitting}
              className="rounded bg-red-700 hover:bg-red-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
            >
              Đóng
            </button>
            <button
              type="button"
              disabled={!preview?.can_confirm || submitting}
              onClick={() => void handleConfirm()}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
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

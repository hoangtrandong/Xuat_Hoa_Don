"use client";

import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardPlus,
  Loader2,
  Search,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber, formatVNDFull } from "@/lib/format";

interface PendingOrderForDO {
  order_number: string;
  order_date: string | null;
  store_id: number | null;
  store_code: string | null;
  store_name: string | null;
  customer_code: string | null;
  customer_name: string | null;
  customer_address: string | null;
  total_qty: number;
  total_amount: number;
  line_count: number;
  already_exported: boolean;
  delivery_request_code: string | null;
  employee_code: string | null;
}

interface CreateDeliveryOrdersModalProps {
  open: boolean;
  onClose: () => void;
  onCreated: (count: number) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function CreateDeliveryOrdersModal({
  open,
  onClose,
  onCreated,
}: CreateDeliveryOrdersModalProps) {
  const [search, setSearch] = useState("");
  const [orders, setOrders] = useState<PendingOrderForDO[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [autoMergeByStore, setAutoMergeByStore] = useState(true);
  const [note, setNote] = useState("");
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const fetchPending = useCallback(async (q: string) => {
    setLoading(true);
    setError("");
    try {
      const res = await apiFetch(
        `${API_URL}/delivery-orders/pending-orders?search=${encodeURIComponent(q)}&limit=100`
      );
      if (!res.ok) throw new Error("Không thể tải danh sách đơn hàng chờ tạo DO.");
      const data: PendingOrderForDO[] = await res.json();
      setOrders(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi tải danh sách đơn hàng.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setSelected([]);
    setNote("");
    setSearch("");
    setAutoMergeByStore(true);
    void fetchPending("");
  }, [open, fetchPending]);

  useEffect(() => {
    if (!open) return;
    const t = setTimeout(() => void fetchPending(search), 250);
    return () => clearTimeout(t);
  }, [search, open, fetchPending]);

  if (!open) return null;

  const allSelected = orders.length > 0 && selected.length === orders.length;

  function toggleOrder(orderNumber: string) {
    setSelected((prev) =>
      prev.includes(orderNumber)
        ? prev.filter((x) => x !== orderNumber)
        : [...prev, orderNumber]
    );
  }

  function toggleAll() {
    if (allSelected) {
      setSelected([]);
    } else {
      setSelected(orders.map((o) => o.order_number));
    }
  }

  async function handleSubmit() {
    if (selected.length === 0) return;
    setSubmitting(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/from-orders`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          order_numbers: selected,
          auto_merge_by_store: autoMergeByStore,
          note: note.trim() || undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail ?? "Không thể tạo Lệnh Giao Hàng.");
      }
      onCreated(Array.isArray(data) ? data.length : 1);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi khi tạo Lệnh Giao Hàng.");
    } finally {
      setSubmitting(false);
    }
  }

  const selectedOrders = orders.filter((o) => selected.includes(o.order_number));
  const selectedTotalAmt = selectedOrders.reduce((s, o) => s + Number(o.total_amount || 0), 0);
  const selectedTotalQty = selectedOrders.reduce((s, o) => s + Number(o.total_qty || 0), 0);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <div className="flex max-h-[90vh] w-full max-w-4xl flex-col border border-slate-400 bg-white shadow-lg">
        {/* Header */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <ClipboardPlus size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              Tạo Lệnh Giao Hàng (DO) trực tiếp từ Đơn hàng DMS
            </h2>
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
        <div className="flex-1 overflow-y-auto px-3 py-2.5 space-y-2.5">
          {error && (
            <div className="flex items-center gap-2 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
              <AlertTriangle size={14} className="shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <div className="grid gap-2 sm:grid-cols-12 sm:items-end">
            <div className="sm:col-span-6">
              <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                Tìm đơn hàng chưa có Lệnh Giao Hàng
              </label>
              <div className="relative">
                <Search
                  size={13}
                  className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400"
                />
                <input
                  type="text"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Nhập số đơn, mã KH, tên khách hàng..."
                  className={`${inputCls} pl-7`}
                />
              </div>
            </div>
            <div className="sm:col-span-6 flex items-center pb-1">
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-700">
                <input
                  type="checkbox"
                  checked={autoMergeByStore}
                  onChange={(e) => setAutoMergeByStore(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600 focus:ring-sky-500"
                />
                <span>
                  <strong>Tự động gộp thành DO Tổng</strong> cho các đơn cùng Cửa hàng / Khách hàng trong cùng ngày
                </span>
              </label>
            </div>
          </div>

          <div className="max-h-80 overflow-y-auto rounded border border-slate-200">
            <table className="w-full border-collapse text-left">
              <thead className="sticky top-0 bg-slate-100 text-[10px] font-semibold uppercase text-slate-600">
                <tr>
                  <th className="w-8 px-2 py-1.5 text-center">
                    <input
                      type="checkbox"
                      checked={allSelected}
                      onChange={toggleAll}
                      className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600"
                    />
                  </th>
                  <th className="px-2 py-1.5">Số đơn / Ngày</th>
                  <th className="px-2 py-1.5">Cửa hàng / Khách hàng</th>
                  <th className="px-2 py-1.5 text-center">SL</th>
                  <th className="px-2 py-1.5 text-right">Giá trị</th>
                  <th className="px-2 py-1.5">Trạng thái kho</th>
                </tr>
              </thead>
              <tbody>
                {loading ? (
                  <tr>
                    <td colSpan={6} className="py-8 text-center text-xs text-slate-500">
                      <Loader2 size={15} className="mr-1.5 inline animate-spin text-sky-600" />
                      Đang tải đơn hàng...
                    </td>
                  </tr>
                ) : orders.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-8 text-center text-xs text-slate-400">
                      Không có đơn hàng nào chưa tạo Lệnh Giao Hàng.
                    </td>
                  </tr>
                ) : (
                  orders.map((o) => {
                    const checked = selected.includes(o.order_number);
                    return (
                      <tr
                        key={o.order_number}
                        onClick={() => toggleOrder(o.order_number)}
                        className={`cursor-pointer border-b border-slate-100 text-[11px] ${
                          checked
                            ? "bg-sky-100/80 font-medium"
                            : "even:bg-amber-50/40 hover:bg-sky-50/50"
                        }`}
                      >
                        <td className="px-2 py-1.5 text-center">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => {}}
                            className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600"
                          />
                        </td>
                        <td className="px-2 py-1.5">
                          <div className="font-bold text-slate-800">{o.order_number}</div>
                          <div className="text-[10px] text-slate-500">{o.order_date ?? "—"}</div>
                        </td>
                        <td className="px-2 py-1.5">
                          <div className="font-semibold text-slate-800">
                            {o.store_name || o.customer_name || "—"}
                          </div>
                          <div className="text-[10px] text-slate-500">
                            {o.customer_code ? `[${o.customer_code}] ` : ""}
                            {o.customer_address || ""}
                          </div>
                        </td>
                        <td className="px-2 py-1.5 text-center font-semibold text-slate-700">
                          {formatNumber(o.total_qty)}
                        </td>
                        <td className="px-2 py-1.5 text-right font-semibold text-slate-800">
                          {formatVNDFull(o.total_amount)}
                        </td>
                        <td className="px-2 py-1.5 text-[10px]">
                          {o.already_exported ? (
                            <span className="rounded bg-amber-100 px-1.5 py-0.5 font-semibold text-amber-800">
                              Đã có PXK ({o.delivery_request_code})
                            </span>
                          ) : (
                            <span className="rounded bg-emerald-100 px-1.5 py-0.5 font-semibold text-emerald-700">
                              Chưa xuất kho
                            </span>
                          )}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>

          <div>
            <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
              Ghi chú Lệnh Giao Hàng (tùy chọn)
            </label>
            <input
              type="text"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="VD: Giao tuyến sáng Quận 7..."
              className={inputCls}
            />
          </div>
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-600">
            Đã chọn <strong>{selected.length}</strong> đơn · Tổng SL:{" "}
            <strong>{formatNumber(selectedTotalQty)}</strong> · Tổng tiền:{" "}
            <strong>{formatVNDFull(selectedTotalAmt)}</strong>
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
            >
              Đóng
            </button>
            <button
              type="button"
              disabled={selected.length === 0 || submitting}
              onClick={() => void handleSubmit()}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
            >
              {submitting ? (
                <Loader2 size={13} className="animate-spin" />
              ) : (
                <CheckCircle2 size={13} />
              )}
              Tạo Lệnh Giao Hàng ({selected.length})
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Truck,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber, formatVNDFull, splitCartons } from "@/lib/format";
import type { DeliveryOrderRecord } from "./DeliveryOrderDetailModal";

interface WarehouseOpt {
  id: number;
  code: string;
  name: string;
}

interface DispatchPreviewPick {
  lot_id: number | null;
  location_code: string | null;
  lot_number: string | null;
  expiry_date: string | null;
  quantity: number;
  cartons: number;
  loose_boxes: number;
  allocation_strategy: string;
}

interface DispatchPreviewItem {
  product_id: number;
  invoice_product_id?: number | null;
  sku: string;
  product_name: string;
  unit_name?: string | null;
  mapped_to_invoice_product?: boolean;
  source_dms_skus?: string[];
  boxes_per_carton: number;
  quantity: number;
  cartons: number;
  loose_boxes: number;
  available_quantity: number;
  planned_quantity: number;
  shortage_quantity: number;
  picks: DispatchPreviewPick[];
}

interface DispatchEmployeeDebtPreview {
  employee_id: number;
  employee_code: string;
  employee_name: string;
  current_debt: number;
  pending_delivery_debt: number;
  trip_amount: number;
  projected_debt: number;
  debt_limit: number;
  is_over_limit: boolean;
}

interface DispatchPreview {
  warehouse_id: number;
  total_dos: number;
  total_orders: number;
  total_qty: number;
  total_amount: number;
  items: DispatchPreviewItem[];
  employee_debt: DispatchEmployeeDebtPreview | null;
  can_submit: boolean;
  errors: string[];
  warnings: string[];
}

interface DispatchDeliveryOrdersModalProps {
  selectedDOs: DeliveryOrderRecord[];
  onClose: () => void;
  onDispatched: (drCode: string, count: number, submittedToWarehouse?: boolean) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

function fmtDateShort(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return `${String(d.getDate()).padStart(2, "0")}/${String(d.getMonth() + 1).padStart(2, "0")}/${d.getFullYear()}`;
}

export default function DispatchDeliveryOrdersModal({
  selectedDOs,
  onClose,
  onDispatched,
}: DispatchDeliveryOrdersModalProps) {
  const [warehouses, setWarehouses] = useState<WarehouseOpt[]>([]);

  const [warehouseId, setWarehouseId] = useState<string>("");
  const [employeeId, setEmployeeId] = useState<string>("");
  const [routeCode, setRouteCode] = useState("");
  const [note, setNote] = useState("");
  const [submitToWarehouse, setSubmitToWarehouse] = useState(true);

  const [preview, setPreview] = useState<DispatchPreview | null>(null);
  const [droppedIds, setDroppedIds] = useState<number[]>([]);
  const [checkingFefo, setCheckingFefo] = useState(false);

  const activeDOs = useMemo(
    () => selectedDOs.filter((d) => !droppedIds.includes(d.id)),
    [selectedDOs, droppedIds]
  );

  const unassignedDOs = useMemo(
    () => activeDOs.filter((d) => !d.employee_id),
    [activeDOs]
  );

  const assignedDriverLabels = useMemo(() => {
    const map = new Map<number, string>();
    for (const d of activeDOs) {
      if (d.employee_id) {
        const label = d.employee_code
          ? `${d.employee_code}${d.employee_name ? ` - ${d.employee_name}` : ""}`
          : d.employee_name || `NV #${d.employee_id}`;
        map.set(d.employee_id, label);
      }
    }
    return Array.from(map.values());
  }, [activeDOs]);

  // Thuật toán FIFO: sắp xếp DO cũ nhất trước, trừ dần tồn kho khả dụng, đề xuất bỏ các DO ngày mới bị thiếu hàng
  const fifoDropSuggestions = useMemo(() => {
    if (!preview || !preview.items.some((it) => it.shortage_quantity > 0)) return [];
    const availBySku = new Map<string, number>();
    const skuToCanonical = new Map<string, string>();
    for (const pItem of preview.items) {
      const canon = (pItem.sku || "").trim().toUpperCase();
      availBySku.set(canon, Number(pItem.available_quantity || 0));
      skuToCanonical.set(canon, canon);
      for (const dmsSku of pItem.source_dms_skus || []) {
        skuToCanonical.set((dmsSku || "").trim().toUpperCase(), canon);
      }
    }
    const sorted = [...activeDOs].sort((a, b) => {
      const da = a.planned_date || a.created_at || "";
      const db = b.planned_date || b.created_at || "";
      if (da !== db) return da.localeCompare(db);
      return a.id - b.id;
    });
    const toDrop: Array<{ doRec: DeliveryOrderRecord; shortSkus: string[] }> = [];
    for (const d of sorted) {
      const needByCanon = new Map<string, number>();
      for (const it of d.items || []) {
        const rawKey = (it.invoice_product_code || it.sku || "").trim().toUpperCase();
        const canon = skuToCanonical.get(rawKey) || rawKey;
        needByCanon.set(canon, (needByCanon.get(canon) || 0) + Number(it.quantity || 0));
      }
      const shortSkus: string[] = [];
      for (const [canon, need] of needByCanon.entries()) {
        const avail = availBySku.get(canon);
        if (avail !== undefined && need > avail) {
          shortSkus.push(`${canon} (cần ${need}, còn ${avail})`);
        }
      }
      if (shortSkus.length > 0) {
        toDrop.push({ doRec: d, shortSkus });
      } else {
        for (const [canon, need] of needByCanon.entries()) {
          const avail = availBySku.get(canon);
          if (avail !== undefined) availBySku.set(canon, avail - need);
        }
      }
    }
    return toDrop;
  }, [preview, activeDOs]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (selectedDOs.length === 0) return;
    setError("");
    setPreview(null);
    setDroppedIds([]);
    setSubmitToWarehouse(true);
    const routes = Array.from(
      new Set(
        selectedDOs
          .map((d) => (d.store_route || "").trim())
          .filter(Boolean)
      )
    );
    setRouteCode(routes.length > 0 ? routes.join(", ").slice(0, 60) : "");
    const firstAssigned = selectedDOs.find((d) => d.employee_id);
    if (firstAssigned?.employee_id) {
      setEmployeeId(String(firstAssigned.employee_id));
    } else {
      setEmployeeId("");
    }
    async function loadOptions() {
      try {
        const whRes = await apiFetch(`${API_URL}/inventory/warehouses/`);
        if (whRes.ok) {
          const whs: WarehouseOpt[] = await whRes.json();
          setWarehouses(whs);
          if (whs.length > 0) setWarehouseId(String(whs[0].id));
        } else {
          setError(`Không thể tải danh sách Kho xuất hàng (HTTP ${whRes.status}).`);
        }
      } catch {
        setError("Không thể tải danh sách Kho xuất hàng.");
      }
    }
    void loadOptions();
  }, [selectedDOs.length]);

  const runStockAndFefoCheck = useCallback(async () => {
    if (activeDOs.length === 0 || !warehouseId) {
      setPreview(null);
      return;
    }
    setCheckingFefo(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/preview-dispatch`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          delivery_order_ids: activeDOs.map((d) => d.id),
          warehouse_id: Number(warehouseId),
          employee_id: employeeId ? Number(employeeId) : undefined,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail ?? "Không thể kiểm tra tồn kho & FEFO.");
      }
      setPreview(data);
    } catch (e) {
      setPreview(null);
      setError(e instanceof Error ? e.message : "Lỗi kiểm tra tồn kho & FEFO.");
    } finally {
      setCheckingFefo(false);
    }
  }, [activeDOs, warehouseId, employeeId]);

  useEffect(() => {
    if (activeDOs.length === 0 || !warehouseId) return;
    void runStockAndFefoCheck();
  }, [activeDOs.length, warehouseId, employeeId, runStockAndFefoCheck]);

  if (selectedDOs.length === 0) return null;

  const totalQty = activeDOs.reduce((s, d) => s + Number(d.total_qty || 0), 0);
  const totalAmount = activeDOs.reduce((s, d) => s + Number(d.total_amount || 0), 0);
  const totalOrders = activeDOs.reduce((s, d) => s + Number(d.order_count || d.sources.length || 1), 0);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (unassignedDOs.length > 0) {
      setError(
        `Có ${unassignedDOs.length} Lệnh Giao Hàng chưa được gán Nhân viên giao hàng (NVGH). Vui lòng đóng hộp thoại và gán NVGH trước khi gửi yêu cầu xuất kho.`
      );
      return;
    }
    if (!warehouseId) {
      setError("Vui lòng chọn Kho xuất hàng.");
      return;
    }
    if (submitToWarehouse && preview && !preview.can_submit) {
      setError("Không đủ tồn kho FEFO để gửi trực tiếp tới thủ kho. Vui lòng kiểm tra các dòng thiếu hàng.");
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/dispatch-to-request`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          delivery_order_ids: activeDOs.map((d) => d.id),
          warehouse_id: Number(warehouseId),
          employee_id: employeeId ? Number(employeeId) : undefined,
          route_code: routeCode.trim() || undefined,
          note: note.trim() || undefined,
          submit_to_warehouse: submitToWarehouse,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail ?? "Không thể gửi yêu cầu xuất kho.");
      }
      onDispatched(
        data.delivery_request_code,
        data.assigned_do_count,
        Boolean(data.submitted_to_warehouse)
      );
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi gửi yêu cầu xuất kho.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <form
        onSubmit={handleSubmit}
        className="flex max-h-[92vh] w-full max-w-4xl flex-col border border-slate-400 bg-white shadow-lg"
      >
        {/* Header */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <Truck size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              Kiểm tra Tồn kho &amp; FEFO · Gửi yêu cầu xuất kho tới Thủ kho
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
        <div className="flex-1 overflow-y-auto space-y-2.5 px-3 py-2.5">
          {error && (
            <div className="flex items-center gap-2 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
              <AlertTriangle size={14} className="shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {unassignedDOs.length > 0 && (
            <div className="flex items-center gap-2 rounded border border-red-300 bg-red-50 px-2.5 py-2 text-xs font-medium text-red-700">
              <AlertTriangle size={14} className="shrink-0" />
              <span>
                Có {unassignedDOs.length} DO chưa được gán Nhân viên giao hàng (NVGH):{" "}
                <strong>
                  {unassignedDOs
                    .slice(0, 5)
                    .map((d) => d.code)
                    .join(", ")}
                  {unassignedDOs.length > 5 ? ` (+${unassignedDOs.length - 5} lệnh khác)` : ""}
                </strong>
                . Vui lòng gán NVGH trước khi gửi yêu cầu xuất kho.
              </span>
            </div>
          )}

          {/* Summary */}
          <div className="grid grid-cols-2 gap-2 rounded border border-sky-200 bg-sky-50/50 px-3 py-2 text-xs sm:grid-cols-4">
            <div>
              <span className="block text-[10px] font-semibold text-slate-500">Số Lệnh (DO) / Đơn con</span>
              <span className="font-bold text-slate-800">
                {activeDOs.length} DO ({totalOrders} đơn)
              </span>
            </div>
            <div>
              <span className="block text-[10px] font-semibold text-slate-500">NV Giao hàng đã gán</span>
              <span className="font-bold text-indigo-700">
                {assignedDriverLabels.length > 0 ? assignedDriverLabels.join(", ") : "Chưa gán NVGH"}
              </span>
            </div>
            <div>
              <span className="block text-[10px] font-semibold text-slate-500">Tổng số lượng hàng</span>
              <span className="font-bold text-slate-800">{formatNumber(totalQty)} SP</span>
            </div>
            <div className="text-right">
              <span className="block text-[10px] font-semibold text-slate-500">Tổng công nợ NVGH dự kiến</span>
              <span className="font-bold text-rose-600">{formatVNDFull(totalAmount)}</span>
            </div>
          </div>

          {/* Bước 1: Chọn Kho xuất hàng */}
          <div className="grid gap-x-3 gap-y-2 sm:grid-cols-3">
            <div>
              <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                1. Kho xuất hàng *
              </label>
              <select
                required
                value={warehouseId}
                onChange={(e) => setWarehouseId(e.target.value)}
                className={inputCls}
              >
                <option value="">-- Chọn kho --</option>
                {warehouses.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.code} - {w.name}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                2. Mã tuyến / Khu vực
              </label>
              <input
                type="text"
                value={routeCode}
                onChange={(e) => setRouteCode(e.target.value)}
                placeholder="VD: TUYEN-Q7-SANG"
                className={inputCls}
              />
            </div>

            <div>
              <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                3. Ghi chú gửi thủ kho
              </label>
              <input
                type="text"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="VD: Chuyến 1 xuất gấp..."
                className={inputCls}
              />
            </div>
          </div>

          {/* Gợi ý FIFO: ưu tiên DO ngày cũ, tự động bỏ DO ngày mới bị thiếu tồn */}
          {fifoDropSuggestions.length > 0 && (
            <div className="space-y-2 rounded border border-amber-500/60 bg-amber-950/90 p-2.5 text-xs text-amber-100">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="font-bold text-amber-200">
                  Gợi ý FIFO (Ưu tiên đơn cũ trước): Đề xuất bỏ {fifoDropSuggestions.length} DO ngày mới bị thiếu hàng
                </div>
                <button
                  type="button"
                  onClick={() =>
                    setDroppedIds((prev) => [
                      ...prev,
                      ...fifoDropSuggestions.map((x) => x.doRec.id),
                    ])
                  }
                  className="rounded bg-amber-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-amber-700"
                >
                  Bỏ {fifoDropSuggestions.length} DO thiếu hàng &amp; Check lại FEFO
                </button>
              </div>
              <div className="max-h-28 space-y-1 overflow-y-auto text-[11px]">
                {fifoDropSuggestions.map(({ doRec, shortSkus }) => (
                  <div
                    key={doRec.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded border border-white/10 bg-[#14263d] px-2.5 py-1.5 text-white"
                  >
                    <span>
                      <strong className="font-mono text-sky-300">{doRec.code}</strong>{" "}
                      <span className="text-slate-300">({doRec.planned_date || "—"})</span> —{" "}
                      <span className="font-medium text-white">{doRec.store_name || doRec.customer_name || ""}</span>
                    </span>
                    <span className="font-semibold text-rose-300">{shortSkus.join(", ")}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Kiểm tra hạn mức công nợ NVGH */}
          {preview?.employee_debt && (
            <div
              className={`rounded border px-3 py-2 text-xs ${
                preview.employee_debt.is_over_limit
                  ? "border-amber-300 bg-amber-50 text-amber-900"
                  : "border-emerald-200 bg-emerald-50/60 text-emerald-900"
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-bold">
                  Công nợ NVGH {preview.employee_debt.employee_code} ({preview.employee_debt.employee_name}):
                </span>
                <span>
                  Hiện tại: <strong>{formatVNDFull(preview.employee_debt.current_debt)}</strong> ·
                  Chờ xuất: <strong>{formatVNDFull(preview.employee_debt.pending_delivery_debt)}</strong> ·
                  Dự kiến sau chuyến:{" "}
                  <strong className={preview.employee_debt.is_over_limit ? "text-red-700" : "text-emerald-700"}>
                    {formatVNDFull(preview.employee_debt.projected_debt)}
                  </strong>{" "}
                  / HM {formatVNDFull(preview.employee_debt.debt_limit)}
                </span>
              </div>
            </div>
          )}

          {/* Bước 2: Kiểm tra Tồn kho & Kế hoạch FEFO */}
          <div className="overflow-hidden rounded border border-slate-300">
            <div className="flex items-center justify-between border-b border-sky-100 bg-sky-50/70 px-3 py-1.5">
              <span className="inline-flex items-center gap-1.5 text-[11px] font-bold uppercase text-sky-800">
                <ShieldCheck size={13} />
                Kiểm tra Tồn kho &amp; Phân bổ FEFO theo Lô / Vị trí / HSD
              </span>
              <button
                type="button"
                disabled={checkingFefo || !warehouseId}
                onClick={() => void runStockAndFefoCheck()}
                className="inline-flex items-center gap-1 rounded border border-sky-300 bg-white px-2 py-0.5 text-[10px] font-semibold text-sky-700 hover:bg-sky-50"
              >
                <RefreshCw size={11} className={checkingFefo ? "animate-spin" : ""} />
                Kiểm tra lại FEFO
              </button>
            </div>

            {preview && preview.errors.length > 0 && (
              <div className="border-b border-red-200 bg-red-50 px-3 py-1.5 text-[11px] text-red-700">
                {preview.errors.map((e, i) => (
                  <div key={i}>• {e}</div>
                ))}
              </div>
            )}

            {preview && preview.warnings.length > 0 && (
              <div className="border-b border-amber-200 bg-amber-50 px-3 py-1.5 text-[11px] text-amber-800">
                {preview.warnings.map((w, i) => (
                  <div key={i}>⚠ {w}</div>
                ))}
              </div>
            )}

            <div className="max-h-56 overflow-y-auto">
              <table className="w-full border-collapse text-left">
                <thead className="sticky top-0 bg-slate-100 text-[10px] font-semibold text-slate-600">
                  <tr>
                    <th className="px-2 py-1.5">Mã SP XHĐ</th>
                    <th className="px-2 py-1.5">Tên sản phẩm XHĐ (Quy đổi từ DMS)</th>
                    <th className="whitespace-nowrap px-2 py-1.5 text-center">ĐVT</th>
                    <th className="whitespace-nowrap px-2 py-1.5 text-center">Quy cách</th>
                    <th className="px-2 py-1.5 text-center">SL Yêu cầu (Thùng/Lẻ)</th>
                    <th className="px-2 py-1.5 text-center">Tồn khả dụng</th>
                    <th className="px-2 py-1.5 text-center">Kết quả</th>
                    <th className="px-2 py-1.5">Vị trí xuất FEFO (Thùng/Lẻ)</th>
                  </tr>
                </thead>
                <tbody>
                  {checkingFefo ? (
                    <tr>
                      <td colSpan={8} className="py-6 text-center text-xs text-slate-500">
                        <Loader2 size={14} className="mr-1.5 inline animate-spin text-sky-600" />
                        Đang quy đổi sang Mã SP XHĐ &amp; chạy phân bổ FEFO...
                      </td>
                    </tr>
                  ) : !preview || preview.items.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="py-6 text-center text-xs text-slate-400">
                        Chọn Kho xuất để kiểm tra tồn kho &amp; lô FEFO theo Mã SP XHĐ.
                      </td>
                    </tr>
                  ) : (
                    preview.items.map((it) => {
                      const ok = it.shortage_quantity === 0;
                      return (
                        <tr
                          key={`${it.invoice_product_id ?? "raw"}-${it.product_id}-${it.sku}`}
                          className={`border-b border-slate-100 text-[11px] ${
                            ok ? "even:bg-amber-50/40" : "bg-red-50/70"
                          }`}
                        >
                          <td className="px-2 py-1.5 font-mono font-semibold text-slate-700">
                            <div>{it.sku}</div>
                            {!it.mapped_to_invoice_product && (
                              <span className="inline-block rounded bg-amber-100 px-1 py-0.2 text-[9px] font-semibold text-amber-800">
                                Chưa map XHĐ
                              </span>
                            )}
                          </td>
                          <td className="px-2 py-1.5 text-slate-800">
                            <div className="font-medium">{it.product_name}</div>
                            {(() => {
                              const dmsSkus = (it.source_dms_skus || []).filter(Boolean);
                              const skuNorm = (it.sku || "").trim().toUpperCase();
                              const hasDiff =
                                dmsSkus.length > 1 ||
                                dmsSkus.some((s) => s.trim().toUpperCase() !== skuNorm);
                              if (!hasDiff) return null;
                              return (
                                <div className="text-[10px] text-slate-500">
                                  Quy đổi từ DMS: {dmsSkus.join(", ")}
                                </div>
                              );
                            })()}
                          </td>
                          <td className="whitespace-nowrap px-2 py-1.5 text-center font-semibold text-slate-700">
                            {it.unit_name || "—"}
                          </td>
                          <td className="whitespace-nowrap px-2 py-1.5 text-center text-slate-700">
                            {it.boxes_per_carton > 1 ? (
                              <span className="font-mono text-[11px] font-semibold">{it.boxes_per_carton}</span>
                            ) : (
                              <span className="text-[10px] font-semibold text-amber-600">
                                ⚠ Chưa ĐK
                              </span>
                            )}
                          </td>
                          <td
                            className="px-2 py-1.5 text-center font-mono font-semibold text-slate-800"
                            title={
                              it.boxes_per_carton > 1
                                ? `Tổng: ${formatNumber(it.quantity)} ${it.unit_name || "đơn vị"} (Quy cách: 1T = ${it.boxes_per_carton} ${it.unit_name || "đơn vị"})`
                                : `Tổng: ${formatNumber(it.quantity)} ${it.unit_name || "đơn vị"} (Chưa đăng ký quy cách SL/Thùng tại Sản phẩm DMS)`
                            }
                          >
                            <div>{it.cartons}/{it.loose_boxes}</div>
                            <div className="font-sans text-[9px] font-normal text-slate-500">
                              ({formatNumber(it.quantity)} {it.unit_name || "ĐV"})
                            </div>
                          </td>
                          <td className="px-2 py-1.5 text-center font-semibold text-slate-700">
                            {formatNumber(it.available_quantity)}
                          </td>
                          <td className="whitespace-nowrap px-2 py-1.5 text-center">
                            {ok ? (
                              <span className="inline-block whitespace-nowrap rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-bold text-emerald-700">
                                Đủ hàng
                              </span>
                            ) : (
                              <span className="inline-block whitespace-nowrap rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-bold text-red-700">
                                Thiếu {formatNumber(it.shortage_quantity)}
                              </span>
                            )}
                          </td>
                          <td className="px-2 py-1.5 text-[11px] text-slate-700">
                            {it.picks.length === 0 ? (
                              <span className="text-[10px] text-red-600">Không có lô khả dụng</span>
                            ) : (
                              (() => {
                                const bpc = Math.max(1, Number(it.boxes_per_carton || 1));
                                const byLoc = new Map<string, number>();
                                for (const p of it.picks) {
                                  const loc = p.location_code || "KHO";
                                  byLoc.set(loc, (byLoc.get(loc) ?? 0) + Number(p.quantity || 0));
                                }
                                const entries = Array.from(byLoc.entries()).map(([loc, qty]) => {
                                  const { cartons: c, looseBoxes: l } = splitCartons(qty, bpc);
                                  return { loc, c, l };
                                });
                                const tooltip = it.picks
                                  .map(
                                    (p) =>
                                      `${p.location_code || "KHO"}${p.lot_number ? ` · Lô ${p.lot_number}` : ""}${p.expiry_date ? ` · HSD ${fmtDateShort(p.expiry_date)}` : ""} → ${formatNumber(p.quantity)}`
                                  )
                                  .join("\n");
                                return (
                                  <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono" title={tooltip}>
                                    {entries.map((e, idx) => (
                                      <span key={e.loc} className="whitespace-nowrap">
                                        <strong>{e.loc}</strong>:{" "}
                                        <strong className="text-sky-700">
                                          {e.c}/{e.l}
                                        </strong>
                                        {idx < entries.length - 1 ? "," : ""}
                                      </span>
                                    ))}
                                  </div>
                                );
                              })()
                            )}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>

          <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-700">
            <input
              type="checkbox"
              checked={submitToWarehouse}
              onChange={(e) => setSubmitToWarehouse(e.target.checked)}
              className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600 focus:ring-sky-500"
            />
            <span>
              <strong>Gửi yêu cầu trực tiếp tới Thủ kho</strong> (khóa &amp; giữ đúng lô FEFO ngay, đẩy thẳng sang Hàng chờ xuất kho)
            </span>
          </label>
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">
            {preview?.can_submit
              ? "Tồn kho & FEFO đã hợp lệ — sẵn sàng gửi yêu cầu tới Thủ kho."
              : "Kiểm tra đầy đủ tồn kho FEFO trước khi gửi yêu cầu xuất kho."}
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
              type="submit"
              disabled={
                submitting ||
                checkingFefo ||
                !warehouseId ||
                unassignedDOs.length > 0 ||
                activeDOs.length === 0 ||
                (submitToWarehouse && (!preview || !preview.can_submit))
              }
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
            >
              {submitting ? (
                <Loader2 size={13} className="animate-spin" />
              ) : (
                <CheckCircle2 size={13} />
              )}
              {submitToWarehouse ? "Xác nhận & Gửi yêu cầu tới Thủ kho" : "Lưu nháp Phiếu Xuất Kho"}
            </button>
          </div>
        </div>
      </form>
    </div>
  );
}

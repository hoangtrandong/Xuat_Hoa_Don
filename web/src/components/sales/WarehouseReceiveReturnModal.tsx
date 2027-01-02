"use client";

import { useEffect, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Loader2,
  PackageCheck,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatDateTime, formatNumber, formatVNDFull } from "@/lib/format";

export interface DeliveryReturnItemRecord {
  id: number;
  delivery_return_id: number;
  product_id: number;
  sku: string | null;
  product_name: string | null;
  quantity: number;
  actual_received_qty: number | null;
  cartons: number;
  loose_boxes: number;
  unit_price: number;
  amount: number;
  reason: string | null;
  location_id: number | null;
  location_code: string | null;
  lot_id: number | null;
  lot_number: string | null;
  expiry_date: string | null;
  item_condition: "GOOD" | "DAMAGED" | "EXPIRED" | string;
  damage_resolution: string | null;
  resolved_by: string | null;
  resolved_at: string | null;
  resolution_note: string | null;
}

export interface DeliveryReturnRecord {
  id: number;
  code: string;
  delivery_request_id: number;
  delivery_request_code: string | null;
  employee_id: number;
  employee_code: string | null;
  employee_name: string | null;
  order_id: number | null;
  order_number: string | null;
  customer_code: string | null;
  customer_name: string | null;
  return_type: string;
  replacement_order_number: string | null;
  amount: number;
  status: string;
  settlement_party_type: string;
  settlement_party_id: number | null;
  note: string | null;
  created_by: string | null;
  approved_by: string | null;
  warehouse_received_by: string | null;
  warehouse_received_at: string | null;
  rejected_by: string | null;
  rejected_at: string | null;
  reject_reason: string | null;
  created_at: string;
  items: DeliveryReturnItemRecord[];
}

interface WarehouseLocationOption {
  id: number;
  code: string;
  name?: string | null;
  warehouse_id?: number | null;
}

interface ReceiveEditRow {
  item_id: number;
  actual_received_qty: number;
  item_condition: "GOOD" | "DAMAGED" | "EXPIRED";
  location_id: string; // "" = giữ vị trí gốc, số = location_id mới
  lot_number: string; // "" = giữ lô gốc, text = mã lô mới
  expiry_date: string; // YYYY-MM-DD hoặc ""
}

interface WarehouseReceiveReturnModalProps {
  record: DeliveryReturnRecord | null;
  onClose: () => void;
  onUpdated: (msg: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100 dark:placeholder:text-slate-500 dark:disabled:bg-slate-800/60";

function toDateInputValue(iso: string | null | undefined): string {
  if (!iso) return "";
  const m = String(iso).match(/^(\d{4}-\d{2}-\d{2})/);
  return m ? m[1] : "";
}

export default function WarehouseReceiveReturnModal({
  record,
  onClose,
  onUpdated,
}: WarehouseReceiveReturnModalProps) {
  const [prevRecordId, setPrevRecordId] = useState<number | null>(null);
  const [rows, setRows] = useState<Record<number, ReceiveEditRow>>({});
  const [locations, setLocations] = useState<WarehouseLocationOption[]>([]);
  const [warehouseNote, setWarehouseNote] = useState("");
  const [createCompensationOrder, setCreateCompensationOrder] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [resolvingItemId, setResolvingItemId] = useState<number | null>(null);
  const [error, setError] = useState("");

  const currentRecordId = record?.id ?? null;
  if (currentRecordId !== prevRecordId) {
    setPrevRecordId(currentRecordId);
    if (record) {
      const init: Record<number, ReceiveEditRow> = {};
      for (const it of record.items) {
        init[it.id] = {
          item_id: it.id,
          actual_received_qty: it.actual_received_qty ?? it.quantity,
          item_condition:
            it.item_condition === "DAMAGED" || it.item_condition === "EXPIRED"
              ? it.item_condition
              : "GOOD",
          location_id: it.location_id ? String(it.location_id) : "",
          lot_number: it.lot_number || "",
          expiry_date: toDateInputValue(it.expiry_date),
        };
      }
      setRows(init);
      setWarehouseNote("");
      setCreateCompensationOrder(true);
      setError("");
    }
  }

  useEffect(() => {
    if (!record || record.status !== "PENDING_WAREHOUSE") return;
    let cancelled = false;
    apiFetch(`${API_URL}/inventory/locations/`)
      .then((res) => (res.ok ? res.json() : []))
      .then((list: WarehouseLocationOption[]) => {
        if (!cancelled && Array.isArray(list)) {
          setLocations(list);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [record]);

  if (!record) return null;

  const isPending = record.status === "PENDING_WAREHOUSE";

  function patchRow(itemId: number, item: DeliveryReturnItemRecord, patch: Partial<ReceiveEditRow>) {
    setRows((prev) => {
      const cur = prev[itemId] ?? {
        item_id: itemId,
        actual_received_qty: item.actual_received_qty ?? item.quantity,
        item_condition:
          item.item_condition === "DAMAGED" || item.item_condition === "EXPIRED"
            ? item.item_condition
            : "GOOD",
        location_id: item.location_id ? String(item.location_id) : "",
        lot_number: item.lot_number || "",
        expiry_date: toDateInputValue(item.expiry_date),
      };
      return {
        ...prev,
        [itemId]: { ...cur, ...patch },
      };
    });
  }

  const shortageSummary = isPending && record.items.length > 0
    ? record.items.reduce(
        (acc, it) => {
          const edit = rows[it.id];
          const actualQty = edit?.actual_received_qty ?? it.quantity;
          const shortage = Math.max(0, it.quantity - actualQty);
          const unitPrice =
            it.unit_price > 0 ? it.unit_price : it.quantity > 0 ? it.amount / it.quantity : 0;
          return {
            qty: acc.qty + shortage,
            amount: acc.amount + shortage * unitPrice,
          };
        },
        { qty: 0, amount: 0 }
      )
    : { qty: 0, amount: 0 };

  const previewGoodCredit = record.items.length
    ? record.items.reduce((sum, it) => {
        const edit = rows[it.id];
        const qty = isPending
          ? (edit?.actual_received_qty ?? it.quantity)
          : (it.actual_received_qty ?? it.quantity);
        const cond = isPending ? (edit?.item_condition ?? "GOOD") : it.item_condition;
        const unitPrice =
          it.unit_price > 0 ? it.unit_price : it.quantity > 0 ? it.amount / it.quantity : 0;
        const shortage = isPending && createCompensationOrder ? Math.max(0, it.quantity - qty) : 0;
        const creditedQty = (cond === "GOOD" ? qty : 0) + shortage;
        return sum + creditedQty * unitPrice;
      }, 0)
    : record.amount;

  async function handleConfirmReceive() {
    if (!record) return;
    setSubmitting(true);
    setError("");
    try {
      const itemsPayload = record.items.map((it) => {
        const edit = rows[it.id];
        const locIdNum = edit?.location_id ? Number(edit.location_id) : null;
        const lotNum = (edit?.lot_number || "").trim() || null;
        const expIso = edit?.expiry_date ? `${edit.expiry_date}T00:00:00` : null;
        return {
          item_id: it.id,
          actual_received_qty: edit?.actual_received_qty ?? it.quantity,
          item_condition: edit?.item_condition ?? "GOOD",
          location_id: locIdNum && Number.isFinite(locIdNum) ? locIdNum : null,
          lot_number: lotNum,
          expiry_date: expIso,
        };
      });
      const res = await apiFetch(`${API_URL}/delivery-returns/${record.id}/receive`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          items: itemsPayload,
          restore_stock: true,
          create_compensation_order: shortageSummary.qty > 0 && createCompensationOrder,
          note: warehouseNote.trim() || undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail ?? "Không thể xác nhận nhập kho hàng trả.");
      }
      onUpdated(
        `Thủ kho đã xác nhận nhận hàng phiếu ${record.code} thành công & tự động giảm công nợ cho NV ${record.employee_code || ""}.`
      );
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi xác nhận nhập kho.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleResolveDamage(
    itemId: number,
    resolution: "CHARGE_EMPLOYEE" | "COMPANY_ABSORB"
  ) {
    if (!record) return;
    setResolvingItemId(itemId);
    setError("");
    try {
      const res = await apiFetch(
        `${API_URL}/delivery-returns/${record.id}/items/${itemId}/resolve-damage`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            resolution,
            note:
              resolution === "COMPANY_ABSORB"
                ? "Admin duyệt miễn trừ hàng hỏng (Công ty chịu)"
                : "Admin duyệt giữ công nợ đền bù hàng hỏng cho NVGH",
          }),
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail ?? "Không thể xử lý hàng hỏng.");
      }
      onUpdated(
        resolution === "COMPANY_ABSORB"
          ? "Đã duyệt miễn trừ hàng hỏng & tự động giảm công nợ cho nhân viên."
          : "Đã duyệt giữ công nợ đền bù hàng hỏng cho nhân viên."
      );
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi xử lý hàng hỏng.");
    } finally {
      setResolvingItemId(null);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 p-3 backdrop-blur-[1px]">
      <div className="flex max-h-[92vh] w-full max-w-6xl flex-col overflow-hidden border border-slate-400 bg-white shadow-xl dark:border-slate-600 dark:bg-slate-900">
        {/* Header */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <PackageCheck size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              {isPending
                ? `Thủ kho kiểm đếm & Xác nhận nhận hàng trả — ${record.code}`
                : `Chi tiết phiếu trả hàng — ${record.code}`}
            </h2>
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
          {error && (
            <div className="mx-3 mt-2.5 flex items-center gap-2 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700 dark:border-red-500/40 dark:bg-red-950/40 dark:text-red-200">
              <AlertTriangle size={14} className="shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {/* Metadata grid */}
          <div className="grid gap-x-3 gap-y-2 border-b border-slate-200 px-3 py-2.5 sm:grid-cols-2 xl:grid-cols-4 dark:border-slate-700">
            <div>
              <div className="text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                Phiếu xuất kho / Đơn cũ
              </div>
              <div className="text-xs font-bold text-slate-800 dark:text-slate-100">
                {record.delivery_request_code || `#${record.delivery_request_id}`}
              </div>
              <div className="text-[11px] text-slate-600 dark:text-slate-300">
                {record.order_number || "—"}
              </div>
            </div>
            <div>
              <div className="text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                Loại / Đơn thay thế
              </div>
              {record.return_type === "ORDER_REPLACEMENT" && record.replacement_order_number ? (
                <div className="mt-0.5 flex items-center gap-1 text-xs font-bold text-sky-700 dark:text-sky-400">
                  <span>{record.order_number}</span>
                  <ArrowRight size={11} />
                  <span>{record.replacement_order_number}</span>
                </div>
              ) : record.return_type === "DELIVERY_FAILED" ? (
                <div className="text-xs font-semibold text-rose-700 dark:text-rose-400">
                  Giao thất bại
                </div>
              ) : (
                <div className="text-xs font-semibold text-slate-700 dark:text-slate-200">
                  Trả hàng chuyến xe
                </div>
              )}
              <div className="text-[10px] text-slate-500 dark:text-slate-400">
                Tạo bởi: {record.created_by || "—"} ({formatDateTime(record.created_at)})
              </div>
            </div>
            <div>
              <div className="text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                NVGH giảm công nợ
              </div>
              <div className="text-xs font-bold text-slate-800 dark:text-slate-100">
                {record.employee_code} {record.employee_name ? `- ${record.employee_name}` : ""}
              </div>
              <div className="text-[11px] text-slate-600 dark:text-slate-300">
                KH: {record.customer_code ? `[${record.customer_code}] ` : ""}
                {record.customer_name || "—"}
              </div>
            </div>
            <div>
              <div className="text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                Giá trị giảm công nợ (Hàng GOOD)
              </div>
              <div className="text-sm font-bold tabular-nums text-emerald-700 dark:text-emerald-400">
                {formatVNDFull(previewGoodCredit)}
              </div>
              <div className="text-[10px] tabular-nums text-slate-500 dark:text-slate-400">
                Tổng phiếu: {formatVNDFull(record.amount)}
              </div>
            </div>
          </div>

          {/* Items Table */}
          <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold uppercase text-sky-800 dark:border-slate-700 dark:bg-slate-800/80 dark:text-sky-300">
            Danh sách sản phẩm yêu cầu trả về kho ({record.items.length} dòng)
          </div>

          <div className="overflow-x-auto px-3 py-2.5">
            {record.items.length === 0 ? (
              <div className="rounded border border-slate-200 bg-slate-50 py-4 text-center text-xs text-slate-500 dark:border-slate-700 dark:bg-slate-800/50 dark:text-slate-400">
                Phiếu trả hàng theo tổng tiền ({formatVNDFull(record.amount)}), không có dòng SKU chi tiết.
              </div>
            ) : (
              <table className="w-full border-collapse text-left">
                <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                  <tr className="border-b border-slate-200 dark:border-slate-700">
                    <th className="px-2 py-1.5 whitespace-nowrap">Mã NPP</th>
                    <th className="px-2 py-1.5 min-w-[160px]">Sản phẩm</th>
                    <th className="px-2 py-1.5 text-center whitespace-nowrap">SL Trả</th>
                    <th className="px-2 py-1.5 text-center whitespace-nowrap">Thực nhận</th>
                    <th className="px-2 py-1.5 whitespace-nowrap">Tình trạng</th>
                    <th className="px-2 py-1.5 min-w-[140px]">Vị trí nhập kho</th>
                    <th className="px-2 py-1.5 min-w-[130px]">Mã Lô (Lot)</th>
                    <th className="px-2 py-1.5 whitespace-nowrap">Hạn sử dụng</th>
                    <th className="px-2 py-1.5 text-right whitespace-nowrap">Thành tiền</th>
                  </tr>
                </thead>
                <tbody>
                  {record.items.map((it) => {
                    const edit = rows[it.id];
                    const actualQty = isPending
                      ? (edit?.actual_received_qty ?? it.quantity)
                      : (it.actual_received_qty ?? it.quantity);
                    const cond = isPending ? (edit?.item_condition ?? "GOOD") : it.item_condition;
                    const unitPrice =
                      it.unit_price > 0
                        ? it.unit_price
                        : it.quantity > 0
                        ? it.amount / it.quantity
                        : 0;
                    const lineAmt = actualQty * unitPrice;

                    return (
                      <tr
                        key={it.id}
                        className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50 dark:border-slate-800 dark:even:bg-slate-800/35 dark:hover:bg-slate-800/70"
                      >
                        <td className="px-2 py-1.5 font-mono font-semibold text-slate-700 dark:text-slate-200 whitespace-nowrap">
                          {it.sku || `#${it.product_id}`}
                        </td>
                        <td className="px-2 py-1.5 text-slate-800 dark:text-slate-100">
                          <div className="font-medium leading-snug">{it.product_name || "—"}</div>
                          <div className="text-[10px] tabular-nums text-slate-500 dark:text-slate-400">
                            ĐG: {formatVNDFull(unitPrice)}
                            {it.cartons > 0 || it.loose_boxes > 0
                              ? ` · ${it.cartons > 0 ? `${it.cartons}T` : ""}${it.cartons > 0 && it.loose_boxes > 0 ? " " : ""}${it.loose_boxes > 0 ? `${it.loose_boxes}L` : ""}`
                              : ""}
                          </div>
                          {it.damage_resolution === "PENDING" && (
                            <div className="mt-1 flex items-center gap-1.5">
                              <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800">
                                Chờ Admin duyệt hàng hỏng
                              </span>
                              <button
                                type="button"
                                disabled={resolvingItemId === it.id}
                                onClick={() => handleResolveDamage(it.id, "COMPANY_ABSORB")}
                                className="rounded bg-emerald-600 px-1.5 py-0.5 text-[10px] font-semibold text-white hover:bg-emerald-700"
                              >
                                Miễn trừ (Giảm CN)
                              </button>
                              <button
                                type="button"
                                disabled={resolvingItemId === it.id}
                                onClick={() => handleResolveDamage(it.id, "CHARGE_EMPLOYEE")}
                                className="rounded bg-rose-600 px-1.5 py-0.5 text-[10px] font-semibold text-white hover:bg-rose-700"
                              >
                                NVGH đền bù
                              </button>
                            </div>
                          )}
                        </td>
                        <td className="px-2 py-1.5 text-center font-semibold tabular-nums text-slate-700 dark:text-slate-200">
                          {formatNumber(it.quantity)}
                        </td>
                        <td className="px-2 py-1.5 text-center">
                          {isPending ? (
                            <input
                              type="number"
                              min={0}
                              max={it.quantity}
                              value={actualQty}
                              onChange={(e) => {
                                const val = Math.max(
                                  0,
                                  Math.min(it.quantity, Number(e.target.value) || 0)
                                );
                                patchRow(it.id, it, { actual_received_qty: val });
                              }}
                              className={`${inputCls} mx-auto block w-16 text-center font-semibold tabular-nums`}
                            />
                          ) : (
                            <span className="font-semibold tabular-nums text-emerald-700 dark:text-emerald-400">
                              {formatNumber(actualQty)}
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-1.5">
                          {isPending ? (
                            <select
                              value={cond}
                              onChange={(e) =>
                                patchRow(it.id, it, {
                                  item_condition: e.target.value as "GOOD" | "DAMAGED" | "EXPIRED",
                                })
                              }
                              className={`${inputCls} w-28`}
                            >
                              <option value="GOOD">Hàng tốt</option>
                              <option value="DAMAGED">Hàng hỏng</option>
                              <option value="EXPIRED">Hết hạn</option>
                            </select>
                          ) : (
                            <span
                              className={`inline-block rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                                cond === "GOOD"
                                  ? "bg-emerald-100 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300"
                                  : "bg-rose-100 text-rose-700 dark:bg-rose-950/60 dark:text-rose-300"
                              }`}
                            >
                              {cond === "GOOD"
                                ? "Hàng tốt"
                                : cond === "DAMAGED"
                                ? "Hàng hỏng"
                                : "Hết hạn"}
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-1.5">
                          {isPending ? (
                            <select
                              value={edit?.location_id ?? (it.location_id ? String(it.location_id) : "")}
                              onChange={(e) => patchRow(it.id, it, { location_id: e.target.value })}
                              className={inputCls}
                              title="Chọn vị trí nhập kho mới (hoặc giữ nguyên vị trí gốc)"
                            >
                              <option value="">
                                {it.location_code ? `Gốc: ${it.location_code}` : "-- Chọn vị trí --"}
                              </option>
                              {locations.map((loc) => (
                                <option key={loc.id} value={String(loc.id)}>
                                  {loc.code}
                                  {loc.name ? ` - ${loc.name}` : ""}
                                </option>
                              ))}
                            </select>
                          ) : (
                            <span className="font-mono text-[11px] text-slate-700 dark:text-slate-300">
                              {it.location_code || "—"}
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-1.5">
                          {isPending ? (
                            <input
                              type="text"
                              value={edit?.lot_number ?? it.lot_number ?? ""}
                              onChange={(e) => patchRow(it.id, it, { lot_number: e.target.value })}
                              placeholder={it.lot_number ? `Gốc: ${it.lot_number}` : "Nhập mã lô mới..."}
                              className={`${inputCls} font-mono`}
                              title="Để trống để dùng lô gốc, hoặc nhập mã lô mới"
                            />
                          ) : (
                            <span className="font-mono text-[11px] text-slate-700 dark:text-slate-300">
                              {it.lot_number || "—"}
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-1.5">
                          {isPending ? (
                            <input
                              type="date"
                              value={edit?.expiry_date ?? toDateInputValue(it.expiry_date)}
                              onChange={(e) => patchRow(it.id, it, { expiry_date: e.target.value })}
                              className={`${inputCls} w-32 tabular-nums`}
                              title="Hạn sử dụng của lô nhập kho"
                            />
                          ) : (
                            <span className="tabular-nums text-[11px] text-slate-600 dark:text-slate-300">
                              {toDateInputValue(it.expiry_date) || "—"}
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-1.5 text-right font-semibold tabular-nums text-slate-800 dark:text-slate-100 whitespace-nowrap">
                          {formatVNDFull(lineAmt)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}

            {/* Warehouse Confirmation Options */}
            {isPending ? (
              <div className="mt-3 space-y-2 border-t border-slate-200 pt-2.5 dark:border-slate-700">
                {shortageSummary.qty > 0 && (
                  <div className="rounded border border-amber-300 bg-amber-50/90 px-2.5 py-2 text-[11px] text-amber-950 dark:border-amber-600/50 dark:bg-amber-950/30 dark:text-amber-200">
                    <label className="flex cursor-pointer items-start gap-2">
                      <input
                        type="checkbox"
                        checked={createCompensationOrder}
                        onChange={(e) => setCreateCompensationOrder(e.target.checked)}
                        className="mt-0.5 h-3.5 w-3.5 rounded border-amber-400 text-sky-600 focus:ring-sky-500"
                      />
                      <div>
                        <div className="font-bold">
                          Tạo &ldquo;Đơn bù/Đã giao&rdquo; cho NVGH {record.employee_code} cho phần hàng thiếu ({shortageSummary.qty} đvt · {formatVNDFull(shortageSummary.amount)})
                        </div>
                        <div className="mt-0.5 text-[10px] text-amber-800 dark:text-amber-300">
                          • Khép đủ số lượng đơn hủy &amp; giảm trừ công nợ đơn hủy gốc ({formatVNDFull(previewGoodCredit)})
                          <br />• Tự động ghi nợ Đơn bù mới (+{formatVNDFull(shortageSummary.amount)}) cho NVGH · Sẵn sàng xuất HĐĐT · Không tạo DO và không trừ tồn kho lần 2.
                        </div>
                      </div>
                    </label>
                  </div>
                )}
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600 dark:text-slate-400">
                    Ghi chú của thủ kho khi nhận hàng
                  </label>
                  <input
                    type="text"
                    value={warehouseNote}
                    onChange={(e) => setWarehouseNote(e.target.value)}
                    placeholder="VD: Đã kiểm đếm đủ hàng, nhập vào vị trí A1..."
                    className={inputCls}
                  />
                </div>
              </div>
            ) : (
              <div className="mt-3 rounded border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-600 dark:border-slate-700 dark:bg-slate-800/60 dark:text-slate-300">
                <div>
                  <strong>Ghi chú:</strong> {record.note || "—"}
                </div>
                {record.warehouse_received_by && (
                  <div className="mt-1 text-emerald-700 dark:text-emerald-400">
                    <strong>Thủ kho xác nhận:</strong> {record.warehouse_received_by} lúc{" "}
                    {formatDateTime(record.warehouse_received_at || "")}
                  </div>
                )}
                {record.reject_reason && (
                  <div className="mt-1 text-rose-700 dark:text-rose-400">
                    <strong>Lý do hủy:</strong> {record.reject_reason} ({record.rejected_by})
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        {/* Footer */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2 dark:border-slate-700 dark:bg-slate-800/90">
          <span className="text-[10px] text-slate-500 dark:text-slate-400">
            {isPending
              ? "Xác nhận nhận hàng sẽ cộng tồn kho vào Vị trí/Lô đã chọn & tự động giảm công nợ cho nhân viên."
              : `Trạng thái hiện tại: ${record.status}`}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
            >
              Đóng
            </button>
            {isPending && (
              <button
                type="button"
                disabled={submitting}
                onClick={handleConfirmReceive}
                className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300 dark:disabled:bg-slate-700 dark:disabled:text-slate-400"
              >
                {submitting ? (
                  <Loader2 size={13} className="animate-spin" />
                ) : (
                  <CheckCircle2 size={13} />
                )}
                Xác nhận đã nhận hàng &amp; Giảm công nợ
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

"use client";

import { useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardCheck,
  Loader2,
  Printer,
  Scissors,
  Split,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatDateTime, formatNumber, formatVNDFull } from "@/lib/format";

export interface DeliveryOrderSourceRecord {
  id: number;
  delivery_order_id: number;
  order_number: string;
  delivery_request_order_id: number | null;
  order_date: string | null;
  customer_code: string | null;
  customer_name: string | null;
  amount: number;
  total_qty: number;
}

export interface DeliveryOrderItemRecord {
  id: number;
  delivery_order_id: number;
  source_order_number: string | null;
  product_id: number;
  sku: string;
  product_name: string;
  boxes_per_carton: number;
  sale_qty?: number;
  promo_qty?: number;
  quantity: number;
  unit_price: number;
  discount_amount?: number;
  amount: number;
}

export interface DeliveryOrderRecord {
  id: number;
  code: string;
  is_master: boolean;
  store_id: number | null;
  store_code: string | null;
  store_name: string | null;
  store_route?: string | null;
  customer_code: string | null;
  customer_name: string | null;
  customer_address: string | null;
  employee_id: number | null;
  employee_code: string | null;
  employee_name: string | null;
  delivery_request_id: number | null;
  delivery_request_code: string | null;
  status: string;
  total_amount: number;
  total_qty: number;
  order_count: number;
  planned_date: string | null;
  delivered_at: string | null;
  pod_image_url: string | null;
  fail_reason: string | null;
  note: string | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
  suppliers?: string[];
  sources: DeliveryOrderSourceRecord[];
  items: DeliveryOrderItemRecord[];
}

interface DeliveryOrderDetailModalProps {
  record: DeliveryOrderRecord | null;
  onClose: () => void;
  onUpdated: (msg: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function DeliveryOrderDetailModal({
  record,
  onClose,
  onUpdated,
}: DeliveryOrderDetailModalProps) {
  const [splitMode, setSplitMode] = useState(false);
  const [splitQtyMap, setSplitQtyMap] = useState<Record<number, number>>({});
  const [splitNote, setSplitNote] = useState("");
  const [failReason, setFailReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  // Gộp hàng hóa cùng mã SP DMS để hiển thị chuẩn: SL Bán | SL KM | Tổng giao (Thùng/Lẻ) | Tiền hàng | Chiết khấu | Thực thu COD
  const aggregatedSkuRows = useMemo(() => {
    if (!record) return [];
    const map = new Map<
      string,
      {
        key: string;
        product_id: number;
        sku: string;
        product_name: string;
        boxes_per_carton: number;
        sale_qty: number;
        promo_qty: number;
        quantity: number;
        gross_amount: number;
        discount_amount: number;
        amount: number;
      }
    >();
    for (const it of record.items) {
      const qty = Number(it.quantity || 0);
      const rawSale = Number(it.sale_qty ?? 0);
      const rawPromo = Number(it.promo_qty ?? 0);
      const saleQty = rawSale === 0 && rawPromo === 0 ? qty : rawSale;
      const promoQty = rawPromo;
      const netAmt = Number(it.amount || 0);
      const discAmt = Number(it.discount_amount || 0);
      const grossAmt = netAmt + discAmt;
      const gkey = `${(it.sku || "").trim().toUpperCase()}|${it.product_id}`;

      const existing = map.get(gkey);
      if (existing) {
        existing.sale_qty += saleQty;
        existing.promo_qty += promoQty;
        existing.quantity += qty;
        existing.gross_amount += grossAmt;
        existing.discount_amount += discAmt;
        existing.amount += netAmt;
      } else {
        map.set(gkey, {
          key: gkey,
          product_id: it.product_id,
          sku: it.sku,
          product_name: it.product_name,
          boxes_per_carton: Math.max(1, Number(it.boxes_per_carton || 1)),
          sale_qty: saleQty,
          promo_qty: promoQty,
          quantity: qty,
          gross_amount: grossAmt,
          discount_amount: discAmt,
          amount: netAmt,
        });
      }
    }
    return Array.from(map.values());
  }, [record]);

  const totalsSummary = useMemo(() => {
    return aggregatedSkuRows.reduce(
      (acc, r) => ({
        saleQty: acc.saleQty + r.sale_qty,
        promoQty: acc.promoQty + r.promo_qty,
        totalQty: acc.totalQty + r.quantity,
        grossAmount: acc.grossAmount + r.gross_amount,
        discountAmount: acc.discountAmount + r.discount_amount,
        netAmount: acc.netAmount + r.amount,
      }),
      { saleQty: 0, promoQty: 0, totalQty: 0, grossAmount: 0, discountAmount: 0, netAmount: 0 }
    );
  }, [aggregatedSkuRows]);

  if (!record) return null;

  async function handleStatusChange(nextStatus: string) {
    if (!record) return;
    if (nextStatus === "FAILED" && !failReason.trim()) {
      setError("Vui lòng nhập lý do giao thất bại.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/${record.id}/status`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          status: nextStatus,
          fail_reason: nextStatus === "FAILED" ? failReason.trim() : undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể cập nhật trạng thái DO.");
      onUpdated(`Đã cập nhật Lệnh Giao Hàng ${record.code} sang trạng thái ${nextStatus}.`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi cập nhật trạng thái.");
    } finally {
      setBusy(false);
    }
  }

  async function handleUnmerge() {
    if (!record) return;
    if (!window.confirm(`Xác nhận hủy gộp DO Tổng ${record.code} thành ${record.sources.length} DO lẻ?`)) return;
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/${record.id}/unmerge`, {
        method: "POST",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể hủy gộp DO Tổng.");
      onUpdated(`Đã tách ngược DO Tổng ${record.code} thành ${Array.isArray(data) ? data.length : record.sources.length} DO lẻ.`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi hủy gộp.");
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirmSplit() {
    if (!record) return;
    const itemsPayload = Object.entries(splitQtyMap)
      .map(([id, qty]) => ({ item_id: Number(id), move_qty: Number(qty) }))
      .filter((x) => x.move_qty > 0);
    if (itemsPayload.length === 0) {
      setError("Nhập số lượng cần tách cho ít nhất 1 dòng sản phẩm.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/${record.id}/split`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          items: itemsPayload,
          note: splitNote.trim() || undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể tách Lệnh Giao Hàng.");
      onUpdated(`Đã tách Lệnh Giao Hàng ${record.code} thành 2 DO nhỏ (giữ nguyên đơn SO gốc).`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi tách DO.");
    } finally {
      setBusy(false);
    }
  }

  function handlePrintDO() {
    if (!record) return;
    const win = window.open("", "_blank", "width=900,height=700");
    if (!win) return;
    const rowsHtml = aggregatedSkuRows
      .map((r, i) => {
        const cartons = Math.floor(r.quantity / r.boxes_per_carton);
        const loose = r.quantity % r.boxes_per_carton;
        const promoTag = r.sale_qty === 0 && r.promo_qty > 0 ? ' <span style="background:#dcfce7;color:#166534;padding:1px 4px;border-radius:3px;font-size:10px;font-weight:bold">Hàng KM</span>' : "";
        return `<tr>
          <td style="text-align:center">${i + 1}</td>
          <td>${r.sku}</td>
          <td>${r.product_name}${promoTag}</td>
          <td style="text-align:center">${r.sale_qty.toLocaleString("vi-VN")}</td>
          <td style="text-align:center;color:#15803d;font-weight:bold">${r.promo_qty > 0 ? r.promo_qty.toLocaleString("vi-VN") : "—"}</td>
          <td style="text-align:center"><b>${r.quantity.toLocaleString("vi-VN")}</b> (${cartons}T ${loose}L)</td>
          <td style="text-align:right">${r.gross_amount.toLocaleString("vi-VN")} đ</td>
          <td style="text-align:right;color:#dc2626">${r.discount_amount > 0 ? `-${r.discount_amount.toLocaleString("vi-VN")} đ` : "—"}</td>
          <td style="text-align:right"><b>${r.amount.toLocaleString("vi-VN")} đ</b></td>
        </tr>`;
      })
      .join("");
    const sourceNums = record.sources.map((s) => s.order_number).join(", ");
    win.document.write(`<!doctype html><html><head><meta charset="utf-8"><title>Phiếu Giao Hàng ${record.code}</title>
      <style>
        body { font-family: Arial, sans-serif; font-size: 12px; color: #111; padding: 20px; }
        h1 { font-size: 16px; margin: 0 0 6px; text-transform: uppercase; }
        .meta { margin-bottom: 12px; line-height: 1.6; }
        table { width: 100%; border-collapse: collapse; margin-top: 8px; }
        th, td { border: 1px solid #cbd5e1; padding: 5px 6px; }
        th { background: #f1f5f9; font-size: 11px; }
        .note { margin-top: 8px; font-size: 11px; font-style: italic; color: #475569; }
        .sign { display: flex; justify-content: space-between; margin-top: 32px; text-align: center; }
        .sign div { width: 30%; }
      </style></head><body>
      <h1>${record.is_master ? "PHIẾU GIAO HÀNG TỔNG (MASTER DO)" : "PHIẾU GIAO HÀNG (DO)"} — ${record.code}</h1>
      <div class="meta">
        <div><b>Cửa hàng / Khách hàng:</b> ${record.store_name || record.customer_name || "—"} (${record.customer_code || "—"})</div>
        <div><b>Địa chỉ:</b> ${record.customer_address || "—"}</div>
        <div><b>NVGH:</b> ${record.employee_code ? `${record.employee_code} - ${record.employee_name || ""}` : "Chưa phân bổ"} | <b>Phiếu xuất kho:</b> ${record.delivery_request_code || "—"}</div>
        <div><b>Đơn hàng bao gồm (${record.sources.length}):</b> ${sourceNums}</div>
      </div>
      <table>
        <thead><tr><th>TT</th><th>Mã SP (DMS)</th><th>Tên sản phẩm</th><th>SL Bán</th><th>SL KM</th><th>Tổng giao (Thùng/Lẻ)</th><th>Tiền hàng</th><th>Chiết khấu</th><th>Thực thu (COD)</th></tr></thead>
        <tbody>${rowsHtml}</tbody>
        <tfoot>
          <tr><td colspan="6" style="text-align:right"><b>Tổng tiền hàng</b></td><td colspan="3" style="text-align:right"><b>${totalsSummary.grossAmount.toLocaleString("vi-VN")} đ</b></td></tr>
          <tr><td colspan="6" style="text-align:right;color:#dc2626"><b>Chiết khấu / Giảm giá</b></td><td colspan="3" style="text-align:right;color:#dc2626"><b>${totalsSummary.discountAmount > 0 ? `-${totalsSummary.discountAmount.toLocaleString("vi-VN")} đ` : "0 đ"}</b></td></tr>
          <tr style="background:#f8fafc"><th colspan="3" style="text-align:right">TỔNG THỰC THU (COD)</th><th>${totalsSummary.saleQty.toLocaleString("vi-VN")}</th><th>${totalsSummary.promoQty.toLocaleString("vi-VN")}</th><th>${totalsSummary.totalQty.toLocaleString("vi-VN")}</th><th colspan="3" style="text-align:right;font-size:13px">${totalsSummary.netAmount.toLocaleString("vi-VN")} đ</th></tr>
        </tfoot>
      </table>
      <div class="note">* Hàng khuyến mại không thu tiền; quý khách vui lòng kiểm đếm đủ số Thùng/Lẻ trước khi ký nhận.</div>
      <div class="sign">
        <div><b>Người lập phiếu</b><br><br><br>${record.created_by || ""}</div>
        <div><b>Nhân viên giao hàng</b><br><br><br>${record.employee_name || ""}</div>
        <div><b>Khách hàng ký nhận</b><br><br><br>(Ký, ghi rõ họ tên)</div>
      </div>
      <script>window.onload = function(){ window.print(); };</script>
    </body></html>`);
    win.document.close();
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <div className="flex max-h-[92vh] w-full max-w-4xl flex-col border border-slate-400 bg-white shadow-lg">
        {/* Header */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <ClipboardCheck size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              {record.is_master ? `Chi tiết DO Tổng — ${record.code}` : `Chi tiết Lệnh Giao Hàng — ${record.code}`}
            </h2>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={handlePrintDO}
              className="inline-flex items-center gap-1 rounded bg-white/10 px-2 py-1 text-[11px] font-semibold text-white hover:bg-white/20"
            >
              <Printer size={13} />
              In Phiếu Giao Hàng
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded p-1 text-white hover:bg-white/10"
            >
              <X size={16} />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto">
          {error && (
            <div className="mx-3 mt-2.5 flex items-center gap-2 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
              <AlertTriangle size={14} className="shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {/* Thông tin chung */}
          <div className="grid gap-x-3 gap-y-2 border-b border-slate-200 px-3 py-2.5 text-xs sm:grid-cols-2 xl:grid-cols-4">
            <div>
              <span className="block text-[10px] font-semibold text-slate-500">Cửa hàng / Khách hàng</span>
              <span className="font-bold text-slate-800">
                {record.store_name || record.customer_name || "—"}
              </span>
              <div className="text-[10px] text-slate-500">{record.customer_code || "—"}</div>
            </div>
            <div>
              <span className="block text-[10px] font-semibold text-slate-500">NVGH / Phiếu xuất kho</span>
              <span className="font-semibold text-slate-800">
                {record.employee_code ? `${record.employee_code} - ${record.employee_name || ""}` : "Chưa xếp xe"}
              </span>
              <div className="text-[10px] text-slate-500">
                PXK: {record.delivery_request_code || "—"}
              </div>
            </div>
            <div>
              <span className="block text-[10px] font-semibold text-slate-500">Trạng thái / Thời điểm</span>
              <span className="font-bold text-sky-700">{record.status}</span>
              <div className="text-[10px] text-slate-500">
                Tạo: {formatDateTime(record.created_at)}
              </div>
            </div>
            <div className="text-right">
              <span className="block text-[10px] font-semibold text-slate-500">Tổng thu hộ (COD)</span>
              <span className="text-sm font-bold text-rose-600">
                {formatVNDFull(record.total_amount)}
              </span>
              <div className="text-[10px] text-slate-500">
                {record.order_count} đơn · {formatNumber(record.total_qty)} SP
              </div>
            </div>
          </div>

          {/* Danh sách đơn con */}
          <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-1.5 text-[11px] font-bold uppercase text-sky-800">
            Đơn hàng con nằm trong Lệnh Giao Hàng ({record.sources.length})
          </div>
          <div className="overflow-x-auto border-b border-slate-200 px-3 py-2">
            <div className="flex flex-wrap gap-2">
              {record.sources.map((s) => (
                <div
                  key={s.id}
                  className="rounded border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px]"
                >
                  <span className="font-bold text-slate-800">{s.order_number}</span>
                  <span className="ml-1.5 text-slate-500">
                    ({formatNumber(s.total_qty)} SP · {formatVNDFull(s.amount)})
                  </span>
                </div>
              ))}
            </div>
          </div>

          {/* Bảng hàng hóa tổng hợp (hoặc chế độ Tách DO) */}
          <div className="flex items-center justify-between border-b border-sky-100 bg-sky-50/60 px-3 py-1.5">
            <span className="text-[11px] font-bold uppercase text-sky-800">
              {splitMode
                ? "Chọn số lượng cần tách sang DO mới (Giữ nguyên đơn gốc)"
                : `Bảng hàng hóa tổng hợp theo SKU (${aggregatedSkuRows.length} mã hàng)`}
            </span>
            {record.status === "DRAFT" && (
              <button
                type="button"
                onClick={() => {
                  setSplitMode((v) => !v);
                  setSplitQtyMap({});
                  setError("");
                }}
                className="inline-flex items-center gap-1 rounded bg-amber-600 px-2 py-0.5 text-[10px] font-semibold text-white hover:bg-amber-700"
              >
                <Scissors size={11} />
                {splitMode ? "Hủy tách DO" : "Tách DO"}
              </button>
            )}
          </div>

          <div className="overflow-x-auto px-3 py-2">
            {splitMode ? (
              <div className="space-y-2">
                <table className="w-full border-collapse text-left">
                  <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <th className="px-2 py-1">Đơn gốc</th>
                      <th className="px-2 py-1">Mã NPP</th>
                      <th className="px-2 py-1">Sản phẩm</th>
                      <th className="px-2 py-1 text-center">SL Hiện có</th>
                      <th className="px-2 py-1 text-center">SL Tách sang DO mới</th>
                    </tr>
                  </thead>
                  <tbody>
                    {record.items.map((it) => (
                      <tr
                        key={it.id}
                        className="border-b border-slate-100 text-[11px] even:bg-amber-50/40"
                      >
                        <td className="px-2 py-1 font-mono text-[10px] text-slate-500">
                          {it.source_order_number || "—"}
                        </td>
                        <td className="px-2 py-1 font-mono font-semibold text-slate-700">{it.sku}</td>
                        <td className="px-2 py-1 text-slate-800">{it.product_name}</td>
                        <td className="px-2 py-1 text-center font-semibold">{it.quantity}</td>
                        <td className="px-2 py-1 text-center">
                          <input
                            type="number"
                            min={0}
                            max={it.quantity}
                            value={splitQtyMap[it.id] ?? 0}
                            onChange={(e) => {
                              const v = Math.max(0, Math.min(it.quantity, Number(e.target.value) || 0));
                              setSplitQtyMap((prev) => ({ ...prev, [it.id]: v }));
                            }}
                            className="w-20 rounded border border-slate-300 px-1.5 py-0.5 text-center text-xs font-bold"
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div className="flex items-end gap-2">
                  <div className="flex-1">
                    <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                      Ghi chú tách DO
                    </label>
                    <input
                      type="text"
                      value={splitNote}
                      onChange={(e) => setSplitNote(e.target.value)}
                      placeholder="VD: Tách giao xe tải 2..."
                      className={inputCls}
                    />
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleConfirmSplit()}
                    className="inline-flex items-center gap-1.5 rounded bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-700"
                  >
                    {busy ? <Loader2 size={13} className="animate-spin" /> : <Split size={13} />}
                    Xác nhận tách DO
                  </button>
                </div>
              </div>
            ) : (
              <table className="w-full border-collapse text-left">
                <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                  <tr>
                    <th className="px-2 py-1.5">Mã SP (DMS)</th>
                    <th className="px-2 py-1.5">Tên sản phẩm (DMS)</th>
                    <th className="px-2 py-1.5 text-center">SL Bán</th>
                    <th className="px-2 py-1.5 text-center text-emerald-700">SL KM</th>
                    <th className="px-2 py-1.5 text-center">Tổng giao (Thùng/Lẻ)</th>
                    <th className="px-2 py-1.5 text-right">Tiền hàng</th>
                    <th className="px-2 py-1.5 text-right">Chiết khấu</th>
                    <th className="px-2 py-1.5 text-right">Thực thu (COD)</th>
                  </tr>
                </thead>
                <tbody>
                  {aggregatedSkuRows.map((r) => {
                    const cartons = Math.floor(r.quantity / r.boxes_per_carton);
                    const loose = r.quantity % r.boxes_per_carton;
                    const isPromoOnly = r.sale_qty === 0 && r.promo_qty > 0;
                    return (
                      <tr
                        key={r.key}
                        className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                      >
                        <td className="px-2 py-1.5 font-mono font-semibold text-slate-700">
                          {r.sku}
                        </td>
                        <td className="px-2 py-1.5 text-slate-800">
                          <span>{r.product_name}</span>
                          {isPromoOnly && (
                            <span className="ml-1.5 rounded bg-emerald-100 px-1.5 py-0.5 text-[9px] font-bold text-emerald-700">
                              Hàng KM
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-1.5 text-center font-semibold text-slate-700">
                          {formatNumber(r.sale_qty)}
                        </td>
                        <td className="px-2 py-1.5 text-center font-bold text-emerald-700">
                          {r.promo_qty > 0 ? formatNumber(r.promo_qty) : "—"}
                        </td>
                        <td className="px-2 py-1.5 text-center">
                          <span className="font-bold text-slate-800">{formatNumber(r.quantity)}</span>
                          <span className="ml-1 text-[10px] text-slate-500">
                            ({cartons}T {loose}L)
                          </span>
                        </td>
                        <td className="px-2 py-1.5 text-right text-slate-700">
                          {formatVNDFull(r.gross_amount)}
                        </td>
                        <td className="px-2 py-1.5 text-right text-red-600">
                          {r.discount_amount > 0 ? `-${formatVNDFull(r.discount_amount)}` : "—"}
                        </td>
                        <td className="px-2 py-1.5 text-right font-bold text-slate-900">
                          {formatVNDFull(r.amount)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
                <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600">
                  <tr>
                    <td colSpan={2} className="px-2 py-1.5 uppercase">
                      Tổng cộng (Tiền hàng / CK / Thực thu COD)
                    </td>
                    <td className="px-2 py-1.5 text-center font-bold text-slate-800">
                      {formatNumber(totalsSummary.saleQty)}
                    </td>
                    <td className="px-2 py-1.5 text-center font-bold text-emerald-700">
                      {formatNumber(totalsSummary.promoQty)}
                    </td>
                    <td className="px-2 py-1.5 text-center font-bold text-slate-900">
                      {formatNumber(totalsSummary.totalQty)}
                    </td>
                    <td className="px-2 py-1.5 text-right font-semibold text-slate-700">
                      {formatVNDFull(totalsSummary.grossAmount)}
                    </td>
                    <td className="px-2 py-1.5 text-right font-semibold text-red-600">
                      {totalsSummary.discountAmount > 0
                        ? `-${formatVNDFull(totalsSummary.discountAmount)}`
                        : "0 đ"}
                    </td>
                    <td className="px-2 py-1.5 text-right text-xs font-bold text-rose-700">
                      {formatVNDFull(totalsSummary.netAmount)}
                    </td>
                  </tr>
                </tfoot>
              </table>
            )}
          </div>

          {/* Cập nhật trạng thái giao hàng */}
          {["ASSIGNED", "IN_TRANSIT"].includes(record.status) && (
            <div className="border-t border-slate-200 bg-slate-50 px-3 py-2.5 space-y-2">
              <div className="text-[10px] font-bold uppercase text-slate-600">
                Cập nhật kết quả giao hàng
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {record.status === "ASSIGNED" && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleStatusChange("IN_TRANSIT")}
                    className="rounded bg-sky-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-sky-700"
                  >
                    Bắt đầu đi giao
                  </button>
                )}
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleStatusChange("DELIVERED")}
                  className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-emerald-700"
                >
                  <CheckCircle2 size={13} />
                  Giao thành công
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleStatusChange("PARTIAL_DELIVERED")}
                  className="rounded bg-amber-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-amber-700"
                >
                  Giao 1 phần
                </button>
                <div className="flex flex-1 min-w-[200px] items-center gap-1.5">
                  <input
                    type="text"
                    value={failReason}
                    onChange={(e) => setFailReason(e.target.value)}
                    placeholder="Lý do thất bại (nếu giao thất bại)..."
                    className={inputCls}
                  />
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleStatusChange("FAILED")}
                    className="shrink-0 rounded bg-rose-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-rose-700"
                  >
                    Giao thất bại
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <div>
            {record.is_master && ["DRAFT", "ASSIGNED", "IN_TRANSIT"].includes(record.status) && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleUnmerge()}
                className="rounded border border-amber-300 bg-amber-50 px-2.5 py-1 text-xs font-semibold text-amber-800 hover:bg-amber-100"
              >
                Hủy gộp DO Tổng (Tách lại DO lẻ)
              </button>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
          >
            Đóng
          </button>
        </div>
      </div>
    </div>
  );
}

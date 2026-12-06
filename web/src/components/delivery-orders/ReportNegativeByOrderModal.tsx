"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2, Scissors, X } from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";

interface OrderDOItem {
  item_id: number;
  delivery_order_id: number;
  delivery_order_code: string;
  delivery_order_status: string;
  is_master: boolean;
  product_id: number;
  sku: string;
  product_name: string;
  quantity: number;
  unit_price: number;
  amount: number;
}

interface ReportNegativeByOrderModalProps {
  orderNumber: string | null;
  customerName?: string | null;
  onClose: () => void;
  onReported: (msg: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function ReportNegativeByOrderModal({
  orderNumber,
  customerName,
  onClose,
  onReported,
}: ReportNegativeByOrderModalProps) {
  const [items, setItems] = useState<OrderDOItem[]>([]);
  const [negQtyMap, setNegQtyMap] = useState<Record<number, number>>({});
  const [note, setNote] = useState("");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!orderNumber) return;
    let active = true;
    setLoading(true);
    setError("");
    setNegQtyMap({});
    (async () => {
      try {
        const res = await apiFetch(
          `${API_URL}/delivery-orders/by-order/${encodeURIComponent(orderNumber)}`
        );
        if (!active) return;
        if (res.ok) {
          setItems(await res.json());
        } else {
          setError("Không thể tải danh sách hàng hóa của đơn trên Lệnh Giao Hàng.");
        }
      } catch {
        if (active) setError("Lỗi kết nối máy chủ.");
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [orderNumber]);

  if (!orderNumber) return null;

  const draftItems = items.filter((it) => it.delivery_order_status === "DRAFT");
  const lockedItems = items.filter((it) => it.delivery_order_status !== "DRAFT");

  async function handleSubmit() {
    if (!orderNumber) return;
    const payloadItems = Object.entries(negQtyMap)
      .map(([id, qty]) => ({ item_id: Number(id), negative_qty: Number(qty) }))
      .filter((x) => x.negative_qty > 0);
    if (payloadItems.length === 0) {
      setError("Vui lòng nhập số lượng không giao (Âm kho) cho ít nhất 1 sản phẩm.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/report-negative-by-order`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          order_number: orderNumber,
          items: payloadItems,
          note: note.trim() || undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể báo Âm kho cho đơn hàng này.");
      onReported(`Đã tách phần Âm kho cho đơn ${orderNumber} (${data.code || ""}).`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi báo Âm kho.");
    } finally {
      setBusy(false);
    }
  }

  const totalNegativeQty = Object.values(negQtyMap).reduce((s, q) => s + (Number(q) || 0), 0);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <div className="flex max-h-[90vh] w-full max-w-3xl flex-col border border-slate-400 bg-white shadow-lg">
        {/* Header chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <Scissors size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              Báo Âm kho trực tiếp từ Đơn hàng {orderNumber}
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
        <div className="flex-1 overflow-y-auto">
          {customerName && (
            <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold text-sky-900">
              Cửa hàng: {customerName}
            </div>
          )}

          {error && (
            <div className="border-b border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-700">
              {error}
            </div>
          )}

          {loading ? (
            <div className="py-8 text-center text-xs text-slate-500">
              Đang kiểm tra Lệnh Giao Hàng chứa đơn {orderNumber}...
            </div>
          ) : items.length === 0 ? (
            <div className="px-3 py-8 text-center text-xs text-slate-500">
              Đơn hàng <strong>{orderNumber}</strong> chưa có Lệnh Giao Hàng (DO) đang mở hoặc đã được báo Âm kho toàn bộ.
            </div>
          ) : (
            <>
              {lockedItems.length > 0 && (
                <div className="flex items-center gap-2 border-b border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                  <AlertTriangle size={14} className="shrink-0 text-amber-600" />
                  <span>
                    Một số dòng của đơn này đã xếp xe / xuất kho ({lockedItems[0].delivery_order_code} ·{" "}
                    {lockedItems[0].delivery_order_status}) nên không thể tự tách Âm kho. Vui lòng liên hệ Điều phối.
                  </span>
                </div>
              )}

              {draftItems.length > 0 && (
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left">
                    <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                      <tr>
                        <th className="px-2 py-1.5">Lệnh DO</th>
                        <th className="px-2 py-1.5">Mã SP</th>
                        <th className="px-2 py-1.5">Tên sản phẩm</th>
                        <th className="px-2 py-1.5 text-center">SL Hiện có</th>
                        <th className="px-2 py-1.5 text-center">SL Báo Âm kho (Không giao)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {draftItems.map((it) => (
                        <tr
                          key={it.item_id}
                          className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                        >
                          <td className="px-2 py-1.5 font-mono text-[10px] text-slate-600">
                            {it.delivery_order_code}
                            {it.is_master && (
                              <span className="ml-1 rounded bg-sky-100 px-1 py-0.5 text-[9px] font-bold text-sky-800">
                                DO Tổng
                              </span>
                            )}
                          </td>
                          <td className="px-2 py-1.5 font-mono font-semibold text-slate-700">
                            {it.sku}
                          </td>
                          <td className="px-2 py-1.5 text-slate-800">{it.product_name}</td>
                          <td className="px-2 py-1.5 text-center font-semibold">
                            {formatNumber(it.quantity)}
                          </td>
                          <td className="px-2 py-1.5 text-center">
                            <input
                              type="number"
                              min={0}
                              max={it.quantity}
                              value={negQtyMap[it.item_id] ?? 0}
                              onChange={(e) => {
                                const v = Math.max(0, Math.min(it.quantity, Number(e.target.value) || 0));
                                setNegQtyMap((prev) => ({ ...prev, [it.item_id]: v }));
                              }}
                              className="w-20 rounded border border-amber-400 bg-white px-1.5 py-0.5 text-center text-xs font-bold text-amber-900 focus:border-sky-500 focus:outline-none"
                            />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {draftItems.length > 0 && (
                <div className="border-t border-slate-200 px-3 py-2.5">
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Ghi chú lý do Âm kho
                  </label>
                  <input
                    type="text"
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    placeholder="VD: Khách chỉ lấy 1 phần, phần còn lại gửi kho giao đợt sau..."
                    className={inputCls}
                  />
                </div>
              )}
            </>
          )}
        </div>

        {/* Footer chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">
            * Hệ thống chỉ tách đúng phần hàng của đơn {orderNumber}, không ảnh hưởng hàng của NVBH/hãng khác trên DO Tổng.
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
              disabled={busy || draftItems.length === 0 || totalNegativeQty <= 0}
              onClick={() => void handleSubmit()}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
            >
              {busy ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
              Xác nhận Báo Âm kho ({formatNumber(totalNegativeQty)})
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

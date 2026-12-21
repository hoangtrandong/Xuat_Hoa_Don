"use client";

import { useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  PackageMinus,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";

interface PartialLineContext {
  product_code: string;
  product_name: string;
  unit_name: string;
  sale_qty: number;
  promo_qty: number;
  gross_amount: number;
  discount_amount: number;
  net_amount: number;
  unit_price: number;
}

interface PartialDeliveryContext {
  eligible: boolean;
  reason: string | null;
  order_number: string;
  order_date: string | null;
  customer_code: string;
  customer_name: string;
  total_sale_qty: number;
  total_promo_qty: number;
  total_gross_amount: number;
  total_discount_amount: number;
  total_net_amount: number;
  lines: PartialLineContext[];
}

interface LineEditState {
  return_sale_qty: string;
  return_promo_qty: string;
  custom_discount: string; // "" => tự tính theo tỷ lệ, nhập số => ghi đè CK thực tế
}

interface PartialDeliverySettleModalProps {
  isOpen: boolean;
  onClose: () => void;
  orderNumber: string;
  onSuccess: (message: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function PartialDeliverySettleModal({
  isOpen,
  onClose,
  orderNumber,
  onSuccess,
}: PartialDeliverySettleModalProps) {
  const [ctx, setCtx] = useState<PartialDeliveryContext | null>(null);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [note, setNote] = useState("");
  const [edits, setEdits] = useState<Record<string, LineEditState>>({});

  useEffect(() => {
    if (!isOpen || !orderNumber) return;
    let cancelled = false;
    async function load() {
      setLoading(true);
      setErrorMsg("");
      setNote("");
      try {
        const res = await apiFetch(
          `${API_URL}/sync/vinamilk-orders/${encodeURIComponent(orderNumber)}/partial-delivery-context`
        );
        const data = (await res.json().catch(() => ({}))) as PartialDeliveryContext & {
          detail?: string;
        };
        if (!res.ok) throw new Error(data.detail || "Không thể tải chi tiết đơn hàng.");
        if (!cancelled) {
          setCtx(data);
          const init: Record<string, LineEditState> = {};
          for (const ln of data.lines || []) {
            init[ln.product_code] = {
              return_sale_qty: "0",
              return_promo_qty: "0",
              custom_discount: "",
            };
          }
          setEdits(init);
        }
      } catch (e) {
        if (!cancelled) {
          setErrorMsg(e instanceof Error ? e.message : "Lỗi tải thông tin đơn hàng.");
          setCtx(null);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, [isOpen, orderNumber]);

  if (!isOpen) return null;

  function updateLine(sku: string, patch: Partial<LineEditState>) {
    setEdits((prev) => ({
      ...prev,
      [sku]: {
        ...(prev[sku] || { return_sale_qty: "0", return_promo_qty: "0", custom_discount: "" }),
        ...patch,
      },
    }));
  }

  const computed = (ctx?.lines || []).map((ln) => {
    const st = edits[ln.product_code] || {
      return_sale_qty: "0",
      return_promo_qty: "0",
      custom_discount: "",
    };
    const retSale = Math.max(0, Math.min(ln.sale_qty, Number(st.return_sale_qty) || 0));
    const retPromo = Math.max(0, Math.min(ln.promo_qty, Number(st.return_promo_qty) || 0));
    const delivSale = Math.max(0, Math.round((ln.sale_qty - retSale) * 10000) / 10000);
    const delivPromo = Math.max(0, Math.round((ln.promo_qty - retPromo) * 10000) / 10000);
    const delivGross = Math.round(ln.unit_price * delivSale * 100) / 100;
    const autoDisc =
      ln.sale_qty > 0
        ? Math.round(ln.discount_amount * (delivSale / ln.sale_qty) * 100) / 100
        : 0;
    const delivDisc =
      st.custom_discount.trim() !== ""
        ? Math.max(0, Number(st.custom_discount) || 0)
        : autoDisc;
    const delivNet = Math.max(0, Math.round((delivGross - delivDisc) * 100) / 100);
    return {
      ln,
      st,
      retSale,
      retPromo,
      delivSale,
      delivPromo,
      delivGross,
      autoDisc,
      delivDisc,
      delivNet,
    };
  });

  const totalReturnQty = computed.reduce((s, r) => s + r.retSale + r.retPromo, 0);
  const totalDeliveredQty = computed.reduce((s, r) => s + r.delivSale + r.delivPromo, 0);
  const totalDeliveredNet = Math.round(computed.reduce((s, r) => s + r.delivNet, 0) * 100) / 100;
  const totalReturnAmount = Math.max(
    0,
    Math.round(((ctx?.total_net_amount || 0) - totalDeliveredNet) * 100) / 100
  );

  const isFullReturn = totalReturnQty > 0 && totalDeliveredQty <= 0;
  const canSubmit = Boolean(ctx?.eligible) && totalReturnQty > 0 && !submitting;

  function markReturnAll() {
    if (!ctx) return;
    const next: Record<string, LineEditState> = {};
    for (const ln of ctx.lines) {
      next[ln.product_code] = {
        return_sale_qty: String(ln.sale_qty),
        return_promo_qty: String(ln.promo_qty),
        custom_discount: "",
      };
    }
    setEdits(next);
  }

  function resetAllReturns() {
    if (!ctx) return;
    const next: Record<string, LineEditState> = {};
    for (const ln of ctx.lines) {
      next[ln.product_code] = {
        return_sale_qty: "0",
        return_promo_qty: "0",
        custom_discount: "",
      };
    }
    setEdits(next);
  }

  async function handleSubmit() {
    if (!ctx || !canSubmit) return;
    setSubmitting(true);
    setErrorMsg("");
    try {
      const payload = {
        lines: computed.map((r) => ({
          product_code: r.ln.product_code,
          return_sale_qty: r.retSale,
          return_promo_qty: r.retPromo,
          delivered_discount_amount:
            r.st.custom_discount.trim() !== "" ? Math.max(0, Number(r.st.custom_discount) || 0) : null,
        })),
        note: note.trim() || null,
      };
      const res = await apiFetch(
        `${API_URL}/sync/vinamilk-orders/${encodeURIComponent(ctx.order_number)}/confirm-partial-delivery`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }
      );
      const data = (await res.json().catch(() => ({}))) as { message?: string; detail?: string };
      if (!res.ok) throw new Error(data.detail || "Không thể chốt giao 1 phần.");
      onSuccess(data.message || `Đã chốt giao 1 phần cho đơn ${ctx.order_number}.`);
      onClose();
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : "Lỗi chốt giao 1 phần.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-3">
      <div className="flex max-h-[92vh] w-full max-w-6xl flex-col overflow-hidden border border-slate-400 bg-white shadow-lg">
        {/* Header - GEMINI.md standard */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <PackageMinus size={17} className="text-red-500" />
            <span className="text-xs font-bold uppercase tracking-wide text-white">
              Chốt giao 1 phần / Trả toàn bộ đơn — Đơn {orderNumber}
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

          {loading ? (
            <div className="py-12 text-center text-xs text-slate-500">
              <Loader2 size={18} className="inline animate-spin mr-2 text-sky-600" />
              Đang tải chi tiết sản phẩm của đơn {orderNumber}...
            </div>
          ) : ctx ? (
            <>
              {!ctx.eligible && ctx.reason && (
                <div className="mx-3 mt-2 flex items-center gap-2 border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                  <AlertTriangle size={14} className="shrink-0 text-amber-700" />
                  <span>{ctx.reason}</span>
                </div>
              )}

              {/* Thông tin đơn & hướng dẫn nhanh */}
              <div className="border-b border-slate-200 px-3 py-2.5">
                <div className="grid gap-x-3 gap-y-1 sm:grid-cols-2 xl:grid-cols-4 text-xs">
                  <div>
                    <span className="text-[10px] font-semibold text-slate-500 block">Khách hàng</span>
                    <span className="font-semibold text-slate-800">
                      {ctx.customer_code} — {ctx.customer_name}
                    </span>
                  </div>
                  <div>
                    <span className="text-[10px] font-semibold text-slate-500 block">Ngày đơn</span>
                    <span className="font-medium text-slate-700">{ctx.order_date || "—"}</span>
                  </div>
                  <div>
                    <span className="text-[10px] font-semibold text-slate-500 block">Tổng SL đã xuất</span>
                    <span className="font-bold text-slate-800">
                      {formatNumber(ctx.total_sale_qty)}
                      {ctx.total_promo_qty > 0 ? ` + ${formatNumber(ctx.total_promo_qty)} KM` : ""}
                    </span>
                  </div>
                  <div>
                    <span className="text-[10px] font-semibold text-slate-500 block">Tổng thực thu ban đầu</span>
                    <span className="font-bold text-sky-700">{formatNumber(ctx.total_net_amount)} đ</span>
                  </div>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2">
                <span className="text-[11px] font-bold uppercase text-sky-800">
                  Nhập 2 chiều: gõ SL Thực giao (theo ảnh NVGH) hoặc SL Trả kho · Sửa CK nếu đổi bậc chiết khấu
                </span>
                {ctx.eligible && (
                  <div className="flex items-center gap-1.5">
                    {totalReturnQty > 0 && (
                      <button
                        type="button"
                        onClick={resetAllReturns}
                        className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[10px] font-semibold text-slate-700 hover:bg-slate-100"
                      >
                        Đặt lại (0)
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={markReturnAll}
                      className="rounded border border-rose-300 bg-rose-50 px-2 py-0.5 text-[10px] font-bold text-rose-700 hover:bg-rose-100"
                      title="Điền 100% số lượng trả về kho (Hủy giao đơn này, không ảnh hưởng các đơn NCC khác trong DO tổng)"
                    >
                      Trả toàn bộ đơn (100%)
                    </button>
                  </div>
                )}
              </div>

              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left">
                  <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <th className="px-2 py-1.5">Mã SP</th>
                      <th className="px-2 py-1.5">Tên sản phẩm</th>
                      <th className="px-2 py-1.5 text-center">ĐVT</th>
                      <th className="px-2 py-1.5 text-center">SL Xuất (Bán/KM)</th>
                      <th className="px-2 py-1.5 text-center w-28">SL Trả bán</th>
                      <th className="px-2 py-1.5 text-center w-24">SL Trả KM</th>
                      <th className="px-2 py-1.5 text-center w-28">SL Thực giao</th>
                      <th className="px-2 py-1.5 text-right w-32">CK thực tế (đ)</th>
                      <th className="px-2 py-1.5 text-right">Thực thu (đ)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {computed.map((r) => (
                      <tr
                        key={r.ln.product_code}
                        className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                      >
                        <td className="px-2 py-1.5 font-mono font-semibold text-slate-700">
                          {r.ln.product_code}
                        </td>
                        <td className="px-2 py-1.5 text-slate-800">
                          <div>{r.ln.product_name}</div>
                          <div className="text-[10px] text-slate-400">
                            Đơn giá: {formatNumber(r.ln.unit_price)} · CK gốc: {formatNumber(r.ln.discount_amount)}
                          </div>
                        </td>
                        <td className="px-2 py-1.5 text-center text-slate-600">{r.ln.unit_name}</td>
                        <td className="px-2 py-1.5 text-center font-semibold text-slate-700">
                          {formatNumber(r.ln.sale_qty)}
                          {r.ln.promo_qty > 0 && (
                            <span className="ml-1 text-emerald-700">+{formatNumber(r.ln.promo_qty)} KM</span>
                          )}
                        </td>
                        <td className="px-2 py-1.5">
                          <div className="flex items-center gap-1">
                            <input
                              type="number"
                              min={0}
                              max={r.ln.sale_qty}
                              step="any"
                              disabled={!ctx.eligible || r.ln.sale_qty <= 0}
                              value={r.st.return_sale_qty}
                              onChange={(e) =>
                                updateLine(r.ln.product_code, { return_sale_qty: e.target.value })
                              }
                              className={`${inputCls} text-center font-semibold`}
                            />
                            {r.ln.sale_qty > 0 && ctx.eligible && (
                              <button
                                type="button"
                                title="Trả toàn bộ dòng này"
                                onClick={() =>
                                  updateLine(r.ln.product_code, {
                                    return_sale_qty: String(r.ln.sale_qty),
                                    return_promo_qty: String(r.ln.promo_qty),
                                  })
                                }
                                className="shrink-0 rounded border border-slate-300 bg-slate-50 px-1 py-0.5 text-[9px] font-semibold text-slate-600 hover:bg-slate-200"
                              >
                                Hết
                              </button>
                            )}
                          </div>
                        </td>
                        <td className="px-2 py-1.5">
                          <input
                            type="number"
                            min={0}
                            max={r.ln.promo_qty}
                            step="any"
                            disabled={!ctx.eligible || r.ln.promo_qty <= 0}
                            value={r.st.return_promo_qty}
                            onChange={(e) =>
                              updateLine(r.ln.product_code, { return_promo_qty: e.target.value })
                            }
                            className={`${inputCls} text-center`}
                          />
                        </td>
                        <td className="px-2 py-1.5">
                          <div className="flex flex-col gap-1">
                            <input
                              type="number"
                              min={0}
                              max={r.ln.sale_qty}
                              step="any"
                              disabled={!ctx.eligible || r.ln.sale_qty <= 0}
                              value={r.delivSale}
                              onChange={(e) => {
                                const val = Math.max(0, Math.min(r.ln.sale_qty, Number(e.target.value) || 0));
                                const nextRet = Math.max(0, Math.round((r.ln.sale_qty - val) * 10000) / 10000);
                                updateLine(r.ln.product_code, { return_sale_qty: String(nextRet) });
                              }}
                              className={`${inputCls} text-center font-bold text-emerald-700`}
                              title="Nhập trực tiếp SL thực giao (SL trả kho tự động trừ ngược)"
                            />
                            {r.ln.promo_qty > 0 && (
                              <div className="flex items-center gap-1">
                                <span className="text-[9px] font-semibold text-emerald-700">KM:</span>
                                <input
                                  type="number"
                                  min={0}
                                  max={r.ln.promo_qty}
                                  step="any"
                                  disabled={!ctx.eligible}
                                  value={r.delivPromo}
                                  onChange={(e) => {
                                    const val = Math.max(0, Math.min(r.ln.promo_qty, Number(e.target.value) || 0));
                                    const nextRet = Math.max(0, Math.round((r.ln.promo_qty - val) * 10000) / 10000);
                                    updateLine(r.ln.product_code, { return_promo_qty: String(nextRet) });
                                  }}
                                  className={`${inputCls} text-center text-[10px] font-semibold text-emerald-700`}
                                />
                              </div>
                            )}
                          </div>
                        </td>
                        <td className="px-2 py-1.5">
                          <input
                            type="number"
                            min={0}
                            step="any"
                            disabled={!ctx.eligible || r.delivSale <= 0}
                            placeholder={String(r.autoDisc)}
                            value={r.st.custom_discount}
                            onChange={(e) =>
                              updateLine(r.ln.product_code, { custom_discount: e.target.value })
                            }
                            className={`${inputCls} text-right`}
                            title="Để trống để tự tính theo tỷ lệ, hoặc nhập số tiền CK mới (VD nhập 0 nếu mất bậc CK)"
                          />
                        </td>
                        <td className="px-2 py-1.5 text-right font-bold text-slate-800">
                          {formatNumber(r.delivNet)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                  <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-700">
                    <tr>
                      <td colSpan={4} className="px-2 py-2 text-right uppercase">
                        Tổng kết chốt giao 1 phần
                      </td>
                      <td colSpan={2} className="px-2 py-2 text-center font-bold text-rose-700">
                        Trả kho: {formatNumber(totalReturnQty)} ĐV ({formatNumber(totalReturnAmount)} đ)
                      </td>
                      <td className="px-2 py-2 text-center font-bold text-emerald-700">
                        Giao: {formatNumber(totalDeliveredQty)} ĐV
                      </td>
                      <td className="px-2 py-2 text-right text-slate-500">Thực thu xuất HĐ:</td>
                      <td className="px-2 py-2 text-right text-xs font-bold text-sky-700">
                        {formatNumber(totalDeliveredNet)} đ
                      </td>
                    </tr>
                  </tfoot>
                </table>
              </div>

              {isFullReturn && (
                <div className="mx-3 mt-2.5 flex items-start gap-2 rounded border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-800">
                  <AlertTriangle size={15} className="mt-0.5 shrink-0 text-rose-600" />
                  <div>
                    <strong>Chế độ Trả toàn bộ 100% đơn {ctx.order_number}:</strong> Hệ thống sẽ đánh dấu hủy đơn này (không xuất HĐĐT), giữ nguyên các đơn NCC khác nếu nằm trong DO tổng, và tự tạo <strong>Phiếu trả hàng về kho (Chờ thủ kho nhận)</strong>. Tồn kho &amp; công nợ NVGH chỉ được cập nhật sau khi Thủ kho xác nhận nhận đủ hàng.
                  </div>
                </div>
              )}

              <div className="border-t border-slate-200 px-3 py-2.5">
                <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                  {isFullReturn ? "Lý do trả toàn bộ / hủy giao (khuyên nhập)" : "Ghi chú chốt giao 1 phần (tùy chọn)"}
                </label>
                <input
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder={
                    isFullReturn
                      ? "VD: Khách đóng cửa / không nhận hàng / NCC hủy đơn trong DO tổng..."
                      : "VD: Khách chỉ lấy 40 thùng, đổi bậc chiết khấu từ 100tr còn 41tr..."
                  }
                  className={inputCls}
                />
              </div>
            </>
          ) : null}
        </div>

        {/* Footer - GEMINI.md standard */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">
            {isFullReturn
              ? "Hủy đơn này (không xuất HĐĐT) và tự tạo phiếu trả kho chờ Thủ kho kiểm nhận."
              : "Hệ thống sẽ tạo đơn thực giao (sẵn sàng xuất HĐĐT Ngày 1) và phiếu trả kho chờ Thủ kho kiểm nhận."}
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
              disabled={!canSubmit}
              onClick={() => void handleSubmit()}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
            >
              {submitting ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
              {submitting
                ? "Đang xử lý..."
                : isFullReturn
                ? "Xác nhận trả toàn bộ đơn"
                : "Xác nhận chốt giao 1 phần"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

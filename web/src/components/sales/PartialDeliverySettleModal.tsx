"use client";

import { useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  PackageMinus,
  RotateCcw,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatCartonBox, formatCartonBoxShort, formatNumber, splitCartons } from "@/lib/format";

interface PartialLineContext {
  product_code: string;
  product_name: string;
  unit_name: string;
  boxes_per_carton?: number;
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
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100 disabled:text-slate-400 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100 dark:placeholder:text-slate-500 dark:disabled:bg-slate-800/60 dark:disabled:text-slate-500";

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
    const bpc = ln.boxes_per_carton && ln.boxes_per_carton > 1 ? ln.boxes_per_carton : 1;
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
      bpc,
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

  const hasAnyPromo = computed.some((r) => r.ln.promo_qty > 0);

  const totalReturnQty = computed.reduce((s, r) => s + r.retSale + r.retPromo, 0);
  const totalDeliveredQty = computed.reduce((s, r) => s + r.delivSale + r.delivPromo, 0);
  const totalDeliveredNet = Math.round(computed.reduce((s, r) => s + r.delivNet, 0) * 100) / 100;
  const totalReturnAmount = Math.max(
    0,
    Math.round(((ctx?.total_net_amount || 0) - totalDeliveredNet) * 100) / 100
  );

  // Tổng hợp Thùng / Lẻ cấp đơn tổng (dùng splitCartons chuẩn GEMINI.md)
  const totalsBySplit = computed.reduce(
    (acc, r) => {
      const origSplit = splitCartons(r.ln.sale_qty + r.ln.promo_qty, r.bpc);
      const retSplit = splitCartons(r.retSale + r.retPromo, r.bpc);
      const delivSplit = splitCartons(r.delivSale + r.delivPromo, r.bpc);
      return {
        origCartons: acc.origCartons + origSplit.cartons,
        origLoose: acc.origLoose + origSplit.looseBoxes,
        retCartons: acc.retCartons + retSplit.cartons,
        retLoose: acc.retLoose + retSplit.looseBoxes,
        delivCartons: acc.delivCartons + delivSplit.cartons,
        delivLoose: acc.delivLoose + delivSplit.looseBoxes,
      };
    },
    { origCartons: 0, origLoose: 0, retCartons: 0, retLoose: 0, delivCartons: 0, delivLoose: 0 }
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
      onSuccess(data.message || `Đã xử lý thành công cho đơn ${ctx.order_number}.`);
      onClose();
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : "Lỗi xử lý đơn hàng.");
    } finally {
      setSubmitting(false);
    }
  }

  function formatSummarySplit(cartons: number, loose: number) {
    if (cartons > 0 && loose > 0) return `${formatNumber(cartons)} Thùng · ${formatNumber(loose)} Lẻ`;
    if (cartons > 0) return `${formatNumber(cartons)} Thùng`;
    return `${formatNumber(loose)} Lẻ`;
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 p-3 backdrop-blur-[1px]">
      <div className="flex max-h-[92vh] w-full max-w-6xl flex-col overflow-hidden border border-slate-400 bg-white shadow-xl dark:border-slate-600 dark:bg-slate-900">
        {/* Header - GEMINI.md standard */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <PackageMinus size={17} className="text-red-500" />
            <span className="text-xs font-bold uppercase tracking-wide text-white">
              Chốt giao 1 phần / Trả toàn bộ đơn — {orderNumber}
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

          {loading ? (
            <div className="py-12 text-center text-xs text-slate-500 dark:text-slate-400">
              <Loader2 size={18} className="mr-2 inline animate-spin text-sky-600" />
              Đang tải chi tiết sản phẩm của đơn {orderNumber}...
            </div>
          ) : ctx ? (
            <>
              {!ctx.eligible && ctx.reason && (
                <div className="mx-3 mt-2.5 flex items-center gap-2 rounded border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-500/40 dark:bg-amber-950/40 dark:text-amber-200">
                  <AlertTriangle size={14} className="shrink-0 text-amber-600 dark:text-amber-400" />
                  <span>{ctx.reason}</span>
                </div>
              )}

              {/* Thông tin đơn */}
              <div className="border-b border-slate-200 px-3 py-2.5 dark:border-slate-700">
                <div className="grid gap-x-3 gap-y-2 text-xs sm:grid-cols-2 xl:grid-cols-4">
                  <div>
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                      Khách hàng
                    </span>
                    <span className="font-semibold text-slate-800 dark:text-slate-100">
                      {ctx.customer_code} — {ctx.customer_name}
                    </span>
                  </div>
                  <div>
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                      Ngày đơn
                    </span>
                    <span className="font-medium tabular-nums text-slate-700 dark:text-slate-200">
                      {ctx.order_date || "—"}
                    </span>
                  </div>
                  <div>
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                      Tổng SL đã xuất (Thùng / Lẻ)
                    </span>
                    <span className="font-bold tabular-nums text-slate-800 dark:text-slate-100">
                      {formatSummarySplit(totalsBySplit.origCartons, totalsBySplit.origLoose)}
                    </span>
                    <span className="ml-1.5 text-[10px] tabular-nums text-slate-500 dark:text-slate-400">
                      ({formatNumber(ctx.total_sale_qty)}
                      {ctx.total_promo_qty > 0 ? ` + ${formatNumber(ctx.total_promo_qty)} KM` : ""})
                    </span>
                  </div>
                  <div>
                    <span className="mb-0.5 block text-[10px] font-semibold text-slate-500 dark:text-slate-400">
                      Tổng thực thu ban đầu
                    </span>
                    <span className="font-bold tabular-nums text-sky-700 dark:text-sky-400">
                      {formatNumber(ctx.total_net_amount)} đ
                    </span>
                  </div>
                </div>
              </div>

              {/* Section bar + Quick actions */}
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2 dark:border-slate-700 dark:bg-slate-800/80">
                <span className="text-[11px] font-bold uppercase text-sky-800 dark:text-sky-300">
                  Nhập 2 chiều: gõ SL Trả kho hoặc SL Thực giao (cột còn lại tự tính) · Sửa CK nếu đổi bậc
                </span>
                {ctx.eligible && (
                  <div className="flex items-center gap-1.5">
                    {totalReturnQty > 0 && (
                      <button
                        type="button"
                        onClick={resetAllReturns}
                        className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-semibold text-slate-700 transition-colors hover:bg-slate-100 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
                      >
                        <RotateCcw size={11} />
                        Đặt lại (0)
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={markReturnAll}
                      className="rounded border border-rose-300 bg-rose-50 px-2.5 py-1 text-[11px] font-bold text-rose-700 transition-colors hover:bg-rose-100 dark:border-rose-500/50 dark:bg-rose-950/60 dark:text-rose-200 dark:hover:bg-rose-900/60"
                      title="Điền 100% số lượng trả về kho (Hủy giao riêng đơn này, giữ nguyên các đơn NCC khác trong DO tổng)"
                    >
                      Trả toàn bộ đơn (100%)
                    </button>
                  </div>
                )}
              </div>

              {/* Bảng dữ liệu - tất cả ô nhập liệu thẳng hàng 1 dòng */}
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left">
                  <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                    <tr className="border-b border-slate-200 dark:border-slate-700">
                      <th className="px-2.5 py-2 whitespace-nowrap">Mã SP</th>
                      <th className="px-2.5 py-2 min-w-[200px]">Sản phẩm &amp; Quy cách</th>
                      <th className="px-2.5 py-2 text-center whitespace-nowrap">SL Xuất</th>
                      <th className="px-2 py-2 text-center whitespace-nowrap bg-rose-50/70 text-rose-700 dark:bg-rose-950/30 dark:text-rose-300">
                        Trả bán
                      </th>
                      {hasAnyPromo && (
                        <th className="px-2 py-2 text-center whitespace-nowrap bg-rose-50/70 text-rose-700 dark:bg-rose-950/30 dark:text-rose-300">
                          Trả KM
                        </th>
                      )}
                      <th className="px-2 py-2 text-center whitespace-nowrap bg-emerald-50/70 text-emerald-700 dark:bg-emerald-950/30 dark:text-emerald-300">
                        Giao bán
                      </th>
                      {hasAnyPromo && (
                        <th className="px-2 py-2 text-center whitespace-nowrap bg-emerald-50/70 text-emerald-700 dark:bg-emerald-950/30 dark:text-emerald-300">
                          Giao KM
                        </th>
                      )}
                      <th className="px-2 py-2 text-right whitespace-nowrap">CK thực tế (đ)</th>
                      <th className="px-2.5 py-2 text-right whitespace-nowrap">Thực thu (đ)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {computed.map((r) => (
                      <tr
                        key={r.ln.product_code}
                        className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50 dark:border-slate-800 dark:even:bg-slate-800/35 dark:hover:bg-slate-800/70"
                      >
                        <td className="px-2.5 py-2 font-mono font-semibold text-slate-700 dark:text-slate-200 whitespace-nowrap">
                          {r.ln.product_code}
                        </td>
                        <td className="px-2.5 py-2 text-slate-800 dark:text-slate-100">
                          <div className="font-medium leading-snug">{r.ln.product_name}</div>
                          <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] text-slate-500 dark:text-slate-400">
                            <span>ĐVT: <strong className="text-slate-700 dark:text-slate-300">{r.ln.unit_name}</strong></span>
                            <span>·</span>
                            {r.bpc > 1 ? (
                              <span className="font-medium text-sky-700 dark:text-sky-400">
                                1T = {formatNumber(r.bpc)} {r.ln.unit_name}
                              </span>
                            ) : (
                              <span className="font-semibold text-amber-700 dark:text-amber-400">
                                ⚠ Chưa ĐK quy cách
                              </span>
                            )}
                            <span>·</span>
                            <span className="tabular-nums">ĐG: {formatNumber(r.ln.unit_price)}</span>
                            <span>·</span>
                            <span className="tabular-nums">CK gốc: {formatNumber(r.ln.discount_amount)}</span>
                          </div>
                        </td>
                        <td className="px-2.5 py-2 text-center whitespace-nowrap">
                          <div className="font-semibold tabular-nums text-slate-800 dark:text-slate-100">
                            {formatNumber(r.ln.sale_qty)}
                            {r.ln.promo_qty > 0 && (
                              <span className="ml-1 text-emerald-700 dark:text-emerald-400">
                                +{formatNumber(r.ln.promo_qty)} KM
                              </span>
                            )}
                          </div>
                          {r.bpc > 1 && (
                            <div className="text-[10px] tabular-nums text-slate-500 dark:text-slate-400">
                              {formatCartonBoxShort(r.ln.sale_qty, r.bpc, r.ln.unit_name)}
                              {r.ln.promo_qty > 0
                                ? ` + ${formatCartonBoxShort(r.ln.promo_qty, r.bpc, r.ln.unit_name)} KM`
                                : ""}
                            </div>
                          )}
                        </td>

                        {/* Trả bán */}
                        <td className="px-2 py-2 bg-rose-50/30 dark:bg-rose-950/15">
                          <div className="flex items-center justify-center gap-1">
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
                              className={`${inputCls} w-20 text-center font-semibold tabular-nums`}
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
                                className="shrink-0 rounded border border-slate-300 bg-white px-1.5 py-1 text-[10px] font-semibold text-slate-600 hover:bg-rose-50 hover:text-rose-700 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-300 dark:hover:bg-rose-950/60 dark:hover:text-rose-200"
                              >
                                Hết
                              </button>
                            )}
                          </div>
                          {r.retSale > 0 && r.bpc > 1 && (
                            <div className="mt-0.5 text-center text-[10px] tabular-nums text-rose-600 dark:text-rose-400">
                              {formatCartonBox(r.retSale, r.bpc, r.ln.unit_name)}
                            </div>
                          )}
                        </td>

                        {/* Trả KM */}
                        {hasAnyPromo && (
                          <td className="px-2 py-2 bg-rose-50/30 dark:bg-rose-950/15">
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
                              className={`${inputCls} mx-auto block w-20 text-center tabular-nums`}
                            />
                            {r.retPromo > 0 && r.bpc > 1 && (
                              <div className="mt-0.5 text-center text-[10px] tabular-nums text-rose-600 dark:text-rose-400">
                                {formatCartonBoxShort(r.retPromo, r.bpc, r.ln.unit_name)}
                              </div>
                            )}
                          </td>
                        )}

                        {/* Giao bán */}
                        <td className="px-2 py-2 bg-emerald-50/30 dark:bg-emerald-950/15">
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
                            className={`${inputCls} mx-auto block w-20 text-center font-bold tabular-nums text-emerald-700 dark:text-emerald-400`}
                            title="Nhập trực tiếp SL thực giao bán (SL trả kho tự động trừ ngược)"
                          />
                          {r.delivSale > 0 && r.bpc > 1 && (
                            <div className="mt-0.5 text-center text-[10px] tabular-nums text-emerald-700 dark:text-emerald-400">
                              {formatCartonBoxShort(r.delivSale, r.bpc, r.ln.unit_name)}
                            </div>
                          )}
                        </td>

                        {/* Giao KM */}
                        {hasAnyPromo && (
                          <td className="px-2 py-2 bg-emerald-50/30 dark:bg-emerald-950/15">
                            <input
                              type="number"
                              min={0}
                              max={r.ln.promo_qty}
                              step="any"
                              disabled={!ctx.eligible || r.ln.promo_qty <= 0}
                              value={r.delivPromo}
                              onChange={(e) => {
                                const val = Math.max(0, Math.min(r.ln.promo_qty, Number(e.target.value) || 0));
                                const nextRet = Math.max(0, Math.round((r.ln.promo_qty - val) * 10000) / 10000);
                                updateLine(r.ln.product_code, { return_promo_qty: String(nextRet) });
                              }}
                              className={`${inputCls} mx-auto block w-20 text-center font-semibold tabular-nums text-emerald-700 dark:text-emerald-400`}
                              title="Nhập trực tiếp SL thực giao KM (SL trả KM tự động trừ ngược)"
                            />
                            {r.delivPromo > 0 && r.bpc > 1 && (
                              <div className="mt-0.5 text-center text-[10px] tabular-nums text-emerald-700 dark:text-emerald-400">
                                {formatCartonBoxShort(r.delivPromo, r.bpc, r.ln.unit_name)}
                              </div>
                            )}
                          </td>
                        )}

                        {/* CK thực tế */}
                        <td className="px-2 py-2">
                          <input
                            type="number"
                            min={0}
                            step="any"
                            disabled={!ctx.eligible || r.delivSale <= 0}
                            placeholder={formatNumber(r.autoDisc)}
                            value={r.st.custom_discount}
                            onChange={(e) =>
                              updateLine(r.ln.product_code, { custom_discount: e.target.value })
                            }
                            className={`${inputCls} ml-auto block w-28 text-right tabular-nums`}
                            title="Để trống để tự tính theo tỷ lệ, hoặc nhập số tiền CK mới (VD nhập 0 nếu mất bậc CK)"
                          />
                        </td>

                        {/* Thực thu */}
                        <td className="px-2.5 py-2 text-right font-bold tabular-nums text-slate-800 dark:text-slate-100 whitespace-nowrap">
                          {formatNumber(r.delivNet)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                  <tfoot className="border-t border-slate-200 bg-slate-50 text-[11px] font-semibold text-slate-700 dark:border-slate-700 dark:bg-slate-800/80 dark:text-slate-200">
                    <tr>
                      <td colSpan={3} className="px-2.5 py-2 text-right text-[10px] uppercase text-slate-500 dark:text-slate-400">
                        Tổng kết (Thùng / Lẻ)
                      </td>
                      <td
                        colSpan={hasAnyPromo ? 2 : 1}
                        className="px-2 py-2 text-center font-bold tabular-nums text-rose-700 dark:text-rose-400"
                      >
                        <div>Trả kho: {formatSummarySplit(totalsBySplit.retCartons, totalsBySplit.retLoose)}</div>
                        <div className="text-[10px] font-medium">
                          ({formatNumber(totalReturnQty)} · {formatNumber(totalReturnAmount)} đ)
                        </div>
                      </td>
                      <td
                        colSpan={hasAnyPromo ? 2 : 1}
                        className="px-2 py-2 text-center font-bold tabular-nums text-emerald-700 dark:text-emerald-400"
                      >
                        <div>Thực giao: {formatSummarySplit(totalsBySplit.delivCartons, totalsBySplit.delivLoose)}</div>
                        <div className="text-[10px] font-medium">({formatNumber(totalDeliveredQty)})</div>
                      </td>
                      <td className="px-2 py-2 text-right text-[10px] uppercase text-slate-500 dark:text-slate-400">
                        Thực thu xuất HĐ:
                      </td>
                      <td className="px-2.5 py-2 text-right text-xs font-bold tabular-nums text-sky-700 dark:text-sky-400 whitespace-nowrap">
                        {formatNumber(totalDeliveredNet)} đ
                      </td>
                    </tr>
                  </tfoot>
                </table>
              </div>

              {isFullReturn && (
                <div className="mx-3 mt-2.5 flex items-start gap-2 rounded border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-800 dark:border-rose-500/40 dark:bg-rose-950/40 dark:text-rose-200">
                  <AlertTriangle size={15} className="mt-0.5 shrink-0 text-rose-600 dark:text-rose-400" />
                  <div>
                    <strong>Chế độ Trả toàn bộ 100% đơn {ctx.order_number}:</strong> Hệ thống sẽ đánh dấu hủy đơn này (không xuất HĐĐT), giữ nguyên các đơn NCC khác nếu nằm trong DO tổng, và tự tạo <strong>Phiếu trả hàng về kho (Chờ thủ kho nhận)</strong>. Tồn kho &amp; công nợ NVGH chỉ được cập nhật sau khi Thủ kho xác nhận nhận đủ hàng.
                  </div>
                </div>
              )}

              <div className="border-t border-slate-200 px-3 py-2.5 dark:border-slate-700">
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600 dark:text-slate-400">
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
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2 dark:border-slate-700 dark:bg-slate-800/90">
          <span className="text-[10px] text-slate-500 dark:text-slate-400">
            {isFullReturn
              ? "Hủy đơn này (không xuất HĐĐT) và tự tạo phiếu trả kho chờ Thủ kho kiểm nhận."
              : "Hệ thống sẽ tạo đơn thực giao (sẵn sàng xuất HĐĐT Ngày 1) và phiếu trả kho chờ Thủ kho kiểm nhận."}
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
              disabled={!canSubmit}
              onClick={() => void handleSubmit()}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300 dark:disabled:bg-slate-700 dark:disabled:text-slate-400"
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

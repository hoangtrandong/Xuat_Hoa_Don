"use client";

import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, ArrowRightLeft, CheckCircle2, Loader2, Sparkles, X } from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";

export interface CqtUnitMismatchRow {
  mapping_id: number | null;
  company_id: number | null;
  tax_code: string;
  company_name: string;
  cqt_sku: string;
  cqt_name: string;
  cqt_unit: string;
  invoice_product_id: number;
  invoice_product_code: string;
  invoice_product_name: string;
  invoice_product_unit: string;
  conversion_num: number;
  conversion_den: number;
  is_configured: boolean;
  suggested_num: number | null;
  invoice_count: number;
  total_raw_qty: number;
}

interface CqtUnitConversionAlertProps {
  distributorId?: number | null;
  onChanged?: () => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function CqtUnitConversionAlert({
  distributorId,
  onChanged,
}: CqtUnitConversionAlertProps) {
  const [rows, setRows] = useState<CqtUnitMismatchRow[]>([]);
  const [modalOpen, setModalOpen] = useState(false);
  const [includeConfigured, setIncludeConfigured] = useState(false);
  const [loading, setLoading] = useState(false);
  const [savingKey, setSavingKey] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const [drafts, setDrafts] = useState<Record<string, { num: string; den: string }>>({});

  const rowKey = (r: CqtUnitMismatchRow) => `${r.tax_code}|${r.cqt_sku}|${r.cqt_unit.toLowerCase()}`;

  const loadMismatches = useCallback(
    async (showAll = includeConfigured) => {
      setLoading(true);
      setError("");
      try {
        const params = new URLSearchParams();
        if (distributorId != null) params.set("distributor_id", String(distributorId));
        if (showAll) params.set("include_configured", "true");
        const qs = params.toString();
        const res = await apiFetch(
          `${API_URL}/einvoice/tax-inventory/cqt-unit-mismatches${qs ? `?${qs}` : ""}`,
        );
        if (!res.ok) return;
        const data = (await res.json()) as CqtUnitMismatchRow[];
        setRows(data);
        setDrafts((prev) => {
          const next = { ...prev };
          for (const r of data) {
            const k = rowKey(r);
            if (!next[k]) {
              const initNum = r.is_configured
                ? r.conversion_num
                : r.suggested_num ?? r.conversion_num;
              next[k] = {
                num: String(Math.max(1, initNum || 1)),
                den: String(Math.max(1, r.conversion_den || 1)),
              };
            }
          }
          return next;
        });
      } catch {
        // Bỏ qua mềm nếu chưa load được
      } finally {
        setLoading(false);
      }
    },
    [distributorId, includeConfigured],
  );

  useEffect(() => {
    void loadMismatches(includeConfigured);
  }, [loadMismatches, includeConfigured]);

  const unconfiguredCount = rows.filter((r) => !r.is_configured).length;

  async function handleSaveRow(r: CqtUnitMismatchRow) {
    const k = rowKey(r);
    const d = drafts[k] || { num: "1", den: "1" };
    const num = Math.max(1, Math.floor(Number(d.num) || 1));
    const den = Math.max(1, Math.floor(Number(d.den) || 1));
    if (num === den) {
      setError(`SKU ${r.cqt_sku}: Vui lòng nhập tỷ lệ quy đổi khác 1/1 (VD: 1 ${r.cqt_unit} = 24 ${r.invoice_product_unit}).`);
      return;
    }
    setSavingKey(k);
    setError("");
    setToast("");
    try {
      const qs = distributorId != null ? `?distributor_id=${distributorId}` : "";
      const res = await apiFetch(`${API_URL}/einvoice/tax-inventory/cqt-unit-conversion${qs}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          cqt_sku: r.cqt_sku,
          cqt_unit: r.cqt_unit,
          conversion_num: num,
          conversion_den: den,
          company_id: r.company_id,
          invoice_product_id: r.invoice_product_id,
          cqt_name: r.cqt_name,
        }),
      });
      const body = (await res.json().catch(() => ({}))) as { detail?: string };
      if (!res.ok) throw new Error(body.detail || "Không thể lưu hệ số quy đổi ĐVT CQT.");
      setToast(
        `Đã lưu quy đổi ${r.cqt_sku}: 1 ${r.cqt_unit} = ${den === 1 ? num : `${num}/${den}`} ${r.invoice_product_unit}.`,
      );
      await loadMismatches(includeConfigured);
      onChanged?.();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi lưu hệ số quy đổi.");
    } finally {
      setSavingKey(null);
    }
  }

  if (unconfiguredCount === 0 && !modalOpen) {
    return null;
  }

  return (
    <>
      {unconfiguredCount > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-700/60 dark:bg-amber-950/60 dark:text-amber-200">
          <div className="flex items-center gap-2">
            <AlertTriangle size={15} className="shrink-0 text-amber-600 dark:text-amber-400" />
            <span>
              Phát hiện <strong>{unconfiguredCount}</strong> cặp <strong>(SKU CQT, ĐVT)</strong>{" "}
              đầu vào (Thùng/Lốc/Bịch...) khác ĐVT nhỏ nhất của SP XHĐ và chưa khai báo hệ số quy đổi.
            </span>
          </div>
          <button
            type="button"
            onClick={() => setModalOpen(true)}
            className="inline-flex items-center gap-1.5 rounded bg-amber-600 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors hover:bg-amber-700"
          >
            <ArrowRightLeft size={12} />
            Khai báo quy đổi ({unconfiguredCount})
          </button>
        </div>
      )}

      {modalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4"
          onClick={() => setModalOpen(false)}
        >
          <div
            className="flex max-h-[86vh] w-full max-w-5xl flex-col overflow-hidden border border-slate-400 bg-white shadow-lg"
            onClick={(e) => e.stopPropagation()}
          >
            {/* Header chuẩn CreateOrderForm */}
            <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <ArrowRightLeft size={17} className="text-red-500" />
                <h2 className="text-xs font-bold uppercase tracking-wide text-white">
                  Khai báo quy đổi ĐVT CQT đầu vào → ĐVT nhỏ nhất SP XHĐ
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-sky-50 px-3 py-2 dark:border-slate-700 dark:bg-sky-950/50">
              <span className="text-[11px] font-medium text-sky-900 dark:text-sky-200">
                Áp dụng chuẩn SAP (Base UoM): chỉ quy đổi đúng các dòng HĐ mua vào có ĐVT trùng{" "}
                <strong>ĐVT CQT</strong> (dòng hàng lẻ/KM cùng ĐVT XHĐ tự động giữ 1:1), bảo toàn 100% Thành tiền.
              </span>
              <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] font-semibold text-slate-700 dark:text-slate-200">
                <input
                  type="checkbox"
                  checked={includeConfigured}
                  onChange={(e) => setIncludeConfigured(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600"
                />
                Hiện cả dòng đã khai báo
              </label>
            </div>

            {(error || toast) && (
              <div className="border-b border-slate-200 px-3 py-2 text-xs">
                {error && (
                  <div className="rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-red-700">
                    {error}
                  </div>
                )}
                {toast && (
                  <div className="rounded border border-emerald-200 bg-emerald-50 px-2.5 py-1.5 text-emerald-700">
                    {toast}
                  </div>
                )}
              </div>
            )}

            <div className="flex-1 overflow-auto">
              <table className="w-full border-collapse text-left">
                <thead className="sticky top-0 bg-slate-100 text-[10px] font-semibold uppercase text-slate-600">
                  <tr>
                    <th className="px-3 py-2">MST / Công ty</th>
                    <th className="px-3 py-2">SKU CQT &amp; Tên gốc</th>
                    <th className="px-3 py-2">SP XHĐ chuẩn</th>
                    <th className="px-3 py-2 text-right">SL CQT gốc</th>
                    <th className="px-3 py-2">Quy đổi (1 ĐVT CQT = ? ĐVT XHĐ)</th>
                    <th className="px-3 py-2 text-right">Thao tác</th>
                  </tr>
                </thead>
                <tbody>
                  {loading ? (
                    <tr>
                      <td colSpan={6} className="py-8 text-center text-xs text-slate-500">
                        <Loader2 size={15} className="mr-1.5 inline animate-spin text-sky-600" />
                        Đang tải danh sách lệch ĐVT CQT...
                      </td>
                    </tr>
                  ) : rows.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="py-8 text-center text-xs text-emerald-700">
                        <CheckCircle2 size={15} className="mr-1.5 inline text-emerald-600" />
                        Tất cả các mã SKU CQT đã khớp ĐVT hoặc đã được khai báo hệ số quy đổi.
                      </td>
                    </tr>
                  ) : (
                    rows.map((r) => {
                      const k = rowKey(r);
                      const d = drafts[k] || {
                        num: String(r.conversion_num || 1),
                        den: String(r.conversion_den || 1),
                      };
                      const numVal = Math.max(1, Number(d.num) || 1);
                      const denVal = Math.max(1, Number(d.den) || 1);
                      const previewQty = (r.total_raw_qty * numVal) / denVal;
                      const isSaving = savingKey === k;
                      return (
                        <tr
                          key={k}
                          className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                        >
                          <td className="px-3 py-2">
                            <div className="font-mono font-semibold text-slate-700">{r.tax_code}</div>
                            <div className="max-w-[150px] truncate text-[10px] text-slate-500">
                              {r.company_name}
                            </div>
                          </td>
                          <td className="px-3 py-2">
                            <div className="font-mono font-bold text-slate-800">{r.cqt_sku}</div>
                            <div className="max-w-[200px] truncate text-[10px] text-slate-500" title={r.cqt_name}>
                              {r.cqt_name}
                            </div>
                            <span className="mt-0.5 inline-block rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900">
                              ĐVT CQT: {r.cqt_unit}
                            </span>
                          </td>
                          <td className="px-3 py-2">
                            <div className="font-mono font-semibold text-sky-800">
                              {r.invoice_product_code}
                            </div>
                            <div className="max-w-[180px] truncate text-[10px] text-slate-500" title={r.invoice_product_name}>
                              {r.invoice_product_name}
                            </div>
                            <span className="mt-0.5 inline-block rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-800">
                              ĐVT XHĐ: {r.invoice_product_unit}
                            </span>
                          </td>
                          <td className="px-3 py-2 text-right">
                            <div className="font-semibold text-slate-800">
                              {formatNumber(r.total_raw_qty)} {r.cqt_unit}
                            </div>
                            <div className="text-[10px] text-slate-400">
                              {r.invoice_count} HĐ mua
                            </div>
                            {numVal !== denVal && (
                              <div className="text-[10px] font-semibold text-emerald-700">
                                → {formatNumber(Number(previewQty.toFixed(2)))} {r.invoice_product_unit}
                              </div>
                            )}
                          </td>
                          <td className="px-3 py-2">
                            <div className="flex items-center gap-1.5">
                              <span className="whitespace-nowrap text-[10px] font-semibold text-slate-600">
                                1 {r.cqt_unit} =
                              </span>
                              <input
                                type="number"
                                min={1}
                                value={d.num}
                                onChange={(e) =>
                                  setDrafts((prev) => ({
                                    ...prev,
                                    [k]: { ...d, num: e.target.value },
                                  }))
                                }
                                className={`${inputCls} !w-16 text-center font-bold`}
                                aria-label="Tử số quy đổi"
                              />
                              <span className="text-slate-400">/</span>
                              <input
                                type="number"
                                min={1}
                                value={d.den}
                                onChange={(e) =>
                                  setDrafts((prev) => ({
                                    ...prev,
                                    [k]: { ...d, den: e.target.value },
                                  }))
                                }
                                className={`${inputCls} !w-12 text-center`}
                                aria-label="Mẫu số quy đổi"
                              />
                              <span className="whitespace-nowrap text-[10px] font-semibold text-slate-700">
                                {r.invoice_product_unit}
                              </span>
                            </div>
                            {r.suggested_num && r.suggested_num > 1 && Number(d.num) !== r.suggested_num && (
                              <button
                                type="button"
                                onClick={() =>
                                  setDrafts((prev) => ({
                                    ...prev,
                                    [k]: { num: String(r.suggested_num), den: "1" },
                                  }))
                                }
                                className="mt-1 inline-flex items-center gap-1 rounded border border-sky-200 bg-sky-50 px-1.5 py-0.5 text-[10px] font-semibold text-sky-700 hover:bg-sky-100"
                              >
                                <Sparkles size={10} />
                                Gợi ý DMS: {r.suggested_num} {r.invoice_product_unit}/{r.cqt_unit}
                              </button>
                            )}
                          </td>
                          <td className="px-3 py-2 text-right">
                            <button
                              type="button"
                              disabled={isSaving}
                              onClick={() => void handleSaveRow(r)}
                              className="inline-flex items-center gap-1 rounded bg-sky-600 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
                            >
                              {isSaving ? (
                                <Loader2 size={12} className="animate-spin" />
                              ) : (
                                <CheckCircle2 size={12} />
                              )}
                              Lưu
                            </button>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>

            {/* Footer chuẩn CreateOrderForm */}
            <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
              <span className="text-[10px] text-slate-500">
                * Hệ số quy đổi được lưu tại bảng ánh xạ CQT và tự động áp dụng ngay vào Tồn kho Thuế.
              </span>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
              >
                Đóng
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

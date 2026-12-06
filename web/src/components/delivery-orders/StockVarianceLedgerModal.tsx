"use client";

import { useEffect, useState } from "react";
import { Scale, X } from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";

interface StockVarianceSkuSummary {
  product_id: number;
  sku: string;
  product_name: string;
  negative_hold_qty: number;
  positive_advance_qty: number;
  net_variance_qty: number;
  negative_hold_amount: number;
  positive_advance_amount: number;
}

interface StockVarianceEmployeeSummary {
  employee_id: number | null;
  employee_code: string | null;
  employee_name: string;
  negative_hold_do_count: number;
  positive_advance_do_count: number;
  pending_approval_count: number;
  negative_hold_qty: number;
  positive_advance_qty: number;
  net_variance_qty: number;
  negative_hold_amount: number;
  positive_advance_amount: number;
  skus: StockVarianceSkuSummary[];
}

interface StockVarianceSummary {
  total_negative_hold_dos: number;
  total_positive_advance_dos: number;
  total_pending_approval_dos: number;
  total_negative_hold_qty: number;
  total_positive_advance_qty: number;
  total_negative_hold_amount: number;
  total_positive_advance_amount: number;
  employees: StockVarianceEmployeeSummary[];
}

interface StockVarianceLedgerModalProps {
  open: boolean;
  onClose: () => void;
}

export default function StockVarianceLedgerModal({
  open,
  onClose,
}: StockVarianceLedgerModalProps) {
  const [data, setData] = useState<StockVarianceSummary | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    let active = true;
    setLoading(true);
    (async () => {
      try {
        const res = await apiFetch(`${API_URL}/delivery-orders/stock-variance-summary`);
        if (active && res.ok) {
          setData(await res.json());
        }
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [open]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <div className="flex max-h-[90vh] w-full max-w-5xl flex-col border border-slate-400 bg-white shadow-lg">
        {/* Header chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <Scale size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              Sổ Âm kho / Dương kho theo Nhân viên bán hàng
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

        {/* Summary strip */}
        <div className="grid gap-2 border-b border-slate-200 bg-slate-50 px-3 py-2 sm:grid-cols-3">
          <div className="rounded border border-amber-200 bg-amber-50 px-2.5 py-1.5">
            <div className="text-[10px] font-semibold text-amber-800">
              Âm kho (Đã lên đơn, chưa xuất kho vật lý)
            </div>
            <div className="text-sm font-bold text-amber-900">
              -{formatNumber(data?.total_negative_hold_qty ?? 0)} ĐV{" "}
              <span className="text-[11px] font-normal">
                ({data?.total_negative_hold_dos ?? 0} lệnh ·{" "}
                {formatNumber(data?.total_negative_hold_amount ?? 0)} đ)
              </span>
            </div>
          </div>
          <div className="rounded border border-sky-200 bg-sky-50 px-2.5 py-1.5">
            <div className="text-[10px] font-semibold text-sky-800">
              Dương kho (Đã xuất kho, chưa có đơn bù)
            </div>
            <div className="text-sm font-bold text-sky-900">
              +{formatNumber(data?.total_positive_advance_qty ?? 0)} ĐV{" "}
              <span className="text-[11px] font-normal">
                ({data?.total_positive_advance_dos ?? 0} lệnh ·{" "}
                {formatNumber(data?.total_positive_advance_amount ?? 0)} đ)
              </span>
            </div>
          </div>
          <div className="rounded border border-rose-200 bg-rose-50 px-2.5 py-1.5">
            <div className="text-[10px] font-semibold text-rose-800">
              Lệnh Dương kho chờ Admin duyệt
            </div>
            <div className="text-sm font-bold text-rose-900">
              {formatNumber(data?.total_pending_approval_dos ?? 0)} lệnh
            </div>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-3">
          {loading ? (
            <div className="py-8 text-center text-xs text-slate-500">Đang tải Sổ Âm/Dương kho...</div>
          ) : !data || data.employees.length === 0 ? (
            <div className="py-8 text-center text-xs text-slate-400">
              Hiện chưa có phát sinh Âm kho hoặc Dương kho nào đang treo.
            </div>
          ) : (
            <div className="space-y-3">
              {data.employees.map((emp) => (
                <div
                  key={`${emp.employee_id ?? "none"}-${emp.employee_name}`}
                  className="border border-slate-200"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-1.5 text-[11px] font-bold text-sky-900">
                    <span>
                      {emp.employee_code ? `${emp.employee_code} — ` : ""}
                      {emp.employee_name}
                    </span>
                    <div className="flex items-center gap-3 font-mono text-[11px]">
                      <span className="text-amber-700">
                        Âm kho: -{formatNumber(emp.negative_hold_qty)}
                      </span>
                      <span className="text-sky-700">
                        Dương kho: +{formatNumber(emp.positive_advance_qty)}
                      </span>
                      <span
                        className={
                          emp.net_variance_qty < 0
                            ? "text-amber-800"
                            : emp.net_variance_qty > 0
                              ? "text-sky-800"
                              : "text-slate-600"
                        }
                      >
                        Ròng: {emp.net_variance_qty > 0 ? "+" : ""}
                        {formatNumber(emp.net_variance_qty)}
                      </span>
                    </div>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left">
                      <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                        <tr>
                          <th className="px-2 py-1">Mã SP</th>
                          <th className="px-2 py-1">Tên sản phẩm</th>
                          <th className="px-2 py-1 text-center">Âm kho (-)</th>
                          <th className="px-2 py-1 text-center">Dương kho (+)</th>
                          <th className="px-2 py-1 text-center">Ròng</th>
                          <th className="px-2 py-1 text-right">Giá trị Âm kho</th>
                          <th className="px-2 py-1 text-right">Giá trị Dương kho</th>
                        </tr>
                      </thead>
                      <tbody>
                        {emp.skus.map((sku) => (
                          <tr
                            key={sku.product_id}
                            className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                          >
                            <td className="px-2 py-1 font-mono font-semibold text-slate-700">
                              {sku.sku}
                            </td>
                            <td className="px-2 py-1 text-slate-800">{sku.product_name}</td>
                            <td className="px-2 py-1 text-center font-semibold text-amber-700">
                              {sku.negative_hold_qty > 0 ? `-${formatNumber(sku.negative_hold_qty)}` : "—"}
                            </td>
                            <td className="px-2 py-1 text-center font-semibold text-sky-700">
                              {sku.positive_advance_qty > 0 ? `+${formatNumber(sku.positive_advance_qty)}` : "—"}
                            </td>
                            <td className="px-2 py-1 text-center font-bold text-slate-900">
                              {sku.net_variance_qty > 0 ? "+" : ""}
                              {formatNumber(sku.net_variance_qty)}
                            </td>
                            <td className="px-2 py-1 text-right font-medium text-slate-700">
                              {formatNumber(sku.negative_hold_amount)}
                            </td>
                            <td className="px-2 py-1 text-right font-medium text-slate-700">
                              {formatNumber(sku.positive_advance_amount)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">
            Âm kho (-): Đã lên đơn, chưa xuất kho vật lý | Dương kho (+): Đã xuất kho, chưa có đơn bù.
          </span>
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

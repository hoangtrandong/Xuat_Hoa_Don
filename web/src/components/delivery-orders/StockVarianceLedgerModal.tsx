"use client";

import { useEffect, useState } from "react";
import { Scale, X } from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";

interface OrderVarianceSku {
  product_code: string;
  product_name: string;
  net_variance_qty: number;
  net_variance_amount: number;
}

interface OrderVarianceEmployee {
  employee_username: string;
  order_count: number;
  order_numbers: string[];
  net_variance_qty: number;
  net_variance_amount: number;
  skus: OrderVarianceSku[];
}

interface OrderVarianceSummary {
  total_variance_orders: number;
  total_net_variance_qty: number;
  total_net_variance_amount: number;
  employees: OrderVarianceEmployee[];
}

interface StockVarianceLedgerModalProps {
  open: boolean;
  onClose: () => void;
}

export default function StockVarianceLedgerModal({
  open,
  onClose,
}: StockVarianceLedgerModalProps) {
  const [data, setData] = useState<OrderVarianceSummary | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    let active = true;
    setLoading(true);
    (async () => {
      try {
        const res = await apiFetch(`${API_URL}/sync/vinamilk-orders/variance-summary`);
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
              Sổ Tích Lũy Đơn Âm_Dương theo Nhân Viên Bán Hàng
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
          <div className="rounded border border-slate-200 bg-white px-2.5 py-1.5">
            <div className="text-[10px] font-semibold text-slate-600">
              Tổng số Đơn Âm_Dương
            </div>
            <div className="text-sm font-bold text-slate-900">
              {formatNumber(data?.total_variance_orders ?? 0)} đơn
            </div>
          </div>
          <div className="rounded border border-amber-200 bg-amber-50 px-2.5 py-1.5">
            <div className="text-[10px] font-semibold text-amber-800">
              Tổng Lượng Âm_Dương tích lũy
            </div>
            <div className="text-sm font-bold text-amber-900">
              {(data?.total_net_variance_qty ?? 0) > 0 ? "+" : ""}
              {formatNumber(data?.total_net_variance_qty ?? 0)} ĐV
            </div>
          </div>
          <div className="rounded border border-sky-200 bg-sky-50 px-2.5 py-1.5">
            <div className="text-[10px] font-semibold text-sky-800">
              Tổng Giá trị Âm_Dương tích lũy
            </div>
            <div className="text-sm font-bold text-sky-900">
              {(data?.total_net_variance_amount ?? 0) > 0 ? "+" : ""}
              {formatNumber(data?.total_net_variance_amount ?? 0)} đ
            </div>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-3">
          {loading ? (
            <div className="py-8 text-center text-xs text-slate-500">
              Đang tải Sổ tích lũy Âm_Dương...
            </div>
          ) : !data || data.employees.length === 0 ? (
            <div className="py-8 text-center text-xs text-slate-400">
              Hiện chưa có Đơn Âm_Dương nào được ghi nhận.
            </div>
          ) : (
            <div className="space-y-3">
              {data.employees.map((emp) => (
                <div key={emp.employee_username} className="border border-slate-200">
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-1.5 text-[11px] font-bold text-sky-900">
                    <span>
                      NVBH: {emp.employee_username}{" "}
                      <span className="font-normal text-slate-500">
                        ({emp.order_count} Đơn Âm_Dương)
                      </span>
                    </span>
                    <div className="flex items-center gap-3 font-mono text-[11px]">
                      <span
                        className={
                          emp.net_variance_qty < 0
                            ? "text-amber-700"
                            : emp.net_variance_qty > 0
                              ? "text-sky-700"
                              : "text-slate-600"
                        }
                      >
                        Lượng Âm_Dương: {emp.net_variance_qty > 0 ? "+" : ""}
                        {formatNumber(emp.net_variance_qty)}
                      </span>
                      <span className="text-slate-800">
                        Giá trị: {emp.net_variance_amount > 0 ? "+" : ""}
                        {formatNumber(emp.net_variance_amount)} đ
                      </span>
                    </div>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left">
                      <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                        <tr>
                          <th className="px-2 py-1">Mã SP</th>
                          <th className="px-2 py-1">Tên sản phẩm</th>
                          <th className="px-2 py-1 text-center">Lượng Âm_Dương tích lũy</th>
                          <th className="px-2 py-1 text-right">Giá trị Âm_Dương</th>
                        </tr>
                      </thead>
                      <tbody>
                        {emp.skus.map((sku) => (
                          <tr
                            key={sku.product_code}
                            className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                          >
                            <td className="px-2 py-1 font-mono font-semibold text-slate-700">
                              {sku.product_code}
                            </td>
                            <td className="px-2 py-1 text-slate-800">{sku.product_name}</td>
                            <td
                              className={`px-2 py-1 text-center font-bold ${
                                sku.net_variance_qty < 0
                                  ? "text-amber-700"
                                  : sku.net_variance_qty > 0
                                    ? "text-sky-700"
                                    : "text-slate-600"
                              }`}
                            >
                              {sku.net_variance_qty > 0 ? "+" : ""}
                              {formatNumber(sku.net_variance_qty)}
                            </td>
                            <td className="px-2 py-1 text-right font-medium text-slate-700">
                              {sku.net_variance_amount > 0 ? "+" : ""}
                              {formatNumber(sku.net_variance_amount)}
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
            Lượng Âm_Dương = SL tách thực giao - SL đơn gốc (&lt; 0: Âm số | &gt; 0: Dương kho). Đơn Âm_Dương không tạo DO.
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

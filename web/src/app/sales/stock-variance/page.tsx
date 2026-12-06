"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { RefreshCw, Scale, Search, Users } from "lucide-react";
import PageHeader from "@/components/ui/PageHeader";
import StatCard from "@/components/ui/StatCard";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";

interface VarianceSkuRow {
  product_code: string;
  product_name: string;
  net_sale_qty?: number;
  net_promo_qty?: number;
  net_variance_qty: number;
  net_variance_amount: number;
}

interface VarianceEmployeeRow {
  employee_username: string;
  order_count: number;
  order_numbers: string[];
  net_sale_qty?: number;
  net_promo_qty?: number;
  net_variance_qty: number;
  net_variance_amount: number;
  skus: VarianceSkuRow[];
}

interface VarianceSummaryResponse {
  total_variance_orders: number;
  total_net_variance_qty: number;
  total_net_variance_amount: number;
  employees: VarianceEmployeeRow[];
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500";

export default function SalesStockVariancePage() {
  const [data, setData] = useState<VarianceSummaryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [selectedEmp, setSelectedEmp] = useState<string>("ALL");
  const [search, setSearch] = useState("");

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiFetch(`${API_URL}/sync/vinamilk-orders/variance-summary`);
      if (res.ok) {
        setData(await res.json());
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const filteredEmployees = useMemo(() => {
    if (!data) return [];
    const q = search.trim().toLowerCase();
    return data.employees
      .filter((e) => selectedEmp === "ALL" || e.employee_username === selectedEmp)
      .map((e) => {
        if (!q) return e;
        const empMatch = e.employee_username.toLowerCase().includes(q);
        const matchedSkus = empMatch
          ? e.skus
          : e.skus.filter(
              (s) =>
                s.product_code.toLowerCase().includes(q) ||
                s.product_name.toLowerCase().includes(q)
            );
        return { ...e, skus: matchedSkus };
      })
      .filter((e) => e.skus.length > 0 || !q);
  }, [data, selectedEmp, search]);

  return (
    <div className="space-y-4">
      <PageHeader
        title="Quản lý Hàng Âm_Dương theo NVBH"
        subtitle="Theo dõi tích lũy Lượng Âm_Dương (SL bán + SL KM) và Giá trị Thực thu chênh lệch của toàn bộ nhân viên bán hàng"
        actions={
          <button
            type="button"
            onClick={() => void loadData()}
            className="inline-flex items-center gap-1.5 rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw size={13} className={loading ? "animate-spin" : ""} />
            Làm mới
          </button>
        }
      />

      {/* Thống kê tổng quan */}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard
          label="Nhân viên có phát sinh"
          value={formatNumber(data?.employees.length ?? 0)}
          icon={<Users size={18} />}
        />
        <StatCard
          label="Tổng số Đơn Âm_Dương"
          value={formatNumber(data?.total_variance_orders ?? 0)}
          icon={<Scale size={18} />}
        />
        <StatCard
          label="Tổng Lượng Âm_Dương tích lũy"
          value={`${(data?.total_net_variance_qty ?? 0) > 0 ? "+" : ""}${formatNumber(data?.total_net_variance_qty ?? 0)} SP`}
          icon={<Scale size={18} />}
        />
        <StatCard
          label="Tổng Tiền Thực thu tích lũy"
          value={`${(data?.total_net_variance_amount ?? 0) > 0 ? "+" : ""}${formatNumber(data?.total_net_variance_amount ?? 0)}`}
          icon={<Scale size={18} />}
        />
      </div>

      {/* Bộ lọc */}
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-white p-3">
        <div className="relative min-w-[220px] flex-1">
          <Search size={14} className="pointer-events-none absolute left-2.5 top-2 text-slate-400" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Tìm theo tên NVBH, mã SP hoặc tên sản phẩm..."
            className={`${inputCls} pl-8`}
          />
        </div>
        <div className="w-56">
          <select
            value={selectedEmp}
            onChange={(e) => setSelectedEmp(e.target.value)}
            className={inputCls}
          >
            <option value="ALL">Tất cả Nhân viên bán hàng</option>
            {(data?.employees ?? []).map((e) => (
              <option key={e.employee_username} value={e.employee_username}>
                {e.employee_username} ({e.order_count} đơn)
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Danh sách tích lũy theo từng NVBH */}
      {loading ? (
        <div className="rounded-lg border border-slate-200 bg-white py-12 text-center text-xs text-slate-500">
          Đang tải dữ liệu Sổ Âm_Dương nhân viên...
        </div>
      ) : filteredEmployees.length === 0 ? (
        <div className="rounded-lg border border-slate-200 bg-white py-12 text-center text-xs text-slate-400">
          Chưa có phát sinh Đơn Âm_Dương nào khớp bộ lọc.
        </div>
      ) : (
        <div className="space-y-4">
          {filteredEmployees.map((emp) => (
            <div key={emp.employee_username} className="overflow-hidden rounded-lg border border-slate-300 bg-white shadow-sm">
              <div className="flex flex-wrap items-center justify-between gap-2 bg-[#14263d] px-3 py-2 text-white">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-bold uppercase tracking-wide">
                    NVBH: {emp.employee_username}
                  </span>
                  <span className="rounded bg-white/15 px-1.5 py-0.5 text-[10px] font-semibold">
                    {emp.order_count} Đơn Âm_Dương
                  </span>
                </div>
                <div className="flex flex-wrap items-center gap-4 font-mono text-xs tabular-nums">
                  <span>
                    Tổng SL:{" "}
                    <strong className={emp.net_variance_qty < 0 ? "text-amber-300" : emp.net_variance_qty > 0 ? "text-sky-300" : "text-emerald-300"}>
                      {emp.net_variance_qty > 0 ? "+" : ""}
                      {formatNumber(emp.net_variance_qty)}
                    </strong>
                  </span>
                  <span>
                    Thực thu:{" "}
                    <strong className={emp.net_variance_amount < 0 ? "text-amber-300" : emp.net_variance_amount > 0 ? "text-sky-300" : "text-emerald-300"}>
                      {emp.net_variance_amount > 0 ? "+" : ""}
                      {formatNumber(emp.net_variance_amount)}
                    </strong>
                  </span>
                </div>
              </div>

              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left tabular-nums">
                  <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <th className="px-3 py-1.5">Mã SP</th>
                      <th className="px-3 py-1.5">Tên sản phẩm</th>
                      <th className="px-3 py-1.5 text-right">SL Bán lệch</th>
                      <th className="px-3 py-1.5 text-right">SL KM lệch</th>
                      <th className="px-3 py-1.5 text-right">Tổng Âm_Dương (SL+KM)</th>
                      <th className="px-3 py-1.5 text-right">Giá trị Thực thu</th>
                    </tr>
                  </thead>
                  <tbody>
                    {emp.skus.map((sku) => (
                      <tr
                        key={sku.product_code}
                        className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                      >
                        <td className="px-3 py-1.5 font-mono font-semibold text-slate-700">
                          {sku.product_code}
                        </td>
                        <td className="px-3 py-1.5 text-slate-800">{sku.product_name}</td>
                        <td className="px-3 py-1.5 text-right font-medium text-slate-700">
                          {(sku.net_sale_qty ?? 0) > 0 ? "+" : ""}
                          {formatNumber(sku.net_sale_qty ?? 0)}
                        </td>
                        <td className="px-3 py-1.5 text-right font-medium text-amber-700">
                          {(sku.net_promo_qty ?? 0) > 0 ? "+" : ""}
                          {formatNumber(sku.net_promo_qty ?? 0)}
                        </td>
                        <td
                          className={`px-3 py-1.5 text-right font-bold ${
                            sku.net_variance_qty < 0
                              ? "text-amber-700"
                              : sku.net_variance_qty > 0
                                ? "text-sky-700"
                                : "text-emerald-700"
                          }`}
                        >
                          {sku.net_variance_qty > 0 ? "+" : ""}
                          {formatNumber(sku.net_variance_qty)}
                        </td>
                        <td
                          className={`px-3 py-1.5 text-right font-bold ${
                            sku.net_variance_amount < 0
                              ? "text-amber-700"
                              : sku.net_variance_amount > 0
                                ? "text-sky-700"
                                : "text-emerald-700"
                          }`}
                        >
                          {sku.net_variance_amount > 0 ? "+" : ""}
                          {formatNumber(sku.net_variance_amount)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {emp.order_numbers.length > 0 && (
                <div className="border-t border-slate-200 bg-slate-50 px-3 py-1.5 text-[10px] text-slate-500">
                  Các mã Đơn Âm_Dương: <span className="font-mono text-slate-700">{emp.order_numbers.join(", ")}</span>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

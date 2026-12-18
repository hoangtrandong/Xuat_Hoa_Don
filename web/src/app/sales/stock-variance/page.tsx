"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowUpCircle, ChevronDown, ChevronRight, Download, RefreshCw, Scale, Search, Users } from "lucide-react";
import * as XLSX from "xlsx";
import PageHeader from "@/components/ui/PageHeader";
import StatCard from "@/components/ui/StatCard";
import FullOrderVarianceModal, {
  type VarianceOrderOption,
} from "@/components/sales/FullOrderVarianceModal";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";

interface VarianceSkuRow {
  product_code: string;
  product_name: string;
  net_variance_qty: number;
  net_variance_amount: number;
}

interface VarianceHistoryRow {
  id: number;
  order_number: string;
  original_order_number: string | null;
  order_date: string | null;
  synced_at: string | null;
  product_code: string;
  product_name: string;
  variance_qty: number;
  variance_amount: number;
  variance_mode?: string | null;
  is_returned?: boolean;
}

interface VarianceEmployeeRow {
  employee_username: string;
  order_count: number;
  order_numbers: string[];
  net_variance_qty: number;
  net_variance_amount: number;
  skus: VarianceSkuRow[];
  history?: VarianceHistoryRow[];
}

interface VarianceSummaryResponse {
  total_variance_orders: number;
  total_net_variance_qty: number;
  total_net_variance_amount: number;
  employees: VarianceEmployeeRow[];
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500";

function toLocalISODate(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export default function SalesStockVariancePage() {
  const [data, setData] = useState<VarianceSummaryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [selectedEmp, setSelectedEmp] = useState<string>("ALL");
  const [search, setSearch] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [expandedMap, setExpandedMap] = useState<Record<string, boolean>>({});
  const [empTabMap, setEmpTabMap] = useState<Record<string, "SUMMARY" | "HISTORY">>({});
  const [returnTarget, setReturnTarget] = useState<VarianceOrderOption | null>(null);
  const [toast, setToast] = useState("");

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams();
      if (dateFrom) params.set("date_from", dateFrom);
      if (dateTo) params.set("date_to", dateTo);
      const qs = params.toString();
      const res = await apiFetch(
        `${API_URL}/sync/vinamilk-orders/variance-summary${qs ? `?${qs}` : ""}`
      );
      if (res.ok) {
        setData(await res.json());
      }
    } finally {
      setLoading(false);
    }
  }, [dateFrom, dateTo]);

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

  function applyDatePreset(preset: "TODAY" | "THIS_MONTH" | "ALL") {
    const today = new Date();
    if (preset === "ALL") {
      setDateFrom("");
      setDateTo("");
      return;
    }
    if (preset === "TODAY") {
      const s = toLocalISODate(today);
      setDateFrom(s);
      setDateTo(s);
      return;
    }
    const start = new Date(today.getFullYear(), today.getMonth(), 1);
    setDateFrom(toLocalISODate(start));
    setDateTo(toLocalISODate(today));
  }

  function toggleAllExpanded(expand: boolean) {
    const next: Record<string, boolean> = {};
    for (const emp of filteredEmployees) {
      next[emp.employee_username] = expand;
    }
    setExpandedMap(next);
  }

  function handleExportExcel() {
    if (filteredEmployees.length === 0) return;
    const rows: Array<Record<string, string | number>> = [];
    for (const emp of filteredEmployees) {
      for (const sku of emp.skus) {
        rows.push({
          "Nhân viên bán hàng": emp.employee_username,
          "Mã SP": sku.product_code,
          "Tên sản phẩm": sku.product_name,
          "Số lượng Âm_Dương": sku.net_variance_qty,
          "Thành tiền Âm_Dương": sku.net_variance_amount,
          "Số Đơn Âm_Dương": emp.order_count,
          "Danh sách mã đơn": emp.order_numbers.join(", "),
        });
      }
    }
    const ws = XLSX.utils.json_to_sheet(rows);
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, "Hang_Am_Duong_NVBH");
    const stamp = toLocalISODate(new Date());
    XLSX.writeFile(wb, `So_Hang_Am_Duong_NVBH_${stamp}.xlsx`);
  }

  const allExpanded =
    filteredEmployees.length > 0 &&
    filteredEmployees.every((e) => Boolean(expandedMap[e.employee_username]));

  function openReturnNegativeModal(emp: VarianceEmployeeRow, orderNumber: string) {
    const orderRows = (emp.history ?? []).filter((row) => row.order_number === orderNumber);
    if (orderRows.length === 0) return;
    setReturnTarget({
      orderNumber,
      orderDate: orderRows[0].order_date || "—",
      customerCode: "",
      customerName: emp.employee_username,
      status: "Đơn Âm_Dương",
      isVarianceOrder: true,
      performedBy: emp.employee_username,
      items: orderRows.map((row) => ({
        productCode: row.product_code,
        productName: row.product_name,
        quantity: row.variance_qty,
        promoQuantity: 0,
        netAmount: row.variance_amount,
      })),
    });
  }

  return (
    <div className="space-y-4">
      {toast && (
        <div className="flex items-center justify-between rounded border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs font-medium text-emerald-800">
          <span>{toast}</span>
          <button
            type="button"
            onClick={() => setToast("")}
            className="ml-2 text-emerald-700 hover:underline"
          >
            Đóng
          </button>
        </div>
      )}
      <PageHeader
        title="Quản lý Hàng Âm_Dương theo NVBH"
        subtitle="Theo dõi tích lũy Lượng Âm_Dương (SL bán + SL KM) và Giá trị Thực thu chênh lệch của toàn bộ nhân viên bán hàng"
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => toggleAllExpanded(!allExpanded)}
              disabled={filteredEmployees.length === 0}
              className="rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {allExpanded ? "Thu gọn tất cả" : "Mở tất cả"}
            </button>
            <button
              type="button"
              onClick={handleExportExcel}
              disabled={filteredEmployees.length === 0}
              className="inline-flex items-center gap-1.5 rounded bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:bg-slate-300"
            >
              <Download size={13} />
              Xuất Excel
            </button>
            <button
              type="button"
              onClick={() => void loadData()}
              className="inline-flex items-center gap-1.5 rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              <RefreshCw size={13} className={loading ? "animate-spin" : ""} />
              Làm mới
            </button>
          </div>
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

      {/* Bộ lọc ngày + tìm kiếm + NVBH */}
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-white p-3">
        <div className="relative min-w-[200px] flex-1">
          <Search size={14} className="pointer-events-none absolute left-2.5 top-2 text-slate-400" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Tìm theo tên NVBH, mã SP hoặc tên sản phẩm..."
            className={`${inputCls} pl-8`}
          />
        </div>
        <div className="w-48">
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
        <div className="flex items-center gap-1.5">
          <input
            type="date"
            value={dateFrom}
            onChange={(e) => setDateFrom(e.target.value)}
            className="rounded border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-800"
            title="Từ ngày"
          />
          <span className="text-xs text-slate-400">→</span>
          <input
            type="date"
            value={dateTo}
            onChange={(e) => setDateTo(e.target.value)}
            className="rounded border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-800"
            title="Đến ngày"
          />
        </div>
        <div className="inline-flex items-center gap-1 text-[11px] font-semibold">
          <button
            type="button"
            onClick={() => applyDatePreset("TODAY")}
            className="rounded border border-slate-300 bg-slate-50 px-2 py-1 text-slate-700 hover:bg-slate-100"
          >
            Hôm nay
          </button>
          <button
            type="button"
            onClick={() => applyDatePreset("THIS_MONTH")}
            className="rounded border border-slate-300 bg-slate-50 px-2 py-1 text-slate-700 hover:bg-slate-100"
          >
            Tháng này
          </button>
          <button
            type="button"
            onClick={() => applyDatePreset("ALL")}
            className="rounded border border-slate-300 bg-slate-50 px-2 py-1 text-slate-700 hover:bg-slate-100"
          >
            Tất cả
          </button>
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
        <div className="space-y-3">
          {filteredEmployees.map((emp) => {
            const isExpanded = Boolean(expandedMap[emp.employee_username]);
            return (
              <div key={emp.employee_username} className="overflow-hidden rounded-lg border border-slate-300 bg-white shadow-sm">
                <button
                  type="button"
                  onClick={() =>
                    setExpandedMap((prev) => ({
                      ...prev,
                      [emp.employee_username]: !prev[emp.employee_username],
                    }))
                  }
                  className="flex w-full flex-wrap items-center justify-between gap-2 bg-[#14263d] px-3 py-2 text-left text-white hover:bg-[#1a314e]"
                >
                  <div className="flex items-center gap-2">
                    {isExpanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                    <span className="text-xs font-bold uppercase tracking-wide">
                      NVBH: {emp.employee_username}
                    </span>
                    <span className="rounded bg-white/15 px-1.5 py-0.5 text-[10px] font-semibold">
                      {emp.order_count} Đơn Âm_Dương · {emp.skus.length} SP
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
                </button>

                {isExpanded && (
                  <>
                    <div className="flex items-center gap-2 border-b border-slate-200 bg-slate-50 px-3 py-1.5 text-[11px] font-semibold">
                      <button
                        type="button"
                        onClick={() =>
                          setEmpTabMap((prev) => ({ ...prev, [emp.employee_username]: "SUMMARY" }))
                        }
                        className={`rounded px-2.5 py-1 transition-colors ${
                          (empTabMap[emp.employee_username] ?? "SUMMARY") === "SUMMARY"
                            ? "bg-sky-600 text-white"
                            : "text-slate-600 hover:bg-slate-200"
                        }`}
                      >
                        Tích lũy theo sản phẩm ({emp.skus.length})
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          setEmpTabMap((prev) => ({ ...prev, [emp.employee_username]: "HISTORY" }))
                        }
                        className={`rounded px-2.5 py-1 transition-colors ${
                          empTabMap[emp.employee_username] === "HISTORY"
                            ? "bg-sky-600 text-white"
                            : "text-slate-600 hover:bg-slate-200"
                        }`}
                      >
                        Lịch sử phát sinh ({emp.history?.length ?? 0})
                      </button>
                    </div>

                    {(empTabMap[emp.employee_username] ?? "SUMMARY") === "SUMMARY" ? (
                      <div className="overflow-x-auto">
                        <table className="w-full border-collapse text-left tabular-nums">
                          <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                            <tr>
                              <th className="w-28 px-3 py-1.5">Mã SP</th>
                              <th className="px-3 py-1.5">Tên sản phẩm</th>
                              <th className="w-28 px-3 py-1.5 text-right">Số lượng</th>
                              <th className="w-36 px-3 py-1.5 text-right">Thành tiền</th>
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
                    ) : (
                      <div className="overflow-x-auto">
                        <table className="w-full border-collapse text-left tabular-nums">
                          <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                            <tr>
                              <th className="w-24 px-3 py-1.5">Ngày</th>
                              <th className="w-36 px-3 py-1.5">Đơn Âm_Dương</th>
                              <th className="w-28 px-3 py-1.5">Từ đơn gốc</th>
                              <th className="w-24 px-3 py-1.5">Mã SP</th>
                              <th className="px-3 py-1.5">Tên sản phẩm</th>
                              <th className="w-24 px-3 py-1.5 text-right">Số lượng</th>
                              <th className="w-32 px-3 py-1.5 text-right">Thành tiền</th>
                              <th className="w-36 px-3 py-1.5 text-center">Thao tác</th>
                            </tr>
                          </thead>
                          <tbody>
                            {(emp.history ?? []).map((h, idx, arr) => {
                              const isFirstOfOrder =
                                arr.findIndex((x) => x.order_number === h.order_number) === idx;
                              const orderTotalQty = arr
                                .filter((x) => x.order_number === h.order_number)
                                .reduce((s, x) => s + Number(x.variance_qty || 0), 0);
                              return (
                              <tr
                                key={h.id}
                                className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                              >
                                <td className="px-3 py-1.5 font-mono text-[10px] text-slate-600">
                                  {h.order_date || "—"}
                                </td>
                                <td className="px-3 py-1.5 font-mono font-semibold text-sky-800">
                                  {h.order_number}
                                </td>
                                <td className="px-3 py-1.5 font-mono text-[10px] text-slate-500">
                                  {h.original_order_number || "—"}
                                </td>
                                <td className="px-3 py-1.5 font-mono font-semibold text-slate-700">
                                  {h.product_code}
                                </td>
                                <td className="px-3 py-1.5 text-slate-800">{h.product_name}</td>
                                <td
                                  className={`px-3 py-1.5 text-right font-bold ${
                                    h.variance_qty < 0
                                      ? "text-amber-700"
                                      : h.variance_qty > 0
                                        ? "text-sky-700"
                                        : "text-emerald-700"
                                  }`}
                                >
                                  {h.variance_qty > 0 ? "+" : ""}
                                  {formatNumber(h.variance_qty)}
                                </td>
                                <td
                                  className={`px-3 py-1.5 text-right font-bold ${
                                    h.variance_amount < 0
                                      ? "text-amber-700"
                                      : h.variance_amount > 0
                                        ? "text-sky-700"
                                        : "text-emerald-700"
                                  }`}
                                >
                                  {h.variance_amount > 0 ? "+" : ""}
                                  {formatNumber(h.variance_amount)}
                                </td>
                                <td className="px-3 py-1.5 text-center">
                                  {isFirstOfOrder && orderTotalQty < -1e-6 ? (
                                    h.is_returned ? (
                                      <span className="inline-block rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                                        Đã trả Âm kho
                                      </span>
                                    ) : (
                                      <button
                                        type="button"
                                        onClick={() => openReturnNegativeModal(emp, h.order_number)}
                                        className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2 py-0.5 text-[10px] font-semibold text-white hover:bg-emerald-700"
                                      >
                                        <ArrowUpCircle size={11} />
                                        Trả Âm kho nguyên đơn
                                      </button>
                                    )
                                  ) : (
                                    <span className="text-[10px] text-slate-400">—</span>
                                  )}
                                </td>
                              </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    )}

                    {emp.order_numbers.length > 0 && (
                      <div className="border-t border-slate-200 bg-slate-50 px-3 py-1.5 text-[10px] text-slate-500">
                        Các mã Đơn Âm_Dương:{" "}
                        <span className="font-mono text-slate-700">{emp.order_numbers.join(", ")}</span>
                      </div>
                    )}
                  </>
                )}
              </div>
            );
          })}
        </div>
      )}
      <FullOrderVarianceModal
        open={returnTarget !== null}
        orders={returnTarget ? [returnTarget] : []}
        initialOrderNumber={returnTarget?.orderNumber}
        initialMode="RETURN_NEGATIVE"
        lockOrderSelection
        onClose={() => setReturnTarget(null)}
        onSuccess={(msg) => {
          setToast(msg);
          void loadData();
        }}
      />
    </div>
  );
}

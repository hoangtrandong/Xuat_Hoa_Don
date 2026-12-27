"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRightLeft,
  ArrowUpCircle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Download,
  History,
  Loader2,
  RefreshCw,
  RotateCcw,
  Scale,
  Search,
  Users,
  X,
} from "lucide-react";
import * as XLSX from "xlsx";
import PageHeader from "@/components/ui/PageHeader";
import StatCard from "@/components/ui/StatCard";
import FullOrderVarianceModal, {
  type VarianceOrderOption,
} from "@/components/sales/FullOrderVarianceModal";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";
import { usePermission } from "@/lib/permissions";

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
  settled_to_debt_amount?: number;
  remaining_variance_amount?: number;
  skus: VarianceSkuRow[];
  history?: VarianceHistoryRow[];
}

interface VarianceSettlementRecord {
  id: number;
  settlement_code: string;
  document_date: string;
  source_staff_label: string;
  target_employee_id: number;
  target_employee_code: string;
  target_employee_name: string;
  direction: "TO_EMPLOYEE_DEBT" | "FROM_EMPLOYEE_DEBT";
  amount: number;
  signed_amount: number;
  reason: string;
  status: "POSTED" | "REVERSED";
  created_by: string;
  created_at: string | null;
  reversed_by: string;
  reversed_at: string | null;
  reversal_reason: string;
}

interface VarianceSummaryResponse {
  total_variance_orders: number;
  total_net_variance_qty: number;
  total_net_variance_amount: number;
  total_settled_amount?: number;
  total_remaining_variance_amount?: number;
  employees: VarianceEmployeeRow[];
  settlements?: VarianceSettlementRecord[];
}

interface EmployeeOption {
  id: number;
  code: string;
  name: string;
  status?: string;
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
  const { can } = usePermission();
  const canCreateSettlement = can("sales.stock_variance", "create");
  const canDeleteSettlement = can("sales.stock_variance", "delete");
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
  const [errorMsg, setErrorMsg] = useState("");
  const [pageTab, setPageTab] = useState<"EMPLOYEES" | "SETTLEMENTS">("EMPLOYEES");
  const [employeeOptions, setEmployeeOptions] = useState<EmployeeOption[]>([]);

  // Modal Kết chuyển Công nợ NV (On-Account CNAD)
  const [settleSourceStaff, setSettleSourceStaff] = useState<string | null>(null);
  const [settleTargetEmpId, setSettleTargetEmpId] = useState<string>("");
  const [settleDirection, setSettleDirection] = useState<"TO_EMPLOYEE_DEBT" | "FROM_EMPLOYEE_DEBT">("TO_EMPLOYEE_DEBT");
  const [settleAmount, setSettleAmount] = useState<string>("");
  const [settleDate, setSettleDate] = useState<string>(toLocalISODate(new Date()));
  const [settleReason, setSettleReason] = useState<string>("");
  const [submittingSettle, setSubmittingSettle] = useState(false);
  const [reversingId, setReversingId] = useState<number | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams();
      if (dateFrom) params.set("date_from", dateFrom);
      if (dateTo) params.set("date_to", dateTo);
      const qs = params.toString();
      const [res, empRes] = await Promise.all([
        apiFetch(`${API_URL}/sync/vinamilk-orders/variance-summary${qs ? `?${qs}` : ""}`),
        apiFetch(`${API_URL}/employees/?limit=1000`),
      ]);
      if (res.ok) {
        setData(await res.json());
      }
      if (empRes.ok) {
        const list = (await empRes.json()) as EmployeeOption[];
        setEmployeeOptions(
          (Array.isArray(list) ? list : []).filter(
            (e) => (e.status || "active").toLowerCase() !== "inactive"
          )
        );
      }
    } finally {
      setLoading(false);
    }
  }, [dateFrom, dateTo]);

  function openSettleModal(emp: VarianceEmployeeRow) {
    setErrorMsg("");
    setSettleSourceStaff(emp.employee_username);
    const rem = emp.remaining_variance_amount ?? emp.net_variance_amount;
    setSettleDirection(rem < 0 ? "FROM_EMPLOYEE_DEBT" : "TO_EMPLOYEE_DEBT");
    setSettleAmount(rem !== 0 ? String(Math.round(Math.abs(rem))) : "");
    setSettleDate(toLocalISODate(new Date()));
    setSettleReason("");
    const labelLow = emp.employee_username.toLowerCase();
    const matched = employeeOptions.find(
      (e) =>
        labelLow.includes(e.code.toLowerCase()) ||
        (e.name && labelLow.includes(e.name.toLowerCase()))
    );
    setSettleTargetEmpId(matched ? String(matched.id) : "");
  }

  async function handleSubmitSettlement(e: React.FormEvent) {
    e.preventDefault();
    if (!settleSourceStaff) return;
    const amt = Number(settleAmount);
    if (!settleTargetEmpId) {
      setErrorMsg("Vui lòng chọn nhân viên nhận công nợ.");
      return;
    }
    if (!amt || amt <= 0) {
      setErrorMsg("Số tiền kết chuyển phải lớn hơn 0.");
      return;
    }
    if (settleReason.trim().length < 3) {
      setErrorMsg("Vui lòng nhập lý do kết chuyển (tối thiểu 3 ký tự).");
      return;
    }
    setSubmittingSettle(true);
    setErrorMsg("");
    try {
      const res = await apiFetch(`${API_URL}/sync/vinamilk-orders/variance-settlements`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source_staff_label: settleSourceStaff,
          target_employee_id: Number(settleTargetEmpId),
          direction: settleDirection,
          amount: amt,
          document_date: settleDate || toLocalISODate(new Date()),
          reason: settleReason.trim(),
        }),
      });
      const payload = (await res.json().catch(() => ({}))) as {
        detail?: string;
        message?: string;
        over_debt_limit?: boolean;
        current_employee_debt?: number;
        debt_limit?: number;
      };
      if (!res.ok) {
        throw new Error(payload.detail || "Không thể lập chứng từ kết chuyển công nợ.");
      }
      const warn = payload.over_debt_limit
        ? ` (Lưu ý: công nợ NV hiện đạt ${formatNumber(payload.current_employee_debt ?? 0)}đ, vượt hạn mức ${formatNumber(payload.debt_limit ?? 0)}đ)`
        : "";
      setToast((payload.message || "Đã lập chứng từ kết chuyển công nợ thành công.") + warn);
      setSettleSourceStaff(null);
      await loadData();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Lỗi lập chứng từ kết chuyển công nợ.");
    } finally {
      setSubmittingSettle(false);
    }
  }

  async function handleReverseSettlement(rec: VarianceSettlementRecord) {
    const reason = window.prompt(
      `Nhập lý do đảo bút toán chứng từ ${rec.settlement_code} (${formatNumber(rec.amount)} đ):`,
      "Điều chỉnh sai sót kết chuyển"
    );
    if (!reason || reason.trim().length < 3) return;
    setReversingId(rec.id);
    setErrorMsg("");
    try {
      const res = await apiFetch(
        `${API_URL}/sync/vinamilk-orders/variance-settlements/${rec.id}/reverse`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reason: reason.trim() }),
        }
      );
      const payload = (await res.json().catch(() => ({}))) as { detail?: string; message?: string };
      if (!res.ok) {
        throw new Error(payload.detail || "Không thể đảo bút toán chứng từ.");
      }
      setToast(payload.message || `Đã đảo bút toán ${rec.settlement_code}.`);
      await loadData();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Lỗi đảo bút toán.");
    } finally {
      setReversingId(null);
    }
  }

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
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <StatCard
          label="NVBH / Đơn Âm_Dương"
          value={`${formatNumber(data?.employees.length ?? 0)} NV · ${formatNumber(data?.total_variance_orders ?? 0)} đơn`}
          icon={<Users size={18} />}
        />
        <StatCard
          label="Tổng Lượng Âm_Dương"
          value={`${(data?.total_net_variance_qty ?? 0) > 0 ? "+" : ""}${formatNumber(data?.total_net_variance_qty ?? 0)} SP`}
          icon={<Scale size={18} />}
        />
        <StatCard
          label="Giá trị hàng (theo SKU)"
          value={`${(data?.total_net_variance_amount ?? 0) > 0 ? "+" : ""}${formatNumber(data?.total_net_variance_amount ?? 0)} đ`}
          icon={<Scale size={18} />}
        />
        <StatCard
          label="Đã kết chuyển Công nợ NV"
          value={`${(data?.total_settled_amount ?? 0) > 0 ? "+" : ""}${formatNumber(data?.total_settled_amount ?? 0)} đ`}
          icon={<ArrowRightLeft size={18} />}
        />
        <StatCard
          label="Giá trị Âm–Dương còn lại"
          value={`${(data?.total_remaining_variance_amount ?? data?.total_net_variance_amount ?? 0) > 0 ? "+" : ""}${formatNumber(data?.total_remaining_variance_amount ?? data?.total_net_variance_amount ?? 0)} đ`}
          icon={<Scale size={18} />}
        />
      </div>

      {errorMsg && (
        <div className="flex items-center justify-between rounded border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-700">
          <span className="inline-flex items-center gap-1.5">
            <AlertTriangle size={14} /> {errorMsg}
          </span>
          <button type="button" onClick={() => setErrorMsg("")} className="ml-2 hover:underline">
            Đóng
          </button>
        </div>
      )}

      {/* Tab cấp trang: Sổ Âm-Dương theo NVBH | Chứng từ kết chuyển CNAD */}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => setPageTab("EMPLOYEES")}
          className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-semibold transition-colors ${
            pageTab === "EMPLOYEES"
              ? "bg-[#14263d] text-white"
              : "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
          }`}
        >
          <Scale size={13} />
          Sổ Hiện vật & Giá trị theo NVBH ({filteredEmployees.length})
        </button>
        <button
          type="button"
          onClick={() => setPageTab("SETTLEMENTS")}
          className={`inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-xs font-semibold transition-colors ${
            pageTab === "SETTLEMENTS"
              ? "bg-[#14263d] text-white"
              : "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
          }`}
        >
          <History size={13} />
          Chứng từ kết chuyển Công nợ NV ({(data?.settlements ?? []).filter((s) => s.status === "POSTED").length})
        </button>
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

      {/* Danh sách chứng từ kết chuyển hoặc tích lũy theo từng NVBH */}
      {pageTab === "SETTLEMENTS" ? (
        <div className="overflow-hidden rounded-lg border border-slate-300 bg-white shadow-sm">
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left">
              <thead className="bg-slate-100 text-[10px] font-semibold uppercase text-slate-600">
                <tr>
                  <th className="px-3 py-2">Mã chứng từ</th>
                  <th className="px-3 py-2">Ngày</th>
                  <th className="px-3 py-2">NVBH nguồn (Âm–Dương)</th>
                  <th className="px-3 py-2">NV nhận công nợ</th>
                  <th className="px-3 py-2">Chiều hạch toán</th>
                  <th className="px-3 py-2 text-right">Số tiền</th>
                  <th className="px-3 py-2">Lý do</th>
                  <th className="px-3 py-2 text-center">Trạng thái</th>
                  <th className="px-3 py-2 text-right">Thao tác</th>
                </tr>
              </thead>
              <tbody className="text-[11px]">
                {(data?.settlements ?? []).length === 0 ? (
                  <tr>
                    <td colSpan={9} className="px-4 py-10 text-center text-xs text-slate-400">
                      Chưa có chứng từ kết chuyển công nợ (CNAD-...) nào. Hãy bấm nút &ldquo;Chuyển Công nợ NV&rdquo; ở từng NVBH để lập chứng từ.
                    </td>
                  </tr>
                ) : (
                  (data?.settlements ?? []).map((s) => (
                    <tr
                      key={s.id}
                      className={`border-b border-slate-100 even:bg-amber-50/40 ${
                        s.status === "REVERSED" ? "opacity-60" : ""
                      }`}
                    >
                      <td className="px-3 py-2 font-mono font-bold text-sky-800">{s.settlement_code}</td>
                      <td className="px-3 py-2 font-mono text-slate-600">{s.document_date}</td>
                      <td className="px-3 py-2 text-slate-700">{s.source_staff_label}</td>
                      <td className="px-3 py-2 font-medium text-slate-800">
                        {s.target_employee_code} - {s.target_employee_name}
                      </td>
                      <td className="px-3 py-2">
                        {s.direction === "TO_EMPLOYEE_DEBT" ? (
                          <span className="rounded bg-rose-100 px-1.5 py-0.5 text-[10px] font-semibold text-rose-700">
                            +Tăng nợ NV
                          </span>
                        ) : (
                          <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                            -Giảm nợ NV
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-right font-mono font-bold text-slate-800">
                        {formatNumber(s.amount)} đ
                      </td>
                      <td className="px-3 py-2 text-slate-600">
                        {s.reason}
                        {s.status === "REVERSED" && s.reversal_reason && (
                          <div className="text-[10px] text-red-600">Đảo: {s.reversal_reason}</div>
                        )}
                      </td>
                      <td className="px-3 py-2 text-center">
                        {s.status === "POSTED" ? (
                          <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-bold text-emerald-800">
                            Đã ghi sổ
                          </span>
                        ) : (
                          <span className="rounded bg-slate-200 px-1.5 py-0.5 text-[10px] font-bold text-slate-600">
                            Đã đảo
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-right">
                        {s.status === "POSTED" && canDeleteSettlement && (
                          <button
                            type="button"
                            disabled={reversingId === s.id}
                            onClick={() => void handleReverseSettlement(s)}
                            className="inline-flex items-center gap-1 rounded bg-red-700 hover:bg-red-800 px-2 py-1 text-[10px] font-semibold text-white disabled:opacity-50"
                          >
                            {reversingId === s.id ? (
                              <Loader2 size={10} className="animate-spin" />
                            ) : (
                              <RotateCcw size={10} />
                            )}
                            Đảo bút toán
                          </button>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      ) : loading ? (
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
                    {(emp.settled_to_debt_amount ?? 0) !== 0 && (
                      <span>
                        Đã chuyển CN:{" "}
                        <strong className="text-violet-300">
                          {(emp.settled_to_debt_amount ?? 0) > 0 ? "+" : ""}
                          {formatNumber(emp.settled_to_debt_amount ?? 0)}
                        </strong>
                      </span>
                    )}
                    <span>
                      Còn lại:{" "}
                      <strong className="text-emerald-300">
                        {(emp.remaining_variance_amount ?? emp.net_variance_amount) > 0 ? "+" : ""}
                        {formatNumber(emp.remaining_variance_amount ?? emp.net_variance_amount)}
                      </strong>
                    </span>
                    {canCreateSettlement && (
                    <span
                      role="button"
                      tabIndex={0}
                      onClick={(e) => {
                        e.stopPropagation();
                        openSettleModal(emp);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          e.stopPropagation();
                          openSettleModal(emp);
                        }
                      }}
                      className="inline-flex items-center gap-1 rounded bg-sky-600 hover:bg-sky-500 px-2 py-0.5 font-sans text-[10px] font-semibold text-white transition-colors"
                      title="Lập chứng từ chuyển tiền sang Sổ Công nợ Nhân viên (CNAD)"
                    >
                      <ArrowRightLeft size={10} /> Chuyển Công nợ NV
                    </span>
                    )}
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

      {/* Modal Kết chuyển Công nợ NV (chuẩn CreateOrderForm) */}
      {settleSourceStaff && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
          <form
            onSubmit={handleSubmitSettlement}
            className="w-full max-w-2xl overflow-hidden border border-slate-400 bg-white shadow-lg"
          >
            <header className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <ArrowRightLeft size={17} className="text-red-500" />
                <h2 className="text-xs font-bold uppercase tracking-wide text-white">
                  Kết Chuyển Công Nợ Từ Sổ Âm–Dương Sang Nhân Viên (CNAD)
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setSettleSourceStaff(null)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </header>

            <div className="space-y-3 p-3">
              <div className="rounded border border-sky-200 bg-sky-50/60 px-2.5 py-1.5 text-xs text-sky-900">
                NVBH nguồn trên Sổ Âm–Dương: <strong>{settleSourceStaff}</strong>
              </div>
              {errorMsg && (
                <div className="flex items-center gap-2 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
                  <AlertTriangle size={14} /> {errorMsg}
                </div>
              )}
              <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2">
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Chiều kết chuyển *
                  </label>
                  <select
                    value={settleDirection}
                    onChange={(e) =>
                      setSettleDirection(
                        e.target.value as "TO_EMPLOYEE_DEBT" | "FROM_EMPLOYEE_DEBT"
                      )
                    }
                    className={inputCls}
                  >
                    <option value="TO_EMPLOYEE_DEBT">Tăng công nợ NV (+Nợ tiền NV)</option>
                    <option value="FROM_EMPLOYEE_DEBT">Giảm công nợ NV (-Cấn trừ nợ NV)</option>
                  </select>
                </div>
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Nhân viên nhận công nợ *
                  </label>
                  <select
                    value={settleTargetEmpId}
                    onChange={(e) => setSettleTargetEmpId(e.target.value)}
                    className={inputCls}
                  >
                    <option value="">-- Chọn nhân viên --</option>
                    {employeeOptions.map((emp) => (
                      <option key={emp.id} value={emp.id}>
                        {emp.code} - {emp.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Số tiền kết chuyển (VNĐ) *
                  </label>
                  <input
                    type="number"
                    min={1}
                    step="any"
                    value={settleAmount}
                    onChange={(e) => setSettleAmount(e.target.value)}
                    placeholder="VD: 2000000"
                    className={inputCls}
                  />
                </div>
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Ngày chứng từ *
                  </label>
                  <input
                    type="date"
                    value={settleDate}
                    onChange={(e) => setSettleDate(e.target.value)}
                    className={inputCls}
                  />
                </div>
                <div className="sm:col-span-2">
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Lý do kết chuyển (bắt buộc) *
                  </label>
                  <input
                    type="text"
                    value={settleReason}
                    onChange={(e) => setSettleReason(e.target.value)}
                    placeholder="VD: Chốt công nợ Dương kho / chênh lệch chiết khấu chuyển sang công nợ NV..."
                    className={inputCls}
                  />
                </div>
              </div>
            </div>

            <footer className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
              <span className="text-[10px] text-slate-500">
                Hạch toán On-Account vào Sổ cái Công nợ NV (không thay đổi SL hiện vật SKU, hỗ trợ Đảo bút toán).
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setSettleSourceStaff(null)}
                  className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-800"
                >
                  Đóng
                </button>
                <button
                  type="submit"
                  disabled={submittingSettle}
                  className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:bg-slate-300"
                >
                  {submittingSettle ? (
                    <Loader2 size={13} className="animate-spin" />
                  ) : (
                    <CheckCircle2 size={13} />
                  )}
                  Xác nhận kết chuyển
                </button>
              </div>
            </footer>
          </form>
        </div>
      )}
    </div>
  );
}

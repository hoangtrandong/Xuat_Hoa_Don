"use client";

import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  ArrowRightLeft,
  CheckCircle2,
  History,
  Loader2,
  RotateCcw,
  Scale,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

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
  settled_to_debt_amount?: number;
  remaining_variance_amount?: number;
  skus: OrderVarianceSku[];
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

interface OrderVarianceSummary {
  total_variance_orders: number;
  total_net_variance_qty: number;
  total_net_variance_amount: number;
  total_settled_amount?: number;
  total_remaining_variance_amount?: number;
  employees: OrderVarianceEmployee[];
  settlements?: VarianceSettlementRecord[];
}

interface EmployeeOption {
  id: number;
  code: string;
  name: string;
  status?: string;
}

interface StockVarianceLedgerModalProps {
  open: boolean;
  onClose: () => void;
}

function todayStr(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export default function StockVarianceLedgerModal({
  open,
  onClose,
}: StockVarianceLedgerModalProps) {
  const [data, setData] = useState<OrderVarianceSummary | null>(null);
  const [employees, setEmployees] = useState<EmployeeOption[]>([]);
  const [loading, setLoading] = useState(false);
  const [activeTab, setActiveTab] = useState<"LEDGER" | "SETTLEMENTS">("LEDGER");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Form Kết chuyển tiền Âm-Dương sang Công nợ NV
  const [settleSourceStaff, setSettleSourceStaff] = useState<string | null>(null);
  const [settleTargetEmpId, setSettleTargetEmpId] = useState<string>("");
  const [settleDirection, setSettleDirection] = useState<"TO_EMPLOYEE_DEBT" | "FROM_EMPLOYEE_DEBT">("TO_EMPLOYEE_DEBT");
  const [settleAmount, setSettleAmount] = useState<string>("");
  const [settleDate, setSettleDate] = useState<string>(todayStr());
  const [settleReason, setSettleReason] = useState<string>("");
  const [submittingSettle, setSubmittingSettle] = useState(false);
  const [reversingId, setReversingId] = useState<number | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [varRes, empRes] = await Promise.all([
        apiFetch(`${API_URL}/sync/vinamilk-orders/variance-summary`),
        apiFetch(`${API_URL}/employees/?limit=1000`),
      ]);
      if (varRes.ok) {
        setData(await varRes.json());
      }
      if (empRes.ok) {
        const empList = (await empRes.json()) as EmployeeOption[];
        setEmployees(
          (Array.isArray(empList) ? empList : []).filter(
            (e) => (e.status || "active").toLowerCase() !== "inactive"
          )
        );
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setError("");
    setNotice("");
    setSettleSourceStaff(null);
    setActiveTab("LEDGER");
    void loadData();
  }, [open, loadData]);

  function openSettleForm(emp: OrderVarianceEmployee) {
    setError("");
    setNotice("");
    setSettleSourceStaff(emp.employee_username);
    const rem = emp.remaining_variance_amount ?? emp.net_variance_amount;
    setSettleDirection(rem < 0 ? "FROM_EMPLOYEE_DEBT" : "TO_EMPLOYEE_DEBT");
    setSettleAmount(rem !== 0 ? String(Math.round(Math.abs(rem))) : "");
    setSettleDate(todayStr());
    setSettleReason("");

    // Tự động khớp nhân viên nhận công nợ theo mã hoặc tên trong label NVBH
    const labelLow = emp.employee_username.toLowerCase();
    const matched = employees.find(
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
      setError("Vui lòng chọn nhân viên nhận công nợ.");
      return;
    }
    if (!amt || amt <= 0) {
      setError("Số tiền kết chuyển phải lớn hơn 0.");
      return;
    }
    if (settleReason.trim().length < 3) {
      setError("Vui lòng nhập lý do kết chuyển (tối thiểu 3 ký tự).");
      return;
    }

    setSubmittingSettle(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/sync/vinamilk-orders/variance-settlements`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source_staff_label: settleSourceStaff,
          target_employee_id: Number(settleTargetEmpId),
          direction: settleDirection,
          amount: amt,
          document_date: settleDate || todayStr(),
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
      setNotice((payload.message || "Đã lập chứng từ kết chuyển công nợ thành công.") + warn);
      setSettleSourceStaff(null);
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi lập chứng từ kết chuyển công nợ.");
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
    setError("");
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
      setNotice(payload.message || `Đã đảo bút toán ${rec.settlement_code}.`);
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi đảo bút toán.");
    } finally {
      setReversingId(null);
    }
  }

  if (!open) return null;

  const settlements = data?.settlements ?? [];
  const postedSettlementCount = settlements.filter((s) => s.status === "POSTED").length;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <div className="flex max-h-[92vh] w-full max-w-5xl flex-col border border-slate-400 bg-white shadow-lg">
        {/* Header chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <Scale size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              Sổ Tích Lũy Đơn Âm_Dương & Kết Chuyển Công Nợ Nhân Viên
            </h2>
          </div>
          <div className="flex items-center gap-2">
            <div className="inline-flex rounded border border-white/20 bg-white/10 p-0.5 text-[10px] font-semibold">
              <button
                type="button"
                onClick={() => setActiveTab("LEDGER")}
                className={`rounded px-2 py-0.5 transition-colors ${
                  activeTab === "LEDGER" ? "bg-sky-600 text-white" : "text-slate-200 hover:bg-white/10"
                }`}
              >
                Sổ Hiện vật & Giá trị
              </button>
              <button
                type="button"
                onClick={() => setActiveTab("SETTLEMENTS")}
                className={`inline-flex items-center gap-1 rounded px-2 py-0.5 transition-colors ${
                  activeTab === "SETTLEMENTS" ? "bg-sky-600 text-white" : "text-slate-200 hover:bg-white/10"
                }`}
              >
                <History size={11} /> Chứng từ kết chuyển ({postedSettlementCount})
              </button>
            </div>
            <button
              type="button"
              onClick={onClose}
              className="rounded p-1 text-white hover:bg-white/10"
            >
              <X size={16} />
            </button>
          </div>
        </div>

        {/* Summary strip 4 KPI */}
        <div className="grid gap-2 border-b border-slate-200 bg-slate-50 px-3 py-2 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded border border-slate-200 bg-white px-2.5 py-1.5">
            <div className="text-[10px] font-semibold text-slate-600">
              Tổng Đơn / Lượng Âm_Dương
            </div>
            <div className="text-sm font-bold text-slate-900">
              {formatNumber(data?.total_variance_orders ?? 0)} đơn ·{" "}
              <span className="text-amber-700">
                {(data?.total_net_variance_qty ?? 0) > 0 ? "+" : ""}
                {formatNumber(data?.total_net_variance_qty ?? 0)} ĐV
              </span>
            </div>
          </div>
          <div className="rounded border border-sky-200 bg-sky-50 px-2.5 py-1.5">
            <div className="text-[10px] font-semibold text-sky-800">
              Giá trị hàng Âm–Dương (theo SKU)
            </div>
            <div className="text-sm font-bold text-sky-900">
              {(data?.total_net_variance_amount ?? 0) > 0 ? "+" : ""}
              {formatNumber(data?.total_net_variance_amount ?? 0)} đ
            </div>
          </div>
          <div className="rounded border border-violet-200 bg-violet-50 px-2.5 py-1.5">
            <div className="text-[10px] font-semibold text-violet-800">
              Đã kết chuyển sang Công nợ NV
            </div>
            <div className="text-sm font-bold text-violet-900">
              {(data?.total_settled_amount ?? 0) > 0 ? "+" : ""}
              {formatNumber(data?.total_settled_amount ?? 0)} đ
            </div>
          </div>
          <div className="rounded border border-emerald-200 bg-emerald-50 px-2.5 py-1.5">
            <div className="text-[10px] font-semibold text-emerald-800">
              Giá trị Âm–Dương còn lại
            </div>
            <div className="text-sm font-bold text-emerald-900">
              {(data?.total_remaining_variance_amount ?? 0) > 0 ? "+" : ""}
              {formatNumber(
                data?.total_remaining_variance_amount ?? data?.total_net_variance_amount ?? 0
              )}{" "}
              đ
            </div>
          </div>
        </div>

        {/* Alerts */}
        {(error || notice) && (
          <div className="px-3 pt-2">
            {error && (
              <div className="flex items-center gap-2 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
                <AlertTriangle size={14} className="shrink-0" />
                <span>{error}</span>
              </div>
            )}
            {notice && (
              <div className="flex items-center gap-2 rounded border border-emerald-200 bg-emerald-50 px-2.5 py-1.5 text-xs text-emerald-800">
                <CheckCircle2 size={14} className="shrink-0" />
                <span>{notice}</span>
              </div>
            )}
          </div>
        )}

        {/* Form Kết chuyển On-Account (hiển thị khi bấm Chuyển sang Công nợ NV) */}
        {settleSourceStaff && (
          <form
            onSubmit={handleSubmitSettlement}
            className="mx-3 mt-2.5 rounded border border-sky-300 bg-sky-50/50 p-2.5"
          >
            <div className="mb-2 flex items-center justify-between">
              <div className="flex items-center gap-1.5 text-[11px] font-bold uppercase text-sky-900">
                <ArrowRightLeft size={13} className="text-sky-600" />
                Lập chứng từ kết chuyển Công nợ NV (On-Account · Không thay đổi SL SKU) — Nguồn:{" "}
                <span className="text-rose-700">{settleSourceStaff}</span>
              </div>
              <button
                type="button"
                onClick={() => setSettleSourceStaff(null)}
                className="rounded p-0.5 text-slate-500 hover:bg-slate-200"
              >
                <X size={13} />
              </button>
            </div>
            <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 lg:grid-cols-4">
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
                  {employees.map((emp) => (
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
              <div className="sm:col-span-2 lg:col-span-3">
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Lý do kết chuyển (bắt buộc) *
                </label>
                <input
                  type="text"
                  value={settleReason}
                  onChange={(e) => setSettleReason(e.target.value)}
                  placeholder="VD: Chốt công nợ Dương kho T12/2026 chuyển sang trừ lương / thu tiền mặt..."
                  className={inputCls}
                />
              </div>
              <div className="flex items-end justify-end gap-1.5">
                <button
                  type="button"
                  onClick={() => setSettleSourceStaff(null)}
                  className="rounded bg-slate-200 px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-300"
                >
                  Hủy
                </button>
                <button
                  type="submit"
                  disabled={submittingSettle}
                  className="inline-flex items-center gap-1 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:bg-slate-300"
                >
                  {submittingSettle ? (
                    <Loader2 size={12} className="animate-spin" />
                  ) : (
                    <CheckCircle2 size={12} />
                  )}
                  Xác nhận kết chuyển
                </button>
              </div>
            </div>
          </form>
        )}

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-3">
          {loading ? (
            <div className="py-8 text-center text-xs text-slate-500">
              Đang tải Sổ tích lũy Âm_Dương...
            </div>
          ) : activeTab === "SETTLEMENTS" ? (
            settlements.length === 0 ? (
              <div className="py-8 text-center text-xs text-slate-400">
                Chưa có chứng từ kết chuyển công nợ (CNAD-...) nào.
              </div>
            ) : (
              <div className="overflow-x-auto border border-slate-200">
                <table className="w-full border-collapse text-left">
                  <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <th className="px-2 py-1.5">Mã chứng từ</th>
                      <th className="px-2 py-1.5">Ngày</th>
                      <th className="px-2 py-1.5">NVBH nguồn (Âm–Dương)</th>
                      <th className="px-2 py-1.5">NV nhận công nợ</th>
                      <th className="px-2 py-1.5">Chiều hạch toán</th>
                      <th className="px-2 py-1.5 text-right">Số tiền</th>
                      <th className="px-2 py-1.5">Lý do</th>
                      <th className="px-2 py-1.5 text-center">Trạng thái</th>
                      <th className="px-2 py-1.5 text-right">Thao tác</th>
                    </tr>
                  </thead>
                  <tbody className="text-[11px]">
                    {settlements.map((s) => (
                      <tr
                        key={s.id}
                        className={`border-b border-slate-100 even:bg-amber-50/40 ${
                          s.status === "REVERSED" ? "opacity-60" : ""
                        }`}
                      >
                        <td className="px-2 py-1.5 font-mono font-bold text-sky-800">
                          {s.settlement_code}
                        </td>
                        <td className="px-2 py-1.5 text-slate-600">{s.document_date}</td>
                        <td className="px-2 py-1.5 text-slate-700">{s.source_staff_label}</td>
                        <td className="px-2 py-1.5 font-medium text-slate-800">
                          {s.target_employee_code} - {s.target_employee_name}
                        </td>
                        <td className="px-2 py-1.5">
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
                        <td className="px-2 py-1.5 text-right font-mono font-bold text-slate-800">
                          {formatNumber(s.amount)} đ
                        </td>
                        <td className="px-2 py-1.5 text-slate-600 max-w-[180px] truncate" title={s.reason}>
                          {s.reason}
                          {s.status === "REVERSED" && s.reversal_reason && (
                            <div className="text-[10px] text-red-600">
                              Đảo: {s.reversal_reason}
                            </div>
                          )}
                        </td>
                        <td className="px-2 py-1.5 text-center">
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
                        <td className="px-2 py-1.5 text-right">
                          {s.status === "POSTED" && (
                            <button
                              type="button"
                              disabled={reversingId === s.id}
                              onClick={() => void handleReverseSettlement(s)}
                              className="inline-flex items-center gap-1 rounded bg-red-700 hover:bg-red-800 px-2 py-0.5 text-[10px] font-semibold text-white disabled:opacity-50"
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
                    ))}
                  </tbody>
                </table>
              </div>
            )
          ) : !data || data.employees.length === 0 ? (
            <div className="py-8 text-center text-xs text-slate-400">
              Hiện chưa có Đơn Âm_Dương nào được ghi nhận.
            </div>
          ) : (
            <div className="space-y-3">
              {data.employees.map((emp) => {
                const settled = emp.settled_to_debt_amount ?? 0;
                const remaining = emp.remaining_variance_amount ?? emp.net_variance_amount;
                return (
                  <div key={emp.employee_username} className="border border-slate-200">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-1.5 text-[11px] font-bold text-sky-900">
                      <span>
                        NVBH: {emp.employee_username}{" "}
                        <span className="font-normal text-slate-500">
                          ({emp.order_count} Đơn Âm_Dương)
                        </span>
                      </span>
                      <div className="flex flex-wrap items-center gap-2.5 font-mono text-[11px]">
                        <span
                          className={
                            emp.net_variance_qty < 0
                              ? "text-amber-700"
                              : emp.net_variance_qty > 0
                                ? "text-sky-700"
                                : "text-slate-600"
                          }
                        >
                          SL: {emp.net_variance_qty > 0 ? "+" : ""}
                          {formatNumber(emp.net_variance_qty)}
                        </span>
                        <span className="text-slate-700">
                          Hàng: {emp.net_variance_amount > 0 ? "+" : ""}
                          {formatNumber(emp.net_variance_amount)}đ
                        </span>
                        {settled !== 0 && (
                          <span className="text-violet-700">
                            Đã chuyển CN: {settled > 0 ? "+" : ""}
                            {formatNumber(settled)}đ
                          </span>
                        )}
                        <span className="font-bold text-emerald-800">
                          Còn lại: {remaining > 0 ? "+" : ""}
                          {formatNumber(remaining)}đ
                        </span>
                        <button
                          type="button"
                          onClick={() => openSettleForm(emp)}
                          className="inline-flex items-center gap-1 rounded bg-sky-600 hover:bg-sky-700 px-2 py-0.5 font-sans text-[10px] font-semibold text-white transition-colors"
                          title="Chuyển một số tiền từ Sổ Âm–Dương sang Sổ Công nợ Nhân viên"
                        >
                          <ArrowRightLeft size={10} /> Chuyển Công nợ NV
                        </button>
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
                );
              })}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">
            Chứng từ kết chuyển (CNAD) hạch toán On-Account vào Sổ cái Công nợ Nhân viên (bất biến, hỗ trợ Đảo bút toán).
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

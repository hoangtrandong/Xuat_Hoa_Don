"use client";
// src/app/sales/accounting-periods/page.tsx
import { useCallback, useEffect, useState } from "react";
import {
  Lock,
  Unlock,
  ShieldCheck,
  CheckCircle2,
  X,
  Loader2,
  Calendar,
  History,
  AlertTriangle,
} from "lucide-react";
import PageHeader from "@/components/ui/PageHeader";
import Badge from "@/components/ui/Badge";
import { API_URL, apiFetch } from "@/lib/api";
import { useDistributorContext } from "@/lib/distributor-context";

interface PeriodMonth {
  id: number | null;
  distributor_id: number;
  company_id: number | null;
  year: number;
  month: number;
  is_locked: boolean;
  note: string | null;
  locked_at: string | null;
  locked_by: string | null;
  unlocked_at: string | null;
  unlocked_by: string | null;
  unlock_reason: string | null;
}

interface PeriodHistoryRow {
  id: number;
  action: string;
  actor_username: string | null;
  detail: string | null;
  created_at: string | null;
}

interface CompanyOption {
  id: number;
  code: string;
  name: string;
  tax_code?: string | null;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

function fmtDateTime(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso.endsWith("Z") ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("vi-VN");
}

export default function AccountingPeriodsPage() {
  const {
    distributors,
    effectiveDistributorId,
    effectiveDistributor,
    isSuperAdmin,
  } = useDistributorContext();

  const currentYear = new Date().getFullYear();
  const [year, setYear] = useState<number>(currentYear);
  const [selectedDistId, setSelectedDistId] = useState<string>("");
  const [companyId, setCompanyId] = useState<string>("");
  const [companies, setCompanies] = useState<CompanyOption[]>([]);

  const [months, setMonths] = useState<PeriodMonth[]>([]);
  const [history, setHistory] = useState<PeriodHistoryRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  // Modal state
  const [modalMode, setModalMode] = useState<"lock" | "unlock" | null>(null);
  const [targetMonth, setTargetMonth] = useState<PeriodMonth | null>(null);
  const [modalReason, setModalReason] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const activeDistId =
    effectiveDistributorId !== null
      ? effectiveDistributorId
      : selectedDistId
      ? Number(selectedDistId)
      : distributors[0]?.id ?? null;

  useEffect(() => {
    if (effectiveDistributorId !== null) {
      setSelectedDistId(String(effectiveDistributorId));
    } else if (!selectedDistId && distributors.length > 0) {
      setSelectedDistId(String(distributors[0].id));
    }
  }, [effectiveDistributorId, distributors, selectedDistId]);

  const loadCompanies = useCallback(() => {
    if (!activeDistId) return;
    apiFetch(`${API_URL}/companies/?distributor_id=${activeDistId}&limit=500`)
      .then((r) => (r.ok ? r.json() : []))
      .then((list: CompanyOption[]) => {
        setCompanies(list);
        setCompanyId((prev) => (prev && list.some((c) => String(c.id) === prev) ? prev : ""));
      })
      .catch(() => setCompanies([]));
  }, [activeDistId]);

  const loadPeriods = useCallback(async () => {
    if (!activeDistId) return;
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams({
        year: String(year),
        distributor_id: String(activeDistId),
      });
      if (companyId) params.set("company_id", companyId);
      const res = await apiFetch(`${API_URL}/accounting-periods/?${params.toString()}`);
      const data = (await res.json().catch(() => ({}))) as {
        months?: PeriodMonth[];
        history?: PeriodHistoryRow[];
        detail?: string;
      };
      if (!res.ok) throw new Error(data.detail ?? "Không thể tải danh sách kỳ kế toán.");
      setMonths(data.months ?? []);
      setHistory(data.history ?? []);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi tải dữ liệu kỳ kế toán.");
    } finally {
      setLoading(false);
    }
  }, [activeDistId, year, companyId]);

  useEffect(() => {
    loadCompanies();
  }, [loadCompanies]);

  useEffect(() => {
    void loadPeriods();
  }, [loadPeriods]);

  function openModal(mode: "lock" | "unlock", m: PeriodMonth) {
    setModalMode(mode);
    setTargetMonth(m);
    setModalReason("");
    setError("");
    setMessage("");
  }

  async function handleConfirmModal(e: React.FormEvent) {
    e.preventDefault();
    if (!modalMode || !targetMonth || !activeDistId) return;
    if (modalMode === "unlock" && modalReason.trim().length < 5) {
      setError("Vui lòng nhập lý do mở khóa (tối thiểu 5 ký tự).");
      return;
    }
    setSubmitting(true);
    setError("");
    setMessage("");
    try {
      const endpoint =
        modalMode === "lock"
          ? `${API_URL}/accounting-periods/lock`
          : `${API_URL}/accounting-periods/unlock`;
      const body =
        modalMode === "lock"
          ? {
              year: targetMonth.year,
              month: targetMonth.month,
              distributor_id: activeDistId,
              company_id: companyId ? Number(companyId) : null,
              note: modalReason.trim() || null,
            }
          : {
              year: targetMonth.year,
              month: targetMonth.month,
              distributor_id: activeDistId,
              company_id: companyId ? Number(companyId) : null,
              unlock_reason: modalReason.trim(),
            };
      const res = await apiFetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = (await res.json().catch(() => ({}))) as { detail?: string };
      if (!res.ok) throw new Error(data.detail ?? "Không thể cập nhật trạng thái kỳ kế toán.");
      setMessage(
        modalMode === "lock"
          ? `Đã KHÓA SỔ kỳ tháng ${String(targetMonth.month).padStart(2, "0")}/${targetMonth.year}.`
          : `Đã MỞ KHÓA kỳ tháng ${String(targetMonth.month).padStart(2, "0")}/${targetMonth.year} (đã ghi AuditLog).`,
      );
      setModalMode(null);
      setTargetMonth(null);
      await loadPeriods();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi xử lý kỳ kế toán.");
    } finally {
      setSubmitting(false);
    }
  }

  const lockedCount = months.filter((m) => m.is_locked).length;

  return (
    <div className="space-y-5">
      <PageHeader
        title="Khóa kỳ kế toán (Period Lock)"
        subtitle={
          effectiveDistributor
            ? `Bảo vệ số liệu đã chốt thuế cho NPP [${effectiveDistributor.code}] ${effectiveDistributor.name}`
            : "Chặn sửa/xóa/tách/gộp đơn hàng, nhập xuất kho và phát hành/hủy HĐĐT trong kỳ đã chốt thuế"
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {isSuperAdmin && effectiveDistributorId === null && (
              <select
                value={selectedDistId}
                onChange={(e) => setSelectedDistId(e.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700"
              >
                {distributors.map((d) => (
                  <option key={d.id} value={String(d.id)}>
                    [{d.code}] {d.name}
                  </option>
                ))}
              </select>
            )}
            <select
              value={companyId}
              onChange={(e) => setCompanyId(e.target.value)}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 max-w-[240px]"
            >
              <option value="">Toàn Nhà phân phối (mọi MST)</option>
              {companies.map((c) => (
                <option key={c.id} value={String(c.id)}>
                  {c.code} · {c.name}
                </option>
              ))}
            </select>
            <select
              value={year}
              onChange={(e) => setYear(Number(e.target.value))}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-800"
            >
              {[currentYear - 1, currentYear, currentYear + 1].map((y) => (
                <option key={y} value={y}>
                  Năm {y}
                </option>
              ))}
            </select>
          </div>
        }
      />

      {error && (
        <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-xs font-medium text-red-700">
          {error}
        </div>
      )}
      {message && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs font-medium text-emerald-700">
          {message}
        </div>
      )}

      {/* Bảng 12 tháng */}
      <div className="rounded-xl border border-slate-200 bg-white shadow-sm overflow-hidden">
        <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50 px-4 py-2.5">
          <div className="flex items-center gap-2 text-xs font-bold uppercase text-slate-700">
            <Calendar size={15} className="text-sky-600" />
            Trạng thái khóa sổ năm {year} ({lockedCount}/12 tháng đã khóa)
          </div>
          <span className="text-[11px] text-slate-500">
            Chỉ Super Admin được mở khóa kỳ đã chốt (bắt buộc ghi lý do vào AuditLog)
          </span>
        </div>

        {loading ? (
          <div className="flex items-center justify-center py-12 text-xs text-slate-500 gap-2">
            <Loader2 size={16} className="animate-spin" />
            Đang tải dữ liệu kỳ kế toán...
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3 p-4">
            {months.map((m) => (
              <div
                key={m.month}
                className={`rounded-lg border p-3 transition-all ${
                  m.is_locked
                    ? "border-red-200 bg-red-50/40"
                    : "border-slate-200 bg-white hover:border-sky-300"
                }`}
              >
                <div className="flex items-center justify-between gap-2 mb-2">
                  <span className="text-sm font-bold text-slate-800">
                    Tháng {String(m.month).padStart(2, "0")}/{m.year}
                  </span>
                  {m.is_locked ? (
                    <Badge variant="danger">Đã khóa sổ</Badge>
                  ) : (
                    <Badge variant="success">Đang mở</Badge>
                  )}
                </div>

                <div className="text-[11px] text-slate-600 space-y-0.5 min-h-[44px]">
                  {m.is_locked ? (
                    <>
                      <p>
                        Khóa bởi: <span className="font-semibold text-slate-800">{m.locked_by || "—"}</span>
                      </p>
                      <p className="text-slate-500">Lúc: {fmtDateTime(m.locked_at)}</p>
                      {m.note && <p className="text-slate-600 italic truncate" title={m.note}>Ghi chú: {m.note}</p>}
                    </>
                  ) : m.unlocked_at ? (
                    <>
                      <p>
                        Mở lại bởi: <span className="font-semibold text-amber-700">{m.unlocked_by || "—"}</span>
                      </p>
                      <p className="text-slate-500 truncate" title={m.unlock_reason || ""}>
                        Lý do: {m.unlock_reason}
                      </p>
                    </>
                  ) : (
                    <p className="text-slate-400">Chưa chốt sổ — cho phép phát sinh & chỉnh sửa chứng từ.</p>
                  )}
                </div>

                <div className="mt-3 pt-2 border-t border-slate-100 flex justify-end">
                  {m.is_locked ? (
                    isSuperAdmin ? (
                      <button
                        type="button"
                        onClick={() => openModal("unlock", m)}
                        className="inline-flex items-center gap-1 rounded bg-amber-600 hover:bg-amber-700 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors"
                      >
                        <Unlock size={12} />
                        Mở khóa (Super Admin)
                      </button>
                    ) : (
                      <span className="inline-flex items-center gap-1 text-[11px] font-medium text-red-700">
                        <Lock size={12} />
                        Đã chốt thuế
                      </span>
                    )
                  ) : (
                    <button
                      type="button"
                      onClick={() => openModal("lock", m)}
                      className="inline-flex items-center gap-1 rounded bg-sky-600 hover:bg-sky-700 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors"
                    >
                      <Lock size={12} />
                      Khóa kỳ này
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Lịch sử khóa / mở khóa */}
      <div className="rounded-xl border border-slate-200 bg-white shadow-sm overflow-hidden">
        <div className="flex items-center gap-2 border-b border-slate-200 bg-slate-50 px-4 py-2.5 text-xs font-bold uppercase text-slate-700">
          <History size={15} className="text-sky-600" />
          Nhật ký Khóa / Mở khóa sổ (AuditLog)
        </div>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left">
            <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
              <tr>
                <th className="px-3 py-2">Thời gian</th>
                <th className="px-3 py-2">Người thực hiện</th>
                <th className="px-3 py-2">Thao tác</th>
                <th className="px-3 py-2">Chi tiết / Lý do</th>
              </tr>
            </thead>
            <tbody>
              {history.length === 0 ? (
                <tr>
                  <td colSpan={4} className="px-3 py-6 text-center text-xs text-slate-400">
                    Chưa có lịch sử khóa/mở khóa kỳ kế toán.
                  </td>
                </tr>
              ) : (
                history.map((h) => (
                  <tr
                    key={h.id}
                    className="border-b border-slate-100 even:bg-amber-50/40 hover:bg-sky-50/50 text-[11px]"
                  >
                    <td className="px-3 py-2 whitespace-nowrap text-slate-600">{fmtDateTime(h.created_at)}</td>
                    <td className="px-3 py-2 font-semibold text-slate-800">{h.actor_username || "—"}</td>
                    <td className="px-3 py-2">
                      {h.action === "lock_period" ? (
                        <Badge variant="danger">Khóa kỳ</Badge>
                      ) : (
                        <Badge variant="warning">Mở khóa</Badge>
                      )}
                    </td>
                    <td className="px-3 py-2 text-slate-700">{h.detail || "—"}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Modal xác nhận Khóa / Mở khóa (Chuẩn CreateOrderForm) */}
      {modalMode && targetMonth && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <form
            onSubmit={handleConfirmModal}
            className="w-full max-w-md border border-slate-400 bg-white shadow-lg"
          >
            <div className="bg-[#14263d] px-3 py-2 text-white flex items-center justify-between">
              <div className="flex items-center gap-2">
                {modalMode === "lock" ? (
                  <ShieldCheck size={17} className="text-red-500" />
                ) : (
                  <AlertTriangle size={17} className="text-red-500" />
                )}
                <span className="text-xs font-bold uppercase tracking-wide text-white">
                  {modalMode === "lock"
                    ? `Khóa kỳ kế toán ${String(targetMonth.month).padStart(2, "0")}/${targetMonth.year}`
                    : `Mở khóa kỳ kế toán ${String(targetMonth.month).padStart(2, "0")}/${targetMonth.year}`}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setModalMode(null)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>

            <div className="border-b border-slate-200 px-3 py-2.5 space-y-2.5">
              <p className="text-xs text-slate-700">
                {modalMode === "lock"
                  ? "Sau khi khóa sổ, hệ thống sẽ chặn mọi thao tác sửa/xóa/tách/gộp đơn hàng, xóa hóa đơn mua vào và phát hành hóa đơn điện tử có ngày chứng từ thuộc tháng này."
                  : "Thao tác mở khóa chỉ dành cho Super Admin và sẽ được ghi nhận vĩnh viễn vào Nhật ký kiểm toán (AuditLog)."}
              </p>
              <div>
                <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                  {modalMode === "lock" ? "Ghi chú chốt sổ (tùy chọn)" : "Lý do mở khóa (bắt buộc) *"}
                </label>
                <textarea
                  rows={3}
                  required={modalMode === "unlock"}
                  placeholder={
                    modalMode === "lock"
                      ? "VD: Đã nộp tờ khai thuế GTGT tháng..."
                      : "VD: Điều chỉnh hóa đơn sai sót theo yêu cầu kế toán trưởng..."
                  }
                  value={modalReason}
                  onChange={(e) => setModalReason(e.target.value)}
                  className={inputCls}
                />
              </div>
            </div>

            <div className="border-t border-slate-300 bg-slate-100 px-3 py-2 flex items-center justify-between gap-3">
              <span className="text-[10px] text-slate-500">
                Kỳ: {String(targetMonth.month).padStart(2, "0")}/{targetMonth.year}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setModalMode(null)}
                  className="rounded bg-red-700 hover:bg-red-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
                >
                  Đóng
                </button>
                <button
                  type="submit"
                  disabled={submitting}
                  className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
                >
                  {submitting ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
                  {modalMode === "lock" ? "Xác nhận Khóa kỳ" : "Xác nhận Mở khóa"}
                </button>
              </div>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}

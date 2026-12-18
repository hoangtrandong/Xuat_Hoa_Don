"use client";

import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  ArrowRightLeft,
  CheckCircle2,
  Loader2,
  Search,
  Store,
  Users,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatVNDFull } from "@/lib/format";

export interface DebtTransferEmployeeOption {
  employee_id: number;
  code: string;
  name: string;
  phone?: string | null;
  position?: string | null;
  current_debt: number;
  debt_limit?: number;
}

export interface DebtTransferStoreOption {
  store_id: number;
  code: string;
  name: string;
  phone?: string | null;
  owner_name?: string | null;
  address?: string | null;
  credit_limit?: number | null;
  current_debt: number;
}

export type TransferDirection = "EMPLOYEE_TO_EMPLOYEE" | "EMPLOYEE_TO_STORE";

interface CreateDebtTransferModalProps {
  open: boolean;
  onClose: () => void;
  employees: DebtTransferEmployeeOption[];
  stores: DebtTransferStoreOption[];
  initialFromEmployeeId?: number | null;
  initialDirection?: TransferDirection;
  onSuccess: (message: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

const ADMIN_ACCOUNTANT_ROLES = new Set([
  "admin",
  "super_admin",
  "npp_admin",
  "manager",
  "accountant",
  "ke_toan",
  "kế toán",
  "quản trị",
]);

export default function CreateDebtTransferModal({
  open,
  onClose,
  employees,
  stores,
  initialFromEmployeeId = null,
  initialDirection = "EMPLOYEE_TO_EMPLOYEE",
  onSuccess,
}: CreateDebtTransferModalProps) {
  const [direction, setDirection] = useState<TransferDirection>(initialDirection);
  const [fromEmpId, setFromEmpId] = useState<number | "">("");
  const [toPartyId, setToPartyId] = useState<number | "">("");
  const [fromSearch, setFromSearch] = useState("");
  const [toSearch, setToSearch] = useState("");
  const [amountRaw, setAmountRaw] = useState("");
  const [reason, setReason] = useState("");
  const [podImageUrl, setPodImageUrl] = useState("");
  const [requireApproval, setRequireApproval] = useState(false);
  const [overrideLimitReason, setOverrideLimitReason] = useState("");

  const [canDirectTransfer, setCanDirectTransfer] = useState(true);
  const [isAdmin, setIsAdmin] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setDirection(initialDirection);
    setFromEmpId(initialFromEmployeeId ?? "");
    setToPartyId("");
    setFromSearch("");
    setToSearch("");
    setAmountRaw("");
    setReason("");
    setPodImageUrl("");
    setOverrideLimitReason("");
    setError("");

    let cancelled = false;
    void (async () => {
      try {
        const res = await apiFetch(`${API_URL}/auth/me`);
        if (!res.ok || cancelled) return;
        const me = (await res.json()) as {
          username?: string;
          is_super_admin?: boolean;
          roles?: Array<{ name?: string } | string>;
        };
        const uname = (me.username || "").trim().toLowerCase();
        const roleNames = (me.roles || []).map((r) =>
          (typeof r === "string" ? r : r?.name || "").trim().toLowerCase()
        );
        const admin =
          uname === "admin" || Boolean(me.is_super_admin) || roleNames.includes("admin");
        const privileged =
          admin || roleNames.some((rn) => ADMIN_ACCOUNTANT_ROLES.has(rn));
        if (!cancelled) {
          setIsAdmin(admin);
          setCanDirectTransfer(privileged);
          setRequireApproval(!privileged);
        }
      } catch {
        // Giữ mặc định; Backend vẫn kiểm tra phân quyền tuyệt đối
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [open, initialDirection, initialFromEmployeeId]);

  const sortedEmployees = useMemo(
    () => [...employees].sort((a, b) => Number(b.current_debt || 0) - Number(a.current_debt || 0)),
    [employees]
  );

  const filteredFromEmployees = useMemo(() => {
    const q = fromSearch.trim().toLowerCase();
    return sortedEmployees.filter((e) => {
      if (!q) return true;
      return (
        (e.code || "").toLowerCase().includes(q) ||
        (e.name || "").toLowerCase().includes(q) ||
        (e.phone || "").toLowerCase().includes(q)
      );
    });
  }, [sortedEmployees, fromSearch]);

  const filteredToEmployees = useMemo(() => {
    const q = toSearch.trim().toLowerCase();
    return sortedEmployees.filter((e) => {
      if (fromEmpId !== "" && e.employee_id === fromEmpId) return false;
      if (!q) return true;
      return (
        (e.code || "").toLowerCase().includes(q) ||
        (e.name || "").toLowerCase().includes(q) ||
        (e.phone || "").toLowerCase().includes(q)
      );
    });
  }, [sortedEmployees, toSearch, fromEmpId]);

  const filteredToStores = useMemo(() => {
    const q = toSearch.trim().toLowerCase();
    return [...stores]
      .filter((st) => {
        if (!q) return true;
        return (
          (st.code || "").toLowerCase().includes(q) ||
          (st.name || "").toLowerCase().includes(q) ||
          (st.owner_name || "").toLowerCase().includes(q) ||
          (st.phone || "").toLowerCase().includes(q) ||
          (st.address || "").toLowerCase().includes(q)
        );
      })
      .sort((a, b) => (a.name || "").localeCompare(b.name || "", "vi"));
  }, [stores, toSearch]);

  const selectedFromEmp = useMemo(
    () => (fromEmpId === "" ? null : employees.find((e) => e.employee_id === fromEmpId) ?? null),
    [employees, fromEmpId]
  );

  const selectedToEmp = useMemo(
    () =>
      direction === "EMPLOYEE_TO_EMPLOYEE" && toPartyId !== ""
        ? employees.find((e) => e.employee_id === toPartyId) ?? null
        : null,
    [direction, employees, toPartyId]
  );

  const selectedToStore = useMemo(
    () =>
      direction === "EMPLOYEE_TO_STORE" && toPartyId !== ""
        ? stores.find((s) => s.store_id === toPartyId) ?? null
        : null,
    [direction, stores, toPartyId]
  );

  if (!open) return null;

  const parsedAmount = Number(amountRaw.replace(/[,\s]/g, "")) || 0;
  const fromBalance = Math.max(0, Number(selectedFromEmp?.current_debt || 0));
  const exceedsFromBalance = selectedFromEmp !== null && parsedAmount > fromBalance + 0.01;

  const recipientCurrentDebt =
    direction === "EMPLOYEE_TO_EMPLOYEE"
      ? Number(selectedToEmp?.current_debt || 0)
      : Number(selectedToStore?.current_debt || 0);
  const recipientLimit =
    direction === "EMPLOYEE_TO_EMPLOYEE"
      ? Number(selectedToEmp?.debt_limit || 0)
      : Number(selectedToStore?.credit_limit || 0);
  const recipientProjectedDebt = recipientCurrentDebt + Math.max(0, parsedAmount);
  const exceedsRecipientLimit =
    toPartyId !== "" &&
    parsedAmount > 0 &&
    recipientLimit > 0 &&
    recipientProjectedDebt > recipientLimit + 0.01;

  const podRequired = !canDirectTransfer && direction === "EMPLOYEE_TO_STORE";

  function handleDirectionChange(next: TransferDirection) {
    setDirection(next);
    setToPartyId("");
    setToSearch("");
    setOverrideLimitReason("");
    setError("");
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError("");

    if (fromEmpId === "") {
      setError("Vui lòng chọn Nhân viên chuyển công nợ.");
      return;
    }
    if (toPartyId === "") {
      setError(
        direction === "EMPLOYEE_TO_EMPLOYEE"
          ? "Vui lòng chọn Nhân viên nhận công nợ."
          : "Vui lòng chọn Khách hàng / Cửa hàng nhận công nợ."
      );
      return;
    }
    if (parsedAmount <= 0) {
      setError("Số tiền chuyển phải lớn hơn 0.");
      return;
    }
    if (exceedsFromBalance) {
      setError(`Số tiền chuyển vượt quá dư nợ hiện tại của bên chuyển (${formatVNDFull(fromBalance)}).`);
      return;
    }
    if (!reason.trim()) {
      setError("Vui lòng nhập lý do chuyển công nợ.");
      return;
    }
    if (podRequired && !podImageUrl.trim()) {
      setError("Chuyển công nợ sang Cửa hàng bắt buộc đính kèm đường dẫn ảnh ký nhận (POD).");
      return;
    }
    if (!requireApproval && exceedsRecipientLimit && (!isAdmin || !overrideLimitReason.trim())) {
      setError(
        isAdmin
          ? "Bên nhận vượt hạn mức công nợ. Vui lòng nhập lý do duyệt vượt hạn mức."
          : "Bên nhận vượt hạn mức công nợ. Vui lòng chọn 'Gửi yêu cầu chờ duyệt' để Admin xem xét."
      );
      return;
    }

    setSubmitting(true);
    try {
      const res = await apiFetch(`${API_URL}/debt-transfers`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          from_party_type: "EMPLOYEE",
          from_party_id: Number(fromEmpId),
          to_party_type: direction === "EMPLOYEE_TO_EMPLOYEE" ? "EMPLOYEE" : "STORE",
          to_party_id: Number(toPartyId),
          amount: parsedAmount,
          reason: reason.trim(),
          pod_image_url: podImageUrl.trim() || null,
          require_approval: canDirectTransfer ? requireApproval : true,
          override_limit_reason:
            !requireApproval && exceedsRecipientLimit && isAdmin
              ? overrideLimitReason.trim() || null
              : null,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || "Không thể tạo phiếu chuyển công nợ.");
      }

      const toLabel =
        direction === "EMPLOYEE_TO_EMPLOYEE"
          ? `${selectedToEmp?.code} - ${selectedToEmp?.name}`
          : `${selectedToStore?.code} - ${selectedToStore?.name}`;
      const statusMsg =
        data.status === "PENDING_APPROVAL"
          ? `Đã gửi yêu cầu chuyển công nợ ${data.code} (${formatVNDFull(parsedAmount)}) sang ${toLabel} chờ duyệt.`
          : `Đã chuyển công nợ ${data.code} (${formatVNDFull(parsedAmount)}) từ ${selectedFromEmp?.code} sang ${toLabel}.`;

      onSuccess(statusMsg);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi khi chuyển công nợ.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-3"
      onClick={onClose}
    >
      <form
        onSubmit={(e) => void handleSubmit(e)}
        onClick={(e) => e.stopPropagation()}
        className="flex max-h-[92vh] w-full max-w-2xl flex-col overflow-hidden border border-slate-400 bg-white shadow-lg"
      >
        {/* Header chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <ArrowRightLeft size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              Tạo Phiếu Chuyển Công Nợ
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

        {/* Body */}
        <div className="flex-1 overflow-y-auto divide-y divide-slate-200">
          {error && (
            <div className="px-3 py-2">
              <div className="flex items-center gap-2 rounded border border-red-300 bg-red-50 px-2.5 py-1.5 text-xs text-red-800">
                <AlertTriangle size={14} className="shrink-0 text-red-600" />
                <span>{error}</span>
              </div>
            </div>
          )}

          {/* Chọn chiều chuyển */}
          <div className="px-3 py-2.5">
            <label className="mb-1 block text-[10px] font-semibold uppercase text-slate-600">
              Chiều chuyển công nợ
            </label>
            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => handleDirectionChange("EMPLOYEE_TO_EMPLOYEE")}
                className={`flex items-center justify-center gap-1.5 rounded border px-3 py-2 text-xs font-semibold transition-colors ${
                  direction === "EMPLOYEE_TO_EMPLOYEE"
                    ? "border-sky-600 bg-sky-50 text-sky-900 ring-1 ring-sky-500"
                    : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                }`}
              >
                <Users size={14} className={direction === "EMPLOYEE_TO_EMPLOYEE" ? "text-sky-600" : "text-slate-400"} />
                <span>Nhân viên</span>
                <ArrowRight size={12} />
                <span>Nhân viên</span>
              </button>
              <button
                type="button"
                onClick={() => handleDirectionChange("EMPLOYEE_TO_STORE")}
                className={`flex items-center justify-center gap-1.5 rounded border px-3 py-2 text-xs font-semibold transition-colors ${
                  direction === "EMPLOYEE_TO_STORE"
                    ? "border-sky-600 bg-sky-50 text-sky-900 ring-1 ring-sky-500"
                    : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                }`}
              >
                <Users size={14} className={direction === "EMPLOYEE_TO_STORE" ? "text-sky-600" : "text-slate-400"} />
                <span>Nhân viên</span>
                <ArrowRight size={12} />
                <Store size={14} className={direction === "EMPLOYEE_TO_STORE" ? "text-sky-600" : "text-slate-400"} />
                <span>Khách hàng / Cửa hàng</span>
              </button>
            </div>
          </div>

          {/* Bên chuyển & Bên nhận */}
          <div className="grid gap-3 px-3 py-2.5 sm:grid-cols-2">
            {/* Bên chuyển (Nhân viên) */}
            <div className="space-y-1.5">
              <label className="block text-[10px] font-semibold uppercase text-slate-600">
                Bên chuyển (Nhân viên) <span className="text-red-600">*</span>
              </label>
              <div className="relative">
                <Search size={12} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  type="text"
                  value={fromSearch}
                  onChange={(e) => setFromSearch(e.target.value)}
                  placeholder="Lọc nhanh mã, tên, SĐT nhân viên..."
                  className={`${inputCls} pl-6`}
                />
              </div>
              <select
                value={fromEmpId}
                onChange={(e) => {
                  const nextId = e.target.value ? Number(e.target.value) : "";
                  setFromEmpId(nextId);
                  if (direction === "EMPLOYEE_TO_EMPLOYEE" && toPartyId === nextId) {
                    setToPartyId("");
                  }
                }}
                className={inputCls}
                required
              >
                <option value="">-- Chọn nhân viên chuyển nợ --</option>
                {filteredFromEmployees.map((emp) => (
                  <option key={emp.employee_id} value={emp.employee_id}>
                    [{emp.code}] {emp.name} — Nợ: {formatVNDFull(emp.current_debt)}
                  </option>
                ))}
              </select>
              {selectedFromEmp && (
                <div className="rounded border border-slate-200 bg-slate-50 px-2 py-1.5 text-[11px]">
                  <div className="flex items-center justify-between">
                    <span className="text-slate-500">Dư nợ hiện tại:</span>
                    <span className="font-bold text-rose-700">
                      {formatVNDFull(selectedFromEmp.current_debt)}
                    </span>
                  </div>
                  {parsedAmount > 0 && (
                    <div className="mt-0.5 flex items-center justify-between border-t border-slate-200 pt-0.5">
                      <span className="text-slate-500">Dự kiến còn lại:</span>
                      <span
                        className={`font-semibold ${
                          exceedsFromBalance ? "text-red-600" : "text-emerald-700"
                        }`}
                      >
                        {formatVNDFull(selectedFromEmp.current_debt - parsedAmount)}
                      </span>
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Bên nhận */}
            <div className="space-y-1.5">
              <label className="block text-[10px] font-semibold uppercase text-slate-600">
                {direction === "EMPLOYEE_TO_EMPLOYEE"
                  ? "Bên nhận (Nhân viên)"
                  : "Bên nhận (Khách hàng / Cửa hàng)"}{" "}
                <span className="text-red-600">*</span>
              </label>
              <div className="relative">
                <Search size={12} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  type="text"
                  value={toSearch}
                  onChange={(e) => setToSearch(e.target.value)}
                  placeholder={
                    direction === "EMPLOYEE_TO_EMPLOYEE"
                      ? "Lọc nhanh mã, tên, SĐT nhân viên..."
                      : "Lọc nhanh mã, tên cửa hàng, chủ CH, SĐT..."
                  }
                  className={`${inputCls} pl-6`}
                />
              </div>
              <select
                value={toPartyId}
                onChange={(e) => setToPartyId(e.target.value ? Number(e.target.value) : "")}
                className={inputCls}
                required
              >
                <option value="">
                  {direction === "EMPLOYEE_TO_EMPLOYEE"
                    ? "-- Chọn nhân viên nhận nợ --"
                    : "-- Chọn khách hàng / cửa hàng nhận nợ --"}
                </option>
                {direction === "EMPLOYEE_TO_EMPLOYEE"
                  ? filteredToEmployees.map((emp) => (
                      <option key={emp.employee_id} value={emp.employee_id}>
                        [{emp.code}] {emp.name} — Nợ: {formatVNDFull(emp.current_debt)}
                      </option>
                    ))
                  : filteredToStores.map((st) => (
                      <option key={st.store_id} value={st.store_id}>
                        [{st.code}] {st.name}
                        {st.owner_name ? ` (${st.owner_name})` : ""} — Nợ: {formatVNDFull(st.current_debt)}
                      </option>
                    ))}
              </select>
              {(selectedToEmp || selectedToStore) && (
                <div className="rounded border border-slate-200 bg-slate-50 px-2 py-1.5 text-[11px]">
                  <div className="flex items-center justify-between">
                    <span className="text-slate-500">Dư nợ hiện tại:</span>
                    <span className="font-semibold text-slate-800">
                      {formatVNDFull(recipientCurrentDebt)}
                    </span>
                  </div>
                  {recipientLimit > 0 && (
                    <div className="flex items-center justify-between">
                      <span className="text-slate-500">Hạn mức công nợ:</span>
                      <span className="font-medium text-slate-600">
                        {formatVNDFull(recipientLimit)}
                      </span>
                    </div>
                  )}
                  {parsedAmount > 0 && (
                    <div className="mt-0.5 flex items-center justify-between border-t border-slate-200 pt-0.5">
                      <span className="text-slate-500">Dự kiến sau chuyển:</span>
                      <span
                        className={`font-bold ${
                          exceedsRecipientLimit ? "text-red-600" : "text-sky-700"
                        }`}
                      >
                        {formatVNDFull(recipientProjectedDebt)}
                      </span>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>

          {/* Số tiền, Lý do & Chứng từ */}
          <div className="space-y-2.5 px-3 py-2.5">
            <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2">
              <div>
                <div className="mb-0.5 flex items-center justify-between">
                  <label className="text-[10px] font-semibold text-slate-600">
                    Số tiền chuyển (VNĐ) <span className="text-red-600">*</span>
                  </label>
                  {selectedFromEmp && fromBalance > 0 && (
                    <button
                      type="button"
                      onClick={() => setAmountRaw(String(Math.round(fromBalance)))}
                      className="text-[10px] font-semibold text-sky-700 hover:underline"
                    >
                      Chuyển hết ({formatVNDFull(fromBalance)})
                    </button>
                  )}
                </div>
                <input
                  type="number"
                  min={1}
                  step="any"
                  value={amountRaw}
                  onChange={(e) => setAmountRaw(e.target.value)}
                  placeholder="Nhập số tiền cần chuyển..."
                  className={inputCls}
                  required
                />
                {exceedsFromBalance && (
                  <p className="mt-0.5 text-[10px] font-medium text-red-600">
                    Vượt dư nợ hiện tại của bên chuyển ({formatVNDFull(fromBalance)}).
                  </p>
                )}
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Link ảnh ký nhận / Chứng từ (POD){" "}
                  {podRequired ? (
                    <span className="text-red-600">*</span>
                  ) : (
                    <span className="font-normal text-slate-400">(tùy chọn)</span>
                  )}
                </label>
                <input
                  type="text"
                  value={podImageUrl}
                  onChange={(e) => setPodImageUrl(e.target.value)}
                  placeholder="https://... (nếu có biên bản / ảnh ký nhận)"
                  className={inputCls}
                  required={podRequired}
                />
              </div>
            </div>

            <div>
              <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                Lý do chuyển công nợ <span className="text-red-600">*</span>
              </label>
              <input
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder={
                  direction === "EMPLOYEE_TO_EMPLOYEE"
                    ? "VD: Bàn giao công nợ tuyến Q7 từ NV A sang NV B..."
                    : "VD: Khách hàng ký công nợ đơn hàng giao ngày 18/12..."
                }
                className={inputCls}
                required
              />
            </div>

            {/* Tùy chọn chế độ ghi sổ / chờ duyệt */}
            <div className="rounded border border-slate-200 bg-slate-50 px-2.5 py-2">
              {canDirectTransfer ? (
                <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-700">
                  <input
                    type="checkbox"
                    checked={requireApproval}
                    onChange={(e) => setRequireApproval(e.target.checked)}
                    className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600 focus:ring-sky-500"
                  />
                  <span>
                    <strong>Gửi yêu cầu chờ duyệt</strong> (không ghi sổ ngay — chuyển sang màn hình Duyệt chuyển công nợ)
                  </span>
                </label>
              ) : (
                <div className="text-[11px] text-amber-800">
                  Tài khoản nhân viên sẽ tạo phiếu ở trạng thái <strong>Chờ Kế toán / Admin duyệt</strong> trước khi ghi sổ cái.
                </div>
              )}
            </div>

            {/* Cảnh báo vượt hạn mức bên nhận */}
            {exceedsRecipientLimit && (
              <div className="rounded border border-amber-300 bg-amber-50 p-2.5 text-xs">
                <div className="flex items-center gap-1.5 font-semibold text-amber-900">
                  <AlertTriangle size={14} className="shrink-0 text-amber-600" />
                  <span>
                    Bên nhận sẽ vượt hạn mức công nợ ({formatVNDFull(recipientProjectedDebt)} &gt;{" "}
                    {formatVNDFull(recipientLimit)})
                  </span>
                </div>
                {!requireApproval && isAdmin ? (
                  <div className="mt-2">
                    <label className="mb-0.5 block text-[10px] font-semibold text-amber-900">
                      Lý do Admin duyệt vượt hạn mức <span className="text-red-600">*</span>
                    </label>
                    <input
                      type="text"
                      value={overrideLimitReason}
                      onChange={(e) => setOverrideLimitReason(e.target.value)}
                      placeholder="VD: Khách VIP đã xác nhận thanh toán cuối tuần..."
                      className={inputCls}
                      required
                    />
                  </div>
                ) : !requireApproval ? (
                  <p className="mt-1 text-[11px] text-amber-800">
                    Chỉ Admin mới được duyệt vượt hạn mức trực tiếp. Vui lòng tick{" "}
                    <strong>Gửi yêu cầu chờ duyệt</strong> để Admin xem xét.
                  </p>
                ) : null}
              </div>
            )}
          </div>
        </div>

        {/* Footer Action Bar chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">
            {requireApproval
              ? "Phiếu sẽ ở trạng thái Chờ duyệt, chưa trừ/cộng sổ cái."
              : "Tự động ghi 2 bút toán đối ứng TRANSFER_OUT (-) và TRANSFER_IN (+)."}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
            >
              Đóng
            </button>
            <button
              type="submit"
              disabled={submitting || exceedsFromBalance || parsedAmount <= 0}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
            >
              {submitting ? (
                <Loader2 size={13} className="animate-spin" />
              ) : (
                <CheckCircle2 size={13} />
              )}
              {requireApproval ? "Gửi yêu cầu duyệt" : "Xác nhận chuyển nợ"}
            </button>
          </div>
        </div>
      </form>
    </div>
  );
}

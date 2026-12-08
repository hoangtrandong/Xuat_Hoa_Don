"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, Loader2, UserCheck, X } from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";

interface EmployeeOption {
  id: number;
  code: string;
  name?: string;
  full_name?: string;
  position?: string;
}

interface BulkAssignDriverModalProps {
  open: boolean;
  deliveryOrderIds: number[];
  onClose: () => void;
  onAssigned: (msg: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function BulkAssignDriverModal({
  open,
  deliveryOrderIds,
  onClose,
  onAssigned,
}: BulkAssignDriverModalProps) {
  const [employees, setEmployees] = useState<EmployeeOption[]>([]);
  const [employeeId, setEmployeeId] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    let active = true;
    setError("");
    (async () => {
      try {
        const res = await apiFetch(`${API_URL}/employees/?status=active&limit=1000`);
        if (active && res.ok) {
          const data = await res.json();
          setEmployees(Array.isArray(data) ? data : data.items || []);
        } else if (active) {
          setError("Không tải được danh sách nhân viên.");
        }
      } catch {
        if (active) setError("Không tải được danh sách nhân viên.");
      }
    })();
    return () => {
      active = false;
    };
  }, [open]);

  if (!open) return null;

  async function handleSubmit() {
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/bulk-assign-employee`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          delivery_order_ids: deliveryOrderIds,
          employee_id: employeeId ? Number(employeeId) : null,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể gán NVGH.");
      const msg = data.employee_name
        ? `Đã gán ${data.updated_count ?? deliveryOrderIds.length} DO cho NVGH ${data.employee_code} - ${data.employee_name}.`
        : `Đã gỡ NVGH khỏi ${data.updated_count ?? deliveryOrderIds.length} DO.`;
      onAssigned(msg);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi gán NVGH.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <div className="flex w-full max-w-md flex-col border border-slate-400 bg-white shadow-lg">
        {/* Header chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <UserCheck size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              Gán Nhân Viên Giao Hàng ({deliveryOrderIds.length} DO)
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
        <div className="space-y-3 px-3 py-3">
          {error && (
            <div className="rounded border border-rose-200 bg-rose-50 px-2.5 py-1.5 text-xs text-rose-700">
              {error}
            </div>
          )}
          <div>
            <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
              Chọn Nhân viên giao hàng (để trống nếu muốn gỡ NVGH)
            </label>
            <select
              value={employeeId}
              onChange={(e) => setEmployeeId(e.target.value)}
              className={inputCls}
            >
              <option value="">-- Gỡ NVGH (Chưa phân công) --</option>
              {employees.map((e) => (
                <option key={e.id} value={e.id}>
                  {e.code} - {e.full_name || e.name}
                  {e.position ? ` (${e.position})` : ""}
                </option>
              ))}
            </select>
          </div>
          <p className="text-[11px] text-slate-500">
            Các DO sau khi gán NVGH vẫn giữ trạng thái <strong>Mới tạo (DRAFT)</strong> để bạn có thể gom thêm đơn khác rồi mới Check tồn kho FEFO &amp; đẩy xuống Thủ kho 1 thể.
          </p>
        </div>

        {/* Footer chuẩn CreateOrderForm */}
        <div className="flex items-center justify-end gap-2 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
          >
            Đóng
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleSubmit()}
            className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:bg-slate-300"
          >
            {busy ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
            Xác nhận Gán NVGH
          </button>
        </div>
      </div>
    </div>
  );
}

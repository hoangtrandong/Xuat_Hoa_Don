"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2, Truck, X } from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber, formatVNDFull } from "@/lib/format";
import type { DeliveryOrderRecord } from "./DeliveryOrderDetailModal";

interface WarehouseOpt {
  id: number;
  code: string;
  name: string;
}

interface EmployeeOpt {
  id: number;
  code: string;
  name: string;
  position: string | null;
  status: string;
}

interface VehicleOpt {
  id: number;
  code: string;
  plate_number: string;
  name: string;
  max_weight_kg: number;
  default_driver_id: number | null;
}

interface DispatchDeliveryOrdersModalProps {
  selectedDOs: DeliveryOrderRecord[];
  onClose: () => void;
  onDispatched: (drCode: string, count: number) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function DispatchDeliveryOrdersModal({
  selectedDOs,
  onClose,
  onDispatched,
}: DispatchDeliveryOrdersModalProps) {
  const [warehouses, setWarehouses] = useState<WarehouseOpt[]>([]);
  const [employees, setEmployees] = useState<EmployeeOpt[]>([]);
  const [vehicles, setVehicles] = useState<VehicleOpt[]>([]);

  const [warehouseId, setWarehouseId] = useState<string>("");
  const [employeeId, setEmployeeId] = useState<string>("");
  const [vehicleId, setVehicleId] = useState<string>("");
  const [driverId, setDriverId] = useState<string>("");
  const [routeCode, setRouteCode] = useState("");
  const [note, setNote] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (selectedDOs.length === 0) return;
    setError("");
    async function loadOptions() {
      try {
        const [whRes, empRes, vehRes] = await Promise.all([
          apiFetch(`${API_URL}/inventory/warehouses`),
          apiFetch(`${API_URL}/employees`),
          apiFetch(`${API_URL}/vehicles`),
        ]);
        if (whRes.ok) {
          const whs: WarehouseOpt[] = await whRes.json();
          setWarehouses(whs);
          if (whs.length > 0) setWarehouseId(String(whs[0].id));
        }
        if (empRes.ok) {
          const emps: EmployeeOpt[] = await empRes.json();
          setEmployees(emps.filter((e) => e.status === "active"));
        }
        if (vehRes.ok) {
          const vehs: VehicleOpt[] = await vehRes.json();
          setVehicles(vehs);
        }
      } catch {
        setError("Không thể tải danh sách Kho / Xe / Nhân viên.");
      }
    }
    void loadOptions();
  }, [selectedDOs.length]);

  if (selectedDOs.length === 0) return null;

  const totalQty = selectedDOs.reduce((s, d) => s + Number(d.total_qty || 0), 0);
  const totalAmount = selectedDOs.reduce((s, d) => s + Number(d.total_amount || 0), 0);
  const totalOrders = selectedDOs.reduce((s, d) => s + Number(d.order_count || d.sources.length || 1), 0);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!warehouseId || !employeeId) {
      setError("Vui lòng chọn Kho xuất và Nhân viên giao hàng (NVGH).");
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/dispatch-to-request`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          delivery_order_ids: selectedDOs.map((d) => d.id),
          warehouse_id: Number(warehouseId),
          employee_id: Number(employeeId),
          vehicle_id: vehicleId ? Number(vehicleId) : undefined,
          driver_id: driverId ? Number(driverId) : undefined,
          route_code: routeCode.trim() || undefined,
          note: note.trim() || undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail ?? "Không thể xếp xe & tạo Phiếu Xuất Kho.");
      }
      onDispatched(data.delivery_request_code, data.assigned_do_count);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi xếp xe.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <form
        onSubmit={handleSubmit}
        className="w-full max-w-2xl border border-slate-400 bg-white shadow-lg"
      >
        {/* Header */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <Truck size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              Xếp Lệnh Giao Hàng lên Xe &amp; Tạo Phiếu Xuất Kho (Không cần Excel)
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
        <div className="space-y-2.5 px-3 py-2.5">
          {error && (
            <div className="flex items-center gap-2 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
              <AlertTriangle size={14} className="shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {/* Summary */}
          <div className="grid grid-cols-3 gap-2 rounded border border-sky-200 bg-sky-50/50 px-3 py-2 text-xs">
            <div>
              <span className="block text-[10px] font-semibold text-slate-500">Số Lệnh (DO) / Đơn con</span>
              <span className="font-bold text-slate-800">
                {selectedDOs.length} DO ({totalOrders} đơn)
              </span>
            </div>
            <div>
              <span className="block text-[10px] font-semibold text-slate-500">Tổng số lượng hàng</span>
              <span className="font-bold text-slate-800">{formatNumber(totalQty)} SP</span>
            </div>
            <div className="text-right">
              <span className="block text-[10px] font-semibold text-slate-500">Tổng công nợ NVGH dự kiến</span>
              <span className="font-bold text-rose-600">{formatVNDFull(totalAmount)}</span>
            </div>
          </div>

          <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2">
            <div>
              <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                Kho xuất hàng *
              </label>
              <select
                required
                value={warehouseId}
                onChange={(e) => setWarehouseId(e.target.value)}
                className={inputCls}
              >
                <option value="">-- Chọn kho --</option>
                {warehouses.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.code} - {w.name}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                Nhân viên giao hàng (NVGH ghi công nợ) *
              </label>
              <select
                required
                value={employeeId}
                onChange={(e) => setEmployeeId(e.target.value)}
                className={inputCls}
              >
                <option value="">-- Chọn NVGH --</option>
                {employees.map((emp) => (
                  <option key={emp.id} value={emp.id}>
                    {emp.code} - {emp.name} {emp.position ? `(${emp.position})` : ""}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                Xe giao hàng (tùy chọn)
              </label>
              <select
                value={vehicleId}
                onChange={(e) => {
                  const vid = e.target.value;
                  setVehicleId(vid);
                  const found = vehicles.find((v) => String(v.id) === vid);
                  if (found?.default_driver_id && !driverId) {
                    setDriverId(String(found.default_driver_id));
                  }
                }}
                className={inputCls}
              >
                <option value="">-- Chưa chọn xe --</option>
                {vehicles.map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.plate_number} - {v.name} (Tải {formatNumber(v.max_weight_kg)} kg)
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                Tài xế (tùy chọn)
              </label>
              <select
                value={driverId}
                onChange={(e) => setDriverId(e.target.value)}
                className={inputCls}
              >
                <option value="">-- Chưa chọn tài xế --</option>
                {employees.map((emp) => (
                  <option key={emp.id} value={emp.id}>
                    {emp.code} - {emp.name}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                Mã tuyến / Khu vực
              </label>
              <input
                type="text"
                value={routeCode}
                onChange={(e) => setRouteCode(e.target.value)}
                placeholder="VD: TUYEN-Q7-SANG"
                className={inputCls}
              />
            </div>

            <div>
              <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                Ghi chú chuyến xe
              </label>
              <input
                type="text"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="VD: Chuyến 1 xuất lúc 7h30..."
                className={inputCls}
              />
            </div>
          </div>

          <div className="max-h-36 overflow-y-auto rounded border border-slate-200">
            <table className="w-full border-collapse text-left">
              <thead className="sticky top-0 bg-slate-100 text-[10px] font-semibold text-slate-600">
                <tr>
                  <th className="px-2 py-1">Mã DO</th>
                  <th className="px-2 py-1">Cửa hàng / KH</th>
                  <th className="px-2 py-1 text-center">Đơn con</th>
                  <th className="px-2 py-1 text-center">SL</th>
                  <th className="px-2 py-1 text-right">Tiền COD</th>
                </tr>
              </thead>
              <tbody>
                {selectedDOs.map((d) => (
                  <tr
                    key={d.id}
                    className="border-b border-slate-100 text-[11px] even:bg-amber-50/40"
                  >
                    <td className="px-2 py-1 font-mono font-bold text-slate-800">{d.code}</td>
                    <td className="px-2 py-1 text-slate-700">
                      {d.store_name || d.customer_name || d.customer_code || "—"}
                    </td>
                    <td className="px-2 py-1 text-center">{d.order_count}</td>
                    <td className="px-2 py-1 text-center font-semibold">
                      {formatNumber(d.total_qty)}
                    </td>
                    <td className="px-2 py-1 text-right font-semibold text-slate-800">
                      {formatVNDFull(d.total_amount)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">
            Hệ thống sẽ tự động sinh Phiếu Xuất Kho (FEFO) và chuyển các DO sang <strong>Đã xếp xe</strong>.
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
              disabled={submitting || !warehouseId || !employeeId}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
            >
              {submitting ? (
                <Loader2 size={13} className="animate-spin" />
              ) : (
                <CheckCircle2 size={13} />
              )}
              Chốt chuyến &amp; Tạo Phiếu Xuất Kho
            </button>
          </div>
        </div>
      </form>
    </div>
  );
}

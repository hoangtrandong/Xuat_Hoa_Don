"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, Loader2, PackagePlus, Plus, Trash2, X } from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber } from "@/lib/format";

interface EmployeeOption {
  id: number;
  code: string;
  name?: string;
  full_name?: string;
}

interface ProductOption {
  id: number;
  sku: string;
  name: string;
  base_price?: number;
}

interface LineRow {
  product_id: number;
  sku: string;
  name: string;
  quantity: number;
  unit_price: number;
}

interface CreatePositiveAdvanceDOModalProps {
  open: boolean;
  onClose: () => void;
  onCreated: (msg: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function CreatePositiveAdvanceDOModal({
  open,
  onClose,
  onCreated,
}: CreatePositiveAdvanceDOModalProps) {
  const [employees, setEmployees] = useState<EmployeeOption[]>([]);
  const [products, setProducts] = useState<ProductOption[]>([]);
  const [employeeId, setEmployeeId] = useState<string>("");
  const [customerName, setCustomerName] = useState("");
  const [customerAddress, setCustomerAddress] = useState("");
  const [plannedDate, setPlannedDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [note, setNote] = useState("");
  const [autoApprove, setAutoApprove] = useState(false);

  const [selectedProductId, setSelectedProductId] = useState<string>("");
  const [addQty, setAddQty] = useState<number>(1);
  const [lines, setLines] = useState<LineRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    let active = true;
    (async () => {
      try {
        const [empRes, prodRes] = await Promise.all([
          apiFetch(`${API_URL}/employees?limit=300`),
          apiFetch(`${API_URL}/products?limit=500`),
        ]);
        if (!active) return;
        if (empRes.ok) {
          const data = await empRes.json();
          setEmployees(Array.isArray(data) ? data : data.items || []);
        }
        if (prodRes.ok) {
          const data = await prodRes.json();
          setProducts(Array.isArray(data) ? data : data.items || []);
        }
      } catch {
        // ignore load errors
      }
    })();
    return () => {
      active = false;
    };
  }, [open]);

  if (!open) return null;

  function handleAddLine() {
    const pid = Number(selectedProductId);
    const prod = products.find((p) => p.id === pid);
    if (!prod || addQty <= 0) return;
    setLines((prev) => {
      const idx = prev.findIndex((r) => r.product_id === pid);
      if (idx >= 0) {
        const next = [...prev];
        next[idx] = { ...next[idx], quantity: next[idx].quantity + addQty };
        return next;
      }
      return [
        ...prev,
        {
          product_id: prod.id,
          sku: prod.sku,
          name: prod.name,
          quantity: addQty,
          unit_price: Number(prod.base_price || 0),
        },
      ];
    });
    setSelectedProductId("");
    setAddQty(1);
  }

  async function handleSubmit() {
    if (!employeeId) {
      setError("Vui lòng chọn Nhân viên bán hàng chịu trách nhiệm Dương kho.");
      return;
    }
    if (lines.length === 0) {
      setError("Vui lòng thêm ít nhất 1 sản phẩm cần xuất Dương kho.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/positive-advance`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          employee_id: Number(employeeId),
          customer_name: customerName.trim() || undefined,
          customer_address: customerAddress.trim() || undefined,
          planned_date: plannedDate || undefined,
          note: note.trim() || undefined,
          auto_approve: autoApprove,
          items: lines.map((l) => ({
            product_id: l.product_id,
            quantity: l.quantity,
            unit_price: l.unit_price,
          })),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể tạo lệnh Xuất Dương kho.");
      setLines([]);
      setNote("");
      onCreated(`Đã tạo Lệnh Xuất Dương kho ${data.code || ""}.`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi tạo lệnh Xuất Dương kho.");
    } finally {
      setBusy(false);
    }
  }

  const totalQty = lines.reduce((s, r) => s + r.quantity, 0);
  const totalAmount = lines.reduce((s, r) => s + r.quantity * r.unit_price, 0);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <div className="flex max-h-[90vh] w-full max-w-4xl flex-col border border-slate-400 bg-white shadow-lg">
        {/* Header chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <PackagePlus size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              Tạo Lệnh Xuất Dương Kho (Xuất trước — Bù đơn sau)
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
        <div className="flex-1 overflow-y-auto">
          {error && (
            <div className="border-b border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-700">
              {error}
            </div>
          )}

          <div className="border-b border-slate-200 px-3 py-2.5">
            <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Nhân viên bán hàng *
                </label>
                <select
                  value={employeeId}
                  onChange={(e) => setEmployeeId(e.target.value)}
                  className={inputCls}
                >
                  <option value="">-- Chọn NVBH --</option>
                  {employees.map((e) => (
                    <option key={e.id} value={e.id}>
                      {e.code} - {e.full_name || e.name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Cửa hàng / Điểm giao
                </label>
                <input
                  type="text"
                  value={customerName}
                  onChange={(e) => setCustomerName(e.target.value)}
                  placeholder="Tên cửa hàng nhận hàng..."
                  className={inputCls}
                />
              </div>
              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Ngày dự kiến giao
                </label>
                <input
                  type="date"
                  value={plannedDate}
                  onChange={(e) => setPlannedDate(e.target.value)}
                  className={inputCls}
                />
              </div>
              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Ghi chú / Lý do Dương kho
                </label>
                <input
                  type="text"
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder="VD: Khách lấy thêm, sẽ lên đơn bù..."
                  className={inputCls}
                />
              </div>
            </div>
            <div className="mt-2 grid gap-x-3 gap-y-2 sm:grid-cols-2">
              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Địa chỉ giao hàng
                </label>
                <input
                  type="text"
                  value={customerAddress}
                  onChange={(e) => setCustomerAddress(e.target.value)}
                  placeholder="Địa chỉ điểm giao (tùy chọn)..."
                  className={inputCls}
                />
              </div>
              <div className="flex items-end pb-1">
                <label className="flex cursor-pointer items-center gap-2 text-xs font-semibold text-slate-700">
                  <input
                    type="checkbox"
                    checked={autoApprove}
                    onChange={(e) => setAutoApprove(e.target.checked)}
                    className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600 focus:ring-sky-500"
                  />
                  <span>Duyệt ngay (chỉ áp dụng với tài khoản Admin)</span>
                </label>
              </div>
            </div>
          </div>

          <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold uppercase text-sky-800">
            Danh sách sản phẩm xuất Dương kho
          </div>

          <div className="border-b border-slate-200 px-3 py-2.5">
            <div className="flex flex-wrap items-end gap-2">
              <div className="min-w-[260px] flex-1">
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Chọn sản phẩm
                </label>
                <select
                  value={selectedProductId}
                  onChange={(e) => setSelectedProductId(e.target.value)}
                  className={inputCls}
                >
                  <option value="">-- Chọn sản phẩm --</option>
                  {products.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.sku} - {p.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="w-24">
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Số lượng
                </label>
                <input
                  type="number"
                  min={1}
                  value={addQty}
                  onChange={(e) => setAddQty(Math.max(1, Number(e.target.value) || 1))}
                  className={inputCls}
                />
              </div>
              <button
                type="button"
                onClick={handleAddLine}
                className="inline-flex items-center gap-1 rounded bg-sky-600 px-3 py-1 text-xs font-semibold text-white hover:bg-sky-700"
              >
                <Plus size={13} />
                Thêm dòng
              </button>
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left">
              <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                <tr>
                  <th className="px-2 py-1.5">Mã SP</th>
                  <th className="px-2 py-1.5">Tên sản phẩm</th>
                  <th className="px-2 py-1.5 text-center">Số lượng</th>
                  <th className="px-2 py-1.5 text-right">Đơn giá</th>
                  <th className="px-2 py-1.5 text-right">Thành tiền</th>
                  <th className="px-2 py-1.5 text-center">Xóa</th>
                </tr>
              </thead>
              <tbody>
                {lines.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="px-3 py-6 text-center text-xs text-slate-400">
                      Chưa có sản phẩm nào được chọn.
                    </td>
                  </tr>
                ) : (
                  lines.map((row) => (
                    <tr
                      key={row.product_id}
                      className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                    >
                      <td className="px-2 py-1.5 font-mono font-semibold text-slate-700">
                        {row.sku}
                      </td>
                      <td className="px-2 py-1.5 text-slate-800">{row.name}</td>
                      <td className="px-2 py-1.5 text-center font-semibold">
                        <input
                          type="number"
                          min={1}
                          value={row.quantity}
                          onChange={(e) => {
                            const v = Math.max(1, Number(e.target.value) || 1);
                            setLines((prev) =>
                              prev.map((r) =>
                                r.product_id === row.product_id ? { ...r, quantity: v } : r
                              )
                            );
                          }}
                          className="w-16 rounded border border-slate-300 px-1 py-0.5 text-center text-xs font-bold"
                        />
                      </td>
                      <td className="px-2 py-1.5 text-right font-medium text-slate-700">
                        {formatNumber(row.unit_price)}
                      </td>
                      <td className="px-2 py-1.5 text-right font-medium text-slate-800">
                        {formatNumber(row.quantity * row.unit_price)}
                      </td>
                      <td className="px-2 py-1.5 text-center">
                        <button
                          type="button"
                          onClick={() =>
                            setLines((prev) => prev.filter((r) => r.product_id !== row.product_id))
                          }
                          className="rounded p-1 text-rose-600 hover:bg-rose-50"
                        >
                          <Trash2 size={13} />
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
              <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600">
                <tr>
                  <td colSpan={2} className="px-2 py-1.5 uppercase">
                    Tổng cộng xuất Dương kho
                  </td>
                  <td className="px-2 py-1.5 text-center font-bold text-slate-900">
                    {formatNumber(totalQty)}
                  </td>
                  <td />
                  <td className="px-2 py-1.5 text-right font-bold text-rose-700">
                    {formatNumber(totalAmount)}
                  </td>
                  <td />
                </tr>
              </tfoot>
            </table>
          </div>
        </div>

        {/* Footer chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">
            * Lệnh Xuất Dương kho cần được Admin duyệt trước khi đẩy xuống Thủ kho xuất hàng.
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
              type="button"
              disabled={busy || lines.length === 0 || !employeeId}
              onClick={() => void handleSubmit()}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
            >
              {busy ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
              Tạo Lệnh Xuất Dương kho
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

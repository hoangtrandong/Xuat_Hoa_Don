"use client";

import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowDownCircle,
  ArrowUpCircle,
  CheckCircle2,
  Loader2,
  RotateCcw,
  Scale,
  Search,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber, formatVNDFull } from "@/lib/format";

export type FullOrderVarianceMode = "RETURN_POSITIVE" | "RETURN_NEGATIVE";

export interface VarianceOrderItemOption {
  productCode: string;
  productName: string;
  quantity: number;
  promoQuantity: number;
  netAmount: number;
  snapshotId?: number;
  remainingQuantity?: number;
  remainingPromoQuantity?: number;
}

export interface VarianceOrderOption {
  orderNumber: string;
  originalOrderNumber?: string;
  orderDate: string;
  daysOpen?: number;
  customerCode: string;
  customerName: string;
  customerAddress?: string;
  status: string;
  varianceMode?: string;
  isVarianceOrder: boolean;
  isAlreadySplit?: boolean;
  isAlreadyReturned?: boolean;
  performedBy?: string;
  totalQty?: number;
  totalAmount?: number;
  items: VarianceOrderItemOption[];
}

interface EmployeeOpt {
  id: number;
  code: string;
  name?: string;
  full_name?: string;
  position?: string | null;
}

interface FullOrderVarianceModalProps {
  open: boolean;
  orders: VarianceOrderOption[];
  initialOrderNumber?: string;
  initialMode?: FullOrderVarianceMode;
  lockOrderSelection?: boolean;
  onClose: () => void;
  onSuccess: (message: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function FullOrderVarianceModal({
  open,
  orders,
  initialOrderNumber,
  initialMode = "RETURN_POSITIVE",
  lockOrderSelection = false,
  onClose,
  onSuccess,
}: FullOrderVarianceModalProps) {
  const [mode, setMode] = useState<FullOrderVarianceMode>(initialMode);
  const [orderSearch, setOrderSearch] = useState("");
  const [selectedOrderNumber, setSelectedOrderNumber] = useState<string>(initialOrderNumber || "");
  const [employees, setEmployees] = useState<EmployeeOpt[]>([]);
  const [selectedStaffCode, setSelectedStaffCode] = useState<string>("");
  const [customerCode, setCustomerCode] = useState("");
  const [customerName, setCustomerName] = useState("");
  const [customerAddress, setCustomerAddress] = useState("");
  const [codCollectedOnSource, setCodCollectedOnSource] = useState(true);
  const [excludeFromEinvoice, setExcludeFromEinvoice] = useState(true);
  const [note, setNote] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [openNegativeOrders, setOpenNegativeOrders] = useState<VarianceOrderOption[]>([]);
  const [recentVariances, setRecentVariances] = useState<VarianceOrderOption[]>([]);
  const [showReversalList, setShowReversalList] = useState(false);
  const [customerOptions, setCustomerOptions] = useState<
    { code: string; name: string; address: string }[]
  >([]);
  const [partialInputs, setPartialInputs] = useState<Record<number, { q: string; p: string }>>({});
  const [canReverse, setCanReverse] = useState(false);
  const [reversingOrderNum, setReversingOrderNum] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setMode(initialMode);
    setSelectedOrderNumber(initialOrderNumber || "");
    setOrderSearch("");
    setCodCollectedOnSource(true);
    setExcludeFromEinvoice(true);
    setError("");
    setNote("");
    let active = true;
    (async () => {
      try {
        const [empRes, openVarRes, custRes] = await Promise.all([
          apiFetch(`${API_URL}/employees/?limit=1000`),
          apiFetch(`${API_URL}/sync/vinamilk-orders/open-negative-variance`),
          apiFetch(`${API_URL}/customers/?limit=2000`),
        ]);
        if (active && custRes.ok) {
          const rows = (await custRes.json()) as Array<Record<string, unknown>>;
          setCustomerOptions(
            (Array.isArray(rows) ? rows : [])
              .filter((r) => r.status !== "inactive")
              .map((r) => ({
                code: String(r.code ?? ""),
                name: String(r.name ?? ""),
                address: String(r.address ?? ""),
              })),
          );
        }
        if (active && empRes.ok) {
          const data = await empRes.json();
          const list: EmployeeOpt[] = Array.isArray(data) ? data : data.items || [];
          setEmployees(list);
        }
        if (active && openVarRes.ok) {
          const vData = (await openVarRes.json()) as {
            open_negative_orders?: VarianceOrderOption[];
            recent_variances?: VarianceOrderOption[];
            can_reverse?: boolean;
          };
          setCanReverse(Boolean(vData.can_reverse));
          setOpenNegativeOrders(Array.isArray(vData.open_negative_orders) ? vData.open_negative_orders : []);
          setRecentVariances(Array.isArray(vData.recent_variances) ? vData.recent_variances : []);
        }
      } catch {
        // Non-blocking
      }
    })();
    return () => {
      active = false;
    };
  }, [open, initialMode, initialOrderNumber]);

  const negativeBySku = useMemo(() => {
    const map = new Map<string, { code: string; name: string; qty: number; amount: number; orders: Set<string> }>();
    for (const o of openNegativeOrders) {
      for (const it of o.items || []) {
        const q =
          it.remainingQuantity !== undefined
            ? -((it.remainingQuantity || 0) + (it.remainingPromoQuantity || 0))
            : (it.quantity || 0) + (it.promoQuantity || 0);
        if (q >= -1e-6) continue;
        const key = it.productCode || it.productName;
        const cur = map.get(key) || { code: it.productCode, name: it.productName, qty: 0, amount: 0, orders: new Set<string>() };
        cur.qty += q;
        const origUnits = Math.abs((it.quantity || 0) + (it.promoQuantity || 0));
        cur.amount += origUnits > 0 ? ((it.netAmount || 0) * Math.abs(q)) / origUnits : it.netAmount || 0;
        cur.orders.add(o.orderNumber);
        map.set(key, cur);
      }
    }
    return Array.from(map.values()).sort((a, b) => a.qty - b.qty);
  }, [openNegativeOrders]);

  const mergedOrders = useMemo(() => {
    const map = new Map<string, VarianceOrderOption>();
    for (const o of openNegativeOrders) {
      map.set(o.orderNumber, o);
    }
    for (const o of orders) {
      if (!map.has(o.orderNumber)) {
        map.set(o.orderNumber, o);
      }
    }
    return Array.from(map.values());
  }, [orders, openNegativeOrders]);

  const eligibleOrders = useMemo(() => {
    const q = orderSearch.trim().toLowerCase();
    const list = mergedOrders.filter((o) => {
      if (mode === "RETURN_POSITIVE") {
        if (o.isVarianceOrder || o.isAlreadySplit) return false;
      } else {
        if (o.isAlreadyReturned) return false;
        if (o.isVarianceOrder) {
          const totalVar = o.items.reduce((s, it) => s + Number(it.quantity || 0) + Number(it.promoQuantity || 0), 0);
          if (totalVar >= -1e-6) return false;
        }
      }
      if (!q) return true;
      return (
        o.orderNumber.toLowerCase().includes(q) ||
        o.customerCode.toLowerCase().includes(q) ||
        o.customerName.toLowerCase().includes(q) ||
        (o.performedBy || "").toLowerCase().includes(q)
      );
    });
    if (mode === "RETURN_NEGATIVE") {
      // Ưu tiên hiển thị Đơn Âm_Dương đang âm (treo lâu nhất lên đầu)
      list.sort((a, b) => {
        const diffVar = Number(b.isVarianceOrder) - Number(a.isVarianceOrder);
        if (diffVar !== 0) return diffVar;
        return Number(b.daysOpen || 0) - Number(a.daysOpen || 0);
      });
    }
    return list;
  }, [mergedOrders, mode, orderSearch]);

  const selectedOrder = useMemo(() => {
    if (!selectedOrderNumber) return null;
    return mergedOrders.find((o) => o.orderNumber === selectedOrderNumber) || null;
  }, [mergedOrders, selectedOrderNumber]);

  useEffect(() => {
    if (!selectedOrder) {
      setCustomerCode("");
      setCustomerName("");
      setCustomerAddress("");
      return;
    }
    if (!selectedOrder.isVarianceOrder) {
      setCustomerCode(selectedOrder.customerCode || "");
      setCustomerName(selectedOrder.customerName || "");
      setCustomerAddress(selectedOrder.customerAddress || "");
    } else {
      setCustomerCode("");
      setCustomerName("");
      setCustomerAddress("");
    }
    // Tự động chọn NVBH nếu đơn có thông tin performedBy khớp mã nhân viên
    if (selectedOrder.performedBy && employees.length > 0) {
      const pb = selectedOrder.performedBy.toLowerCase();
      const matched = employees.find(
        (e) => pb.includes(e.code.toLowerCase()) || pb.includes((e.full_name || e.name || "").toLowerCase())
      );
      if (matched) setSelectedStaffCode(matched.code);
    }
  }, [selectedOrder, employees]);

  const isPartialReturn = Boolean(
    selectedOrder?.isVarianceOrder &&
      mode === "RETURN_NEGATIVE" &&
      selectedOrder.items.some((it) => it.snapshotId !== undefined && it.remainingQuantity !== undefined),
  );

  useEffect(() => {
    setPartialInputs({});
  }, [selectedOrderNumber, mode, open]);

  const previewRows = useMemo(() => {
    if (!selectedOrder) return [];
    const sign = mode === "RETURN_POSITIVE" ? -1 : 1;
    const partialMode = isPartialReturn;
    return selectedOrder.items
      .map((it) => {
        const hasRemaining = partialMode && it.remainingQuantity !== undefined && it.snapshotId !== undefined;
        const origQ = selectedOrder.isVarianceOrder
          ? it.quantity < 0
            ? Math.abs(it.quantity)
            : 0
          : Math.abs(it.quantity);
        const origP = selectedOrder.isVarianceOrder
          ? it.promoQuantity < 0
            ? Math.abs(it.promoQuantity)
            : 0
          : Math.abs(it.promoQuantity);
        const baseQ = hasRemaining ? it.remainingQuantity || 0 : origQ;
        const baseP = hasRemaining ? it.remainingPromoQuantity || 0 : origP;
        let takeQ = baseQ;
        let takeP = baseP;
        if (hasRemaining) {
          const inp = partialInputs[it.snapshotId as number];
          if (inp) {
            takeQ = Math.min(baseQ, Math.max(0, Number(inp.q) || 0));
            takeP = Math.min(baseP, Math.max(0, Number(inp.p) || 0));
          }
        }
        const origUnits = origQ + origP;
        const baseNet = origUnits > 0 ? (Math.abs(it.netAmount) * (takeQ + takeP)) / origUnits : Math.abs(it.netAmount);
        return {
          ...it,
          baseQ,
          baseP,
          takeQ,
          takeP,
          hasRemaining,
          varianceQty: sign * (takeQ + takeP),
          varianceNet: sign * baseNet,
        };
      })
      .filter((r) => r.baseQ > 0 || r.baseP > 0);
  }, [selectedOrder, mode, isPartialReturn, partialInputs]);

  const totalVarianceQty = useMemo(
    () => previewRows.reduce((s, r) => s + r.varianceQty, 0),
    [previewRows]
  );
  const totalVarianceNet = useMemo(
    () => previewRows.reduce((s, r) => s + r.varianceNet, 0),
    [previewRows]
  );

  if (!open) return null;

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedOrder) {
      setError("Vui lòng chọn đơn hàng để xử lý Trả Âm / Dương kho nguyên đơn.");
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      const empObj = employees.find((emp) => emp.code === selectedStaffCode);
      const res = await apiFetch(`${API_URL}/sync/vinamilk-orders/full-order-variance`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source_order_number: selectedOrder.orderNumber,
          mode,
          lines: isPartialReturn
            ? previewRows
                .filter((r) => r.hasRemaining && r.takeQ + r.takeP > 0)
                .map((r) => ({
                  snapshot_id: r.snapshotId as number,
                  quantity: r.takeQ,
                  promo_quantity: r.takeP,
                }))
            : undefined,
          staff_code: empObj?.code || undefined,
          staff_name: empObj ? empObj.full_name || empObj.name || undefined : undefined,
          customer_code: mode === "RETURN_NEGATIVE" ? customerCode.trim() || undefined : undefined,
          customer_name: mode === "RETURN_NEGATIVE" ? customerName.trim() || undefined : undefined,
          customer_address: mode === "RETURN_NEGATIVE" ? customerAddress.trim() || undefined : undefined,
          cod_collected_on_source: mode === "RETURN_NEGATIVE" ? codCollectedOnSource : true,
          exclude_from_einvoice: excludeFromEinvoice,
          note: note.trim() || undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail ?? "Không thể thực hiện Trả Âm / Dương kho nguyên đơn.");
      }
      const msg =
        mode === "RETURN_POSITIVE"
          ? `Đã Trả Dương kho nguyên đơn ${data.source_order_number} -> tạo Đơn Âm_Dương ${data.variance_order_number} (Không xuất kho, đã hủy DO nháp nếu có).`
          : `Đã Trả Âm kho nguyên đơn ${data.source_order_number} -> tạo DO xuất bù ${data.delivery_order_number} & cấn trừ Sổ Âm_Dương ${data.variance_order_number}.`;
      onSuccess(msg);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi xử lý Trả Âm / Dương kho nguyên đơn.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleReverseVariance(varOrderNum: string) {
    if (
      !window.confirm(
        `Xác nhận HỦY / ĐẢO phiếu Âm–Dương ${varOrderNum}?\nPhiếu và DO nháp liên quan (nếu chưa xuất kho) sẽ bị xóa, trả đơn gốc về trạng thái ban đầu.`
      )
    ) {
      return;
    }
    setReversingOrderNum(varOrderNum);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/sync/vinamilk-orders/reverse-variance`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ variance_order_number: varOrderNum }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail ?? "Không thể hủy/đảo phiếu Âm–Dương.");
      }
      onSuccess(data.message || `Đã hủy/đảo thành công phiếu ${varOrderNum}.`);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi hủy/đảo phiếu Âm–Dương.");
    } finally {
      setReversingOrderNum(null);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <form
        onSubmit={handleSubmit}
        className="flex max-h-[92vh] w-full max-w-4xl flex-col border border-slate-400 bg-white shadow-lg"
      >
        {/* Header chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <Scale size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              Trả Âm / Dương Kho Nguyên Đơn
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
            <div className="mx-3 mt-2.5 flex items-center gap-2 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
              <AlertTriangle size={14} className="shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {/* Section 1: Chọn loại xử lý */}
          <div className="border-b border-slate-200 px-3 py-2.5">
            <label className="mb-1 block text-[10px] font-semibold uppercase text-slate-600">
              1. Chọn nghiệp vụ xử lý nguyên đơn
            </label>
            <div className="grid gap-2 sm:grid-cols-2">
              <button
                type="button"
                disabled={lockOrderSelection && initialMode !== "RETURN_POSITIVE"}
                onClick={() => {
                  setMode("RETURN_POSITIVE");
                  if (!lockOrderSelection) setSelectedOrderNumber("");
                  setError("");
                }}
                className={`flex items-start gap-2 rounded border px-3 py-2 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                  mode === "RETURN_POSITIVE"
                    ? "border-rose-500 bg-rose-50/70 ring-1 ring-rose-500 dark:border-rose-500/80 dark:bg-rose-950/40"
                    : "border-slate-300 bg-white hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900/60 dark:hover:bg-slate-800/70"
                }`}
              >
                <ArrowDownCircle
                  size={16}
                  className={`mt-0.5 shrink-0 ${mode === "RETURN_POSITIVE" ? "text-rose-600" : "text-slate-400"}`}
                />
                <div>
                  <div className="text-xs font-bold text-slate-800">
                    Trả Dương kho nguyên đơn (-SL)
                  </div>
                  <div className="text-[10px] text-slate-600">
                    Không xuất kho (hủy DO nháp). Đẩy 100% nguyên đơn vào Sổ Âm_Dương với dấu âm để cấn trừ hàng đã xuất Dương trước đó (hoặc treo Âm kho).
                  </div>
                </div>
              </button>

              <button
                type="button"
                disabled={lockOrderSelection && initialMode !== "RETURN_NEGATIVE"}
                onClick={() => {
                  setMode("RETURN_NEGATIVE");
                  if (!lockOrderSelection) setSelectedOrderNumber("");
                  setError("");
                }}
                className={`flex items-start gap-2 rounded border px-3 py-2 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                  mode === "RETURN_NEGATIVE"
                    ? "border-emerald-600 bg-emerald-50/70 ring-1 ring-emerald-600 dark:border-emerald-500/80 dark:bg-emerald-950/40"
                    : "border-slate-300 bg-white hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900/60 dark:hover:bg-slate-800/70"
                }`}
              >
                <ArrowUpCircle
                  size={16}
                  className={`mt-0.5 shrink-0 ${mode === "RETURN_NEGATIVE" ? "text-emerald-600" : "text-slate-400"}`}
                />
                <div>
                  <div className="text-xs font-bold text-slate-800">
                    Trả Âm kho nguyên đơn (+SL)
                  </div>
                  <div className="text-[10px] text-slate-600">
                    Xuất kho giao bù 100% nguyên đơn (tự động tạo DO xuất kho cho thủ kho) và ghi đối ứng +SL vào Sổ Âm_Dương NVBH.
                  </div>
                </div>
              </button>
            </div>
          </div>

          {/* Section 2: Thông tin đơn nguồn & NVBH */}
          <div className="border-b border-slate-200 px-3 py-2.5">
            <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
              {!lockOrderSelection ? (
                <>
                  <div>
                    <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                      Tìm nhanh đơn hàng
                    </label>
                    <div className="relative">
                      <Search size={12} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                      <input
                        type="text"
                        value={orderSearch}
                        onChange={(e) => setOrderSearch(e.target.value)}
                        placeholder="Mã đơn, Mã KH, Tên KH..."
                        className={`${inputCls} pl-6`}
                      />
                    </div>
                  </div>
                  <div className="sm:col-span-2">
                    <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                      Chọn đơn hàng nguyên đơn * ({eligibleOrders.length} đơn khả dụng)
                    </label>
                    <select
                      required
                      value={selectedOrderNumber}
                      onChange={(e) => setSelectedOrderNumber(e.target.value)}
                      className={inputCls}
                    >
                      <option value="">-- Chọn đơn hàng --</option>
                      {eligibleOrders.map((o) => (
                        <option key={o.orderNumber} value={o.orderNumber}>
                          {o.isVarianceOrder ? "[Đơn Âm_Dương] " : ""}
                          {o.orderNumber} · {o.customerCode} - {o.customerName} ({o.orderDate})
                        </option>
                      ))}
                    </select>
                  </div>
                </>
              ) : (
                <div className="sm:col-span-2 xl:col-span-3">
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Đơn hàng đang xử lý
                  </label>
                  <input
                    type="text"
                    disabled
                    value={
                      selectedOrder
                        ? `${selectedOrder.orderNumber} · ${selectedOrder.customerName} (${selectedOrder.orderDate})`
                        : selectedOrderNumber
                    }
                    className={inputCls}
                  />
                </div>
              )}

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  NVBH ghi nhận Sổ Âm_Dương
                </label>
                <select
                  value={selectedStaffCode}
                  onChange={(e) => setSelectedStaffCode(e.target.value)}
                  className={inputCls}
                >
                  <option value="">-- Theo NV mặc định --</option>
                  {employees.map((emp) => (
                    <option key={emp.id} value={emp.code}>
                      {emp.code} - {emp.full_name || emp.name}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {mode === "RETURN_NEGATIVE" && (
              <div className="mt-2 grid gap-x-3 gap-y-2 sm:grid-cols-4">
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Mã KH nhận hàng trả bù
                  </label>
                  <input
                    type="text"
                    list="variance-customer-options"
                    value={customerCode}
                    onChange={(e) => {
                      const v = e.target.value;
                      setCustomerCode(v);
                      const match = customerOptions.find(
                        (c) => c.code.toLowerCase() === v.trim().toLowerCase(),
                      );
                      if (match) {
                        setCustomerName(match.name);
                        setCustomerAddress(match.address);
                      }
                    }}
                    placeholder="Chọn / gõ mã KH (trống = theo đơn gốc)"
                    className={inputCls}
                  />
                  <datalist id="variance-customer-options">
                    {customerOptions.map((c) => (
                      <option key={c.code} value={c.code}>
                        {c.name}
                      </option>
                    ))}
                  </datalist>
                </div>
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Tên KH nhận hàng trả bù
                  </label>
                  <input
                    type="text"
                    value={customerName}
                    onChange={(e) => setCustomerName(e.target.value)}
                    placeholder="Mặc định theo đơn gốc"
                    className={inputCls}
                  />
                </div>
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Trạng thái thu tiền (COD)
                  </label>
                  <select
                    value={codCollectedOnSource ? "PAID" : "COLLECT"}
                    onChange={(e) => setCodCollectedOnSource(e.target.value === "PAID")}
                    className={inputCls}
                  >
                    <option value="PAID">Đã thu tiền ở đơn gốc (COD = 0đ)</option>
                    <option value="COLLECT">Chưa thu tiền (Thu hộ khi giao bù)</option>
                  </select>
                </div>
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Ghi chú
                  </label>
                  <input
                    type="text"
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    placeholder="VD: Trả âm kho đợt trước..."
                    className={inputCls}
                  />
                </div>
              </div>
            )}

            {mode === "RETURN_POSITIVE" && (
              <div className="mt-2 space-y-2">
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Ghi chú
                  </label>
                  <input
                    type="text"
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    placeholder="VD: Đơn trả dương kho đã giao trước ngày..."
                    className={inputCls}
                  />
                </div>
                <label className="flex items-start gap-2 rounded border border-sky-200 bg-sky-50/60 px-2.5 py-1.5 text-[11px] text-slate-700 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={excludeFromEinvoice}
                    onChange={(e) => setExcludeFromEinvoice(e.target.checked)}
                    className="mt-0.5 h-3.5 w-3.5 rounded border-slate-300 text-sky-600"
                  />
                  <span>
                    <b>Không xuất HĐĐT cho đơn DMS đánh bù này</b> (Chuẩn NĐ 123: chống xuất trùng vì hàng đã xuất HĐĐT lúc giao trước bằng đơn 002-Dương Số hoặc đơn con sau tách. Bỏ tick nếu trước đó chưa xuất HĐĐT).
                  </span>
                </label>
              </div>
            )}

            {mode === "RETURN_NEGATIVE" && (
              <label className="mt-2 flex items-start gap-2 rounded border border-emerald-200 bg-emerald-50/60 px-2.5 py-1.5 text-[11px] text-slate-700 cursor-pointer">
                <input
                  type="checkbox"
                  checked={excludeFromEinvoice}
                  onChange={(e) => setExcludeFromEinvoice(e.target.checked)}
                  className="mt-0.5 h-3.5 w-3.5 rounded border-slate-300 text-emerald-600"
                />
                <span>
                  <b>Không xuất trùng HĐĐT cho đơn giao bù TRA-...</b> (mặc định khi đơn gốc đã xuất đủ HĐĐT. Bỏ tick nếu đơn gốc / đơn tách trước đó chưa xuất HĐĐT cho phần hàng giao bù này).
                </span>
              </label>
            )}
          </div>

          {/* Section 3: Bảng chi tiết sản phẩm */}
          <div>
            <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold uppercase text-sky-800">
              Chi tiết sản phẩm nguyên đơn ({previewRows.length} dòng)
            </div>
            <div className="max-h-60 overflow-x-auto overflow-y-auto">
              <table className="w-full border-collapse text-left">
                <thead className="sticky top-0 bg-slate-100 text-[10px] font-semibold text-slate-600">
                  <tr>
                    <th className="px-2.5 py-1.5">Mã SP</th>
                    <th className="px-2.5 py-1.5">Tên sản phẩm</th>
                    <th className="px-2.5 py-1.5 text-center">SL bán</th>
                    <th className="px-2.5 py-1.5 text-center">SL KM</th>
                    {isPartialReturn && <th className="px-2.5 py-1.5 text-center">Trả đợt này (bán / KM)</th>}
                    <th className="px-2.5 py-1.5 text-center">Ghi Sổ Âm_Dương</th>
                    <th className="px-2.5 py-1.5 text-right">Thực thu Âm_Dương</th>
                  </tr>
                </thead>
                <tbody>
                  {previewRows.length === 0 ? (
                    <tr>
                      <td colSpan={isPartialReturn ? 7 : 6} className="px-3 py-6 text-center text-xs text-slate-400">
                        Chọn đơn hàng phía trên để xem chi tiết sản phẩm.
                      </td>
                    </tr>
                  ) : (
                    previewRows.map((r, idx) => (
                      <tr
                        key={`${r.productCode}-${idx}`}
                        className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                      >
                        <td className="px-2.5 py-1.5 font-mono font-semibold text-slate-700">
                          {r.productCode}
                        </td>
                        <td className="px-2.5 py-1.5 text-slate-800">{r.productName}</td>
                        <td className="px-2.5 py-1.5 text-center font-semibold">
                          {formatNumber(r.baseQ)}
                        </td>
                        <td className="px-2.5 py-1.5 text-center font-semibold text-slate-600">
                          {r.baseP > 0 ? formatNumber(r.baseP) : "—"}
                        </td>
                        {isPartialReturn && (
                          <td className="px-2.5 py-1.5">
                            {r.hasRemaining ? (
                              <div className="flex items-center justify-center gap-1">
                                <input
                                  type="number"
                                  min={0}
                                  max={r.baseQ}
                                  step="any"
                                  value={partialInputs[r.snapshotId as number]?.q ?? String(r.baseQ)}
                                  onChange={(e) =>
                                    setPartialInputs((prev) => ({
                                      ...prev,
                                      [r.snapshotId as number]: {
                                        q: e.target.value,
                                        p: prev[r.snapshotId as number]?.p ?? String(r.baseP),
                                      },
                                    }))
                                  }
                                  className="w-16 rounded border border-slate-300 px-1 py-0.5 text-center text-xs"
                                />
                                <input
                                  type="number"
                                  min={0}
                                  max={r.baseP}
                                  step="any"
                                  value={partialInputs[r.snapshotId as number]?.p ?? String(r.baseP)}
                                  onChange={(e) =>
                                    setPartialInputs((prev) => ({
                                      ...prev,
                                      [r.snapshotId as number]: {
                                        q: prev[r.snapshotId as number]?.q ?? String(r.baseQ),
                                        p: e.target.value,
                                      },
                                    }))
                                  }
                                  className="w-16 rounded border border-emerald-200 px-1 py-0.5 text-center text-xs"
                                />
                              </div>
                            ) : (
                              "—"
                            )}
                          </td>
                        )}
                        <td
                          className={`px-2.5 py-1.5 text-center font-mono font-bold ${
                            r.varianceQty < 0 ? "text-rose-600" : "text-emerald-700"
                          }`}
                        >
                          {r.varianceQty > 0 ? `+${formatNumber(r.varianceQty)}` : formatNumber(r.varianceQty)}
                        </td>
                        <td
                          className={`px-2.5 py-1.5 text-right font-medium ${
                            r.varianceNet < 0 ? "text-rose-600" : "text-emerald-700"
                          }`}
                        >
                          {r.varianceNet > 0 ? "+" : ""}
                          {formatVNDFull(r.varianceNet)}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
                {previewRows.length > 0 && (
                  <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <td colSpan={4} className="px-2.5 py-1.5 text-right uppercase">
                        Tổng cộng ghi Sổ Âm_Dương:
                      </td>
                      <td
                        className={`px-2.5 py-1.5 text-center font-mono text-xs font-bold ${
                          totalVarianceQty < 0 ? "text-rose-700" : "text-emerald-700"
                        }`}
                      >
                        {totalVarianceQty > 0 ? `+${formatNumber(totalVarianceQty)}` : formatNumber(totalVarianceQty)}
                      </td>
                      <td
                        className={`px-2.5 py-1.5 text-right text-xs font-bold ${
                          totalVarianceNet < 0 ? "text-rose-700" : "text-emerald-700"
                        }`}
                      >
                        {totalVarianceNet > 0 ? "+" : ""}
                        {formatVNDFull(totalVarianceNet)}
                      </td>
                    </tr>
                  </tfoot>
                )}
              </table>
            </div>
          </div>
          {negativeBySku.length > 0 && (
            <div className="border-t border-slate-200 px-3 py-2">
              <div className="mb-1 text-[11px] font-bold uppercase text-rose-700">
                Âm kho đang treo theo mã sản phẩm ({negativeBySku.length} mã)
              </div>
              <div className="max-h-40 overflow-auto rounded border border-slate-200">
                <table className="w-full border-collapse text-left text-[11px]">
                  <thead className="sticky top-0 bg-slate-100 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <th className="px-2 py-1">Mã SP</th>
                      <th className="px-2 py-1">Tên SP</th>
                      <th className="px-2 py-1 text-center">Số đơn</th>
                      <th className="px-2 py-1 text-center">Tổng SL âm</th>
                      <th className="px-2 py-1 text-right">Thành tiền</th>
                    </tr>
                  </thead>
                  <tbody>
                    {negativeBySku.map((r) => (
                      <tr key={r.code || r.name} className="border-b border-slate-100 even:bg-amber-50/40">
                        <td className="px-2 py-1 font-mono font-semibold text-slate-800">{r.code}</td>
                        <td className="px-2 py-1 text-slate-700">{r.name}</td>
                        <td className="px-2 py-1 text-center">{r.orders.size}</td>
                        <td className="px-2 py-1 text-center font-mono font-bold text-rose-600">{formatNumber(r.qty)}</td>
                        <td className="px-2 py-1 text-right font-medium text-slate-700">{formatVNDFull(r.amount)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
          {/* Khu vực Hủy / Đảo phiếu Âm-Dương gần đây */}
          {recentVariances.length > 0 && (
            <div className="border-t border-slate-200 px-3 py-2">
              <button
                type="button"
                onClick={() => setShowReversalList((v) => !v)}
                className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-amber-700 hover:text-amber-900"
              >
                <RotateCcw size={12} />
                {showReversalList ? "Ẩn" : "Xem"} danh sách phiếu Âm–Dương gần đây để Hủy / Đảo ({recentVariances.length})
              </button>
              {showReversalList && (
                <div className="mt-2 max-h-44 overflow-y-auto rounded border border-slate-200">
                  <table className="w-full border-collapse text-left text-[11px]">
                    <thead className="sticky top-0 bg-slate-100 text-[10px] font-semibold text-slate-600">
                      <tr>
                        <th className="px-2 py-1">Mã phiếu</th>
                        <th className="px-2 py-1">Đơn gốc</th>
                        <th className="px-2 py-1">Ngày</th>
                        <th className="px-2 py-1">NVBH</th>
                        <th className="px-2 py-1 text-center">Tổng SL</th>
                        <th className="px-2 py-1 text-right">Thao tác</th>
                      </tr>
                    </thead>
                    <tbody>
                      {recentVariances.map((rv) => (
                        <tr key={rv.orderNumber} className="border-b border-slate-100 even:bg-amber-50/40">
                          <td className="px-2 py-1 font-mono font-semibold text-slate-800">{rv.orderNumber}</td>
                          <td className="px-2 py-1 font-mono text-slate-600">{rv.originalOrderNumber || "—"}</td>
                          <td className="px-2 py-1 text-slate-600">{rv.orderDate}</td>
                          <td className="px-2 py-1 text-slate-700 truncate max-w-[140px]">{rv.performedBy || "—"}</td>
                          <td
                            className={`px-2 py-1 text-center font-mono font-bold ${
                              (rv.totalQty || 0) < 0 ? "text-rose-600" : "text-emerald-700"
                            }`}
                          >
                            {(rv.totalQty || 0) > 0 ? `+${formatNumber(rv.totalQty || 0)}` : formatNumber(rv.totalQty || 0)}
                          </td>
                          <td className="px-2 py-1 text-right">
                            {canReverse && (
                            <button
                              type="button"
                              disabled={reversingOrderNum === rv.orderNumber}
                              onClick={() => void handleReverseVariance(rv.orderNumber)}
                              className="inline-flex items-center gap-1 rounded bg-red-700 hover:bg-red-800 px-2 py-0.5 text-[10px] font-semibold text-white disabled:opacity-50"
                            >
                              {reversingOrderNum === rv.orderNumber ? (
                                <Loader2 size={10} className="animate-spin" />
                              ) : (
                                <RotateCcw size={10} />
                              )}
                              Hủy phiếu
                            </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Footer chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">
            {mode === "RETURN_POSITIVE"
              ? "Không xuất kho (hủy DO nháp), không xuất HĐĐT lại. Ghi -SL vào Sổ Âm–Dương."
              : "Tự động tạo DO xuất bù (được xuất HĐĐT đúng ngày giao thực tế theo NĐ 123) và ghi +SL cấn trừ Sổ Âm–Dương."}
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
              disabled={submitting || !selectedOrder || previewRows.length === 0}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300 dark:disabled:bg-slate-700 dark:disabled:text-slate-400"
            >
              {submitting ? (
                <Loader2 size={13} className="animate-spin" />
              ) : (
                <CheckCircle2 size={13} />
              )}
              {mode === "RETURN_POSITIVE"
                ? "Xác nhận Trả Dương kho nguyên đơn"
                : "Xác nhận Trả Âm kho nguyên đơn"}
            </button>
          </div>
        </div>
      </form>
    </div>
  );
}

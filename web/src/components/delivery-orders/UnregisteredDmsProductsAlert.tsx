"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Loader2,
  PackagePlus,
  RefreshCw,
  Truck,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber, formatVNDFull } from "@/lib/format";

export interface UnregisteredDmsProductItem {
  product_code: string;
  product_name: string;
  supplier: string | null;
  unit: string | null;
  unit_price: number;
  order_count: number;
  total_qty: number;
  order_numbers: string[];
  latest_order_date: string | null;
}

interface UnregisteredDmsProductsAlertProps {
  days?: number;
  refreshKey?: number;
  onChanged?: () => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

const UNIT_OPTIONS = [
  { value: "HOP", label: "Hộp (HOP)" },
  { value: "VI", label: "Vỉ (VI)" },
  { value: "LON", label: "Lon (LON)" },
  { value: "CHAI", label: "Chai (CHAI)" },
  { value: "GOI", label: "Gói (GOI)" },
  { value: "BICH", label: "Bịch (BICH)" },
  { value: "LOC", label: "Lốc (LOC)" },
  { value: "THUNG", label: "Thùng (THUNG)" },
  { value: "CAI", label: "Cái (CAI)" },
  { value: "TUI", label: "Túi (TUI)" },
];

function guessUnitCode(raw: string | null | undefined): string {
  const upper = (raw || "").trim().toUpperCase();
  if (!upper) return "HOP";
  if (upper.includes("VỈ") || upper === "VI") return "VI";
  if (upper.includes("LON")) return "LON";
  if (upper.includes("CHAI")) return "CHAI";
  if (upper.includes("GÓI") || upper === "GOI") return "GOI";
  if (upper.includes("BỊCH") || upper === "BICH") return "BICH";
  if (upper.includes("LỐC") || upper === "LOC") return "LOC";
  if (upper.includes("THÙNG") || upper === "THUNG") return "THUNG";
  if (upper.includes("TÚI") || upper === "TUI") return "TUI";
  if (upper.includes("CÁI") || upper === "CAI") return "CAI";
  return "HOP";
}

function formatIsoDateVN(isoDate: string | null | undefined): string {
  if (!isoDate) return "—";
  const parts = isoDate.slice(0, 10).split("-");
  if (parts.length !== 3) return isoDate;
  return `${parts[2]}/${parts[1]}/${parts[0]}`;
}

export default function UnregisteredDmsProductsAlert({
  days = 14,
  refreshKey = 0,
  onChanged,
}: UnregisteredDmsProductsAlertProps) {
  const [items, setItems] = useState<UnregisteredDmsProductItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [openModal, setOpenModal] = useState(false);

  // Form đăng ký inline cho 1 mã SP đang chọn
  const [activeItem, setActiveItem] = useState<UnregisteredDmsProductItem | null>(null);
  const [formName, setFormName] = useState("");
  const [formSupplier, setFormSupplier] = useState("");
  const [formUnit, setFormUnit] = useState("HOP");
  const [formBpc, setFormBpc] = useState("1");
  const [formUnitPrice, setFormUnitPrice] = useState("0");
  const [saving, setSaving] = useState(false);

  // Các đơn hàng liên quan đến mã SP vừa đăng ký xong (để cho tạo DO bù 1 click)
  const [unlockedOrders, setUnlockedOrders] = useState<string[]>([]);
  const [creatingDos, setCreatingDos] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [successMsg, setSuccessMsg] = useState("");

  const fetchItems = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiFetch(
        `${API_URL}/delivery-orders/unregistered-products?days=${days}`,
        { cache: "no-store" }
      );
      if (res.ok) {
        const data = (await res.json()) as UnregisteredDmsProductItem[];
        setItems(Array.isArray(data) ? data : []);
      }
    } catch {
      // Im lặng để không làm gián đoạn màn hình chính
    } finally {
      setLoading(false);
    }
  }, [days]);

  useEffect(() => {
    void fetchItems();
  }, [fetchItems, refreshKey]);

  const affectedOrderCount = useMemo(() => {
    const s = new Set<string>();
    for (const it of items) {
      for (const ord of it.order_numbers || []) {
        s.add(ord);
      }
    }
    return s.size;
  }, [items]);

  function startRegister(it: UnregisteredDmsProductItem) {
    setActiveItem(it);
    setFormName(it.product_name || it.product_code);
    setFormSupplier(it.supplier || "");
    setFormUnit(guessUnitCode(it.unit));
    setFormBpc("1");
    setFormUnitPrice(String(it.unit_price || 0));
    setErrorMsg("");
    setSuccessMsg("");
  }

  async function handleSaveProduct(e: React.FormEvent) {
    e.preventDefault();
    if (!activeItem) return;
    const cleanName = formName.trim();
    const bpcNum = Math.max(1, parseInt(formBpc, 10) || 1);
    const priceNum = Math.max(0, parseFloat(formUnitPrice) || 0);
    if (!cleanName) {
      setErrorMsg("Vui lòng nhập Tên sản phẩm DMS.");
      return;
    }

    setSaving(true);
    setErrorMsg("");
    setSuccessMsg("");
    try {
      const res = await apiFetch(`${API_URL}/product-groups/distributor-products`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          distributor_sku: activeItem.product_code,
          distributor_product_name: cleanName,
          supplier: formSupplier.trim(),
          unit: formUnit.trim().toUpperCase() || "HOP",
          boxes_per_carton: bpcNum,
          unit_price: priceNum,
          conversion_num: 1,
          conversion_den: 1,
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || "Không thể đăng ký mã sản phẩm DMS.");
      }

      const newlyUnlocked = activeItem.order_numbers || [];
      setUnlockedOrders((prev) => Array.from(new Set([...prev, ...newlyUnlocked])));
      setSuccessMsg(
        `Đã đăng ký mã SP DMS "${activeItem.product_code}" (quy cách ${bpcNum}).`
      );
      setActiveItem(null);
      await fetchItems();
      onChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Đăng ký thất bại.");
    } finally {
      setSaving(false);
    }
  }

  async function handleCreateUnlockedDos() {
    if (unlockedOrders.length === 0) return;
    setCreatingDos(true);
    setErrorMsg("");
    setSuccessMsg("");
    let createdCount = 0;
    const failedOrders: string[] = [];

    for (const orderNumber of unlockedOrders) {
      try {
        const res = await apiFetch(`${API_URL}/delivery-orders/from-orders`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            order_numbers: [orderNumber],
            auto_merge_by_store: false,
            note: "Tạo DO sau khi đăng ký mã SP DMS mới",
          }),
        });
        if (res.ok) {
          createdCount += 1;
        } else {
          const err = await res.json().catch(() => ({}));
          failedOrders.push(`${orderNumber}: ${err.detail || "Lỗi tạo DO"}`);
        }
      } catch {
        failedOrders.push(`${orderNumber}: Lỗi kết nối`);
      }
    }

    setCreatingDos(false);
    if (createdCount > 0) {
      setSuccessMsg(`Đã tạo thành công ${createdCount} Lệnh Giao Hàng (DO).`);
      onChanged?.();
    }
    if (failedOrders.length > 0) {
      setErrorMsg(
        `Còn ${failedOrders.length} đơn chưa tạo được (có thể còn mã SP khác chưa đăng ký): ${failedOrders
          .slice(0, 3)
          .join(" | ")}`
      );
    } else {
      setUnlockedOrders([]);
    }
    await fetchItems();
  }

  if (items.length === 0 && !openModal) {
    return null;
  }

  return (
    <>
      {items.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900 shadow-sm">
          <div className="flex items-center gap-2">
            <AlertTriangle size={16} className="shrink-0 text-amber-600" />
            <span>
              <strong>Phát hiện {items.length} mã sản phẩm DMS mới chưa đăng ký</strong>{" "}
              (đang giữ <strong>{affectedOrderCount}</strong> đơn hàng trong {days} ngày gần nhất chưa tạo được Lệnh Giao Hàng DO).
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                setErrorMsg("");
                setSuccessMsg("");
                setOpenModal(true);
              }}
              className="inline-flex items-center gap-1.5 rounded bg-amber-600 px-2.5 py-1 text-xs font-semibold text-white transition-colors hover:bg-amber-700"
            >
              <PackagePlus size={13} />
              Xem &amp; Đăng ký ({items.length})
            </button>
          </div>
        </div>
      )}

      {openModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-3">
          <div className="flex max-h-[90vh] w-full max-w-5xl flex-col overflow-hidden border border-slate-400 bg-white shadow-lg">
            {/* Header chuẩn CreateOrderForm */}
            <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <AlertTriangle size={17} className="text-red-500" />
                <h2 className="text-xs font-bold uppercase tracking-wide text-white">
                  Sản phẩm DMS mới chưa đăng ký ({items.length})
                </h2>
              </div>
              <button
                type="button"
                onClick={() => {
                  setOpenModal(false);
                  setActiveItem(null);
                }}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>

            {/* Body */}
            <div className="flex-1 overflow-y-auto">
              {(errorMsg || successMsg) && (
                <div className="border-b border-slate-200 px-3 py-2 space-y-1.5">
                  {errorMsg && (
                    <div className="rounded border border-rose-300 bg-rose-50 px-2.5 py-1.5 text-[11px] font-medium text-rose-700">
                      {errorMsg}
                    </div>
                  )}
                  {successMsg && (
                    <div className="rounded border border-emerald-300 bg-emerald-50 px-2.5 py-1.5 text-[11px] font-medium text-emerald-800">
                      {successMsg}
                    </div>
                  )}
                </div>
              )}

              {/* Form đăng ký nhanh inline khi chọn 1 mã SP */}
              {activeItem && (
                <form
                  onSubmit={(e) => void handleSaveProduct(e)}
                  className="border-b border-slate-300 bg-sky-50/40"
                >
                  <div className="border-b border-sky-100 bg-sky-50/80 px-3 py-1.5 flex items-center justify-between">
                    <span className="text-[11px] font-bold uppercase text-sky-800">
                      Đăng ký Sản phẩm DMS mới: {activeItem.product_code}
                    </span>
                    <button
                      type="button"
                      onClick={() => setActiveItem(null)}
                      className="text-[11px] font-semibold text-slate-500 hover:text-slate-700"
                    >
                      Hủy nhập
                    </button>
                  </div>
                  <div className="grid gap-x-3 gap-y-2 px-3 py-2.5 sm:grid-cols-2 xl:grid-cols-4">
                    <div>
                      <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                        Mã SP DMS
                      </label>
                      <input
                        type="text"
                        value={activeItem.product_code}
                        disabled
                        className={inputCls}
                      />
                    </div>
                    <div className="sm:col-span-2 xl:col-span-2">
                      <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                        Tên sản phẩm DMS <span className="text-red-600">*</span>
                      </label>
                      <input
                        type="text"
                        value={formName}
                        onChange={(e) => setFormName(e.target.value)}
                        className={inputCls}
                        required
                      />
                    </div>
                    <div>
                      <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                        Nhà cung cấp
                      </label>
                      <input
                        type="text"
                        value={formSupplier}
                        onChange={(e) => setFormSupplier(e.target.value)}
                        placeholder="VD: VINAMILK, GAUDO..."
                        className={inputCls}
                      />
                    </div>
                    <div>
                      <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                        Đơn vị tính lẻ
                      </label>
                      <select
                        value={formUnit}
                        onChange={(e) => setFormUnit(e.target.value)}
                        className={inputCls}
                      >
                        {UNIT_OPTIONS.map((u) => (
                          <option key={u.value} value={u.value}>
                            {u.label}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                        Quy cách (SL / Thùng) <span className="text-red-600">*</span>
                      </label>
                      <input
                        type="number"
                        min={1}
                        step={1}
                        value={formBpc}
                        onChange={(e) => setFormBpc(e.target.value)}
                        className={inputCls}
                        required
                      />
                    </div>
                    <div>
                      <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                        Đơn giá lẻ tham khảo
                      </label>
                      <input
                        type="number"
                        min={0}
                        step="any"
                        value={formUnitPrice}
                        onChange={(e) => setFormUnitPrice(e.target.value)}
                        className={inputCls}
                      />
                    </div>
                    <div className="flex items-end">
                      <button
                        type="submit"
                        disabled={saving}
                        className="inline-flex w-full items-center justify-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
                      >
                        {saving ? (
                          <Loader2 size={13} className="animate-spin" />
                        ) : (
                          <CheckCircle2 size={13} />
                        )}
                        Lưu đăng ký SP DMS
                      </button>
                    </div>
                  </div>
                </form>
              )}

              {/* Danh sách SP chưa đăng ký */}
              <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-2 flex items-center justify-between">
                <span className="text-[11px] font-bold uppercase text-sky-800">
                  Danh sách mã SP phát sinh từ đơn hàng ({days} ngày gần nhất)
                </span>
                <button
                  type="button"
                  onClick={() => void fetchItems()}
                  disabled={loading}
                  className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-0.5 text-[10px] font-semibold text-slate-700 hover:bg-slate-50"
                >
                  <RefreshCw size={11} className={loading ? "animate-spin" : ""} />
                  Tải lại
                </button>
              </div>

              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left">
                  <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <th className="border-b border-slate-200 px-2.5 py-2">Mã SP DMS</th>
                      <th className="border-b border-slate-200 px-2.5 py-2">Tên SP (từ đơn)</th>
                      <th className="border-b border-slate-200 px-2.5 py-2">Nguồn / NCC</th>
                      <th className="border-b border-slate-200 px-2.5 py-2 text-center">ĐVT</th>
                      <th className="border-b border-slate-200 px-2.5 py-2 text-right">Đơn giá</th>
                      <th className="border-b border-slate-200 px-2.5 py-2 text-center">Số đơn</th>
                      <th className="border-b border-slate-200 px-2.5 py-2 text-center">Tổng SL</th>
                      <th className="border-b border-slate-200 px-2.5 py-2 text-center">Ngày mới nhất</th>
                      <th className="border-b border-slate-200 px-2.5 py-2 text-center">Thao tác</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.length === 0 ? (
                      <tr>
                        <td
                          colSpan={9}
                          className="px-3 py-6 text-center text-xs text-slate-500"
                        >
                          Tất cả mã sản phẩm DMS trong {days} ngày gần nhất đã được đăng ký.
                        </td>
                      </tr>
                    ) : (
                      items.map((it) => (
                        <tr
                          key={it.product_code}
                          className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                        >
                          <td className="px-2.5 py-1.5 font-mono font-bold text-slate-800">
                            {it.product_code}
                          </td>
                          <td className="px-2.5 py-1.5 text-slate-700">
                            <div className="font-medium">{it.product_name}</div>
                            <div className="text-[10px] text-slate-500">
                              Đơn: {it.order_numbers.slice(0, 4).join(", ")}
                              {it.order_numbers.length > 4
                                ? ` (+${it.order_numbers.length - 4})`
                                : ""}
                            </div>
                          </td>
                          <td className="px-2.5 py-1.5 text-slate-600">
                            {it.supplier || "—"}
                          </td>
                          <td className="px-2.5 py-1.5 text-center text-slate-600">
                            {it.unit || "—"}
                          </td>
                          <td className="px-2.5 py-1.5 text-right font-medium text-slate-700">
                            {formatVNDFull(it.unit_price)}
                          </td>
                          <td className="px-2.5 py-1.5 text-center font-semibold text-amber-700">
                            {it.order_count}
                          </td>
                          <td className="px-2.5 py-1.5 text-center font-semibold text-slate-700">
                            {formatNumber(it.total_qty)}
                          </td>
                          <td className="px-2.5 py-1.5 text-center text-slate-600">
                            {formatIsoDateVN(it.latest_order_date)}
                          </td>
                          <td className="px-2.5 py-1.5 text-center">
                            <button
                              type="button"
                              onClick={() => startRegister(it)}
                              className="inline-flex items-center gap-1 rounded bg-sky-600 px-2 py-1 text-[10px] font-semibold text-white hover:bg-sky-700"
                            >
                              <PackagePlus size={12} />
                              Đăng ký
                            </button>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>

            {/* Footer chuẩn CreateOrderForm */}
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
              <p className="text-[10px] text-slate-500">
                Dữ liệu đơn hàng vẫn được lưu đầy đủ. Sau khi đăng ký mã SP DMS, bạn có thể bấm Tạo DO ngay bên phải.
              </p>
              <div className="flex items-center gap-2">
                {unlockedOrders.length > 0 && (
                  <button
                    type="button"
                    disabled={creatingDos}
                    onClick={() => void handleCreateUnlockedDos()}
                    className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
                  >
                    {creatingDos ? (
                      <Loader2 size={13} className="animate-spin" />
                    ) : (
                      <Truck size={13} />
                    )}
                    Tạo DO ngay ({unlockedOrders.length} đơn)
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => {
                    setOpenModal(false);
                    setActiveItem(null);
                  }}
                  className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
                >
                  Đóng
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, Loader2, Repeat, Trash2, X } from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";

export interface OrderLineTarget {
  lineId: number;
  productCode: string;
  productName: string;
  distributorCode: string;
  currentPrice: number;
  currentAmount: number;
  quantity: number;
}

interface ProductOption {
  product_code: string;
  product_name: string;
  unit: string;
  supplier: string;
  unit_price: number | null;
  price_list_name: string | null;
}

interface Props {
  orderNumber: string;
  line: OrderLineTarget | null;
  onClose: () => void;
  onDone: (message: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";
const labelCls = "text-[10px] font-semibold text-slate-600 block mb-0.5";

export default function ReplaceOrderLineProductModal({ orderNumber, line, onClose, onDone }: Props) {
  return (
    <ReplaceOrderLineProductModalContent
      key={line?.lineId ?? "closed"}
      orderNumber={orderNumber}
      line={line}
      onClose={onClose}
      onDone={onDone}
    />
  );
}

function ReplaceOrderLineProductModalContent({ orderNumber, line, onClose, onDone }: Props) {
  const [search, setSearch] = useState("");
  const [options, setOptions] = useState<ProductOption[]>([]);
  const [selected, setSelected] = useState<ProductOption | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState<"" | "replace" | "delete">("");
  const [error, setError] = useState("");

  useEffect(() => {
    if (!line) return;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const params = new URLSearchParams({ limit: "30" });
        if (line.distributorCode) params.set("distributor_code", line.distributorCode);
        params.set("order_number", orderNumber);
        params.set("line_id", String(line.lineId));
        if (search.trim()) params.set("search", search.trim());
        const res = await apiFetch(`${API_URL}/sync/vinamilk-orders/product-options?${params}`, {
          signal: controller.signal,
        });
        const data = (await res.json()) as { products?: ProductOption[] };
        if (!res.ok) throw new Error("Không thể tải danh sách sản phẩm thay thế.");
        if (!controller.signal.aborted) {
          setOptions(data.products ?? []);
          setError("");
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          setError(error instanceof Error ? error.message : "Không thể tải danh sách sản phẩm thay thế.");
        }
      }
    }, 250);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [line, orderNumber, search]);

  if (!line) return null;
  const base = `${API_URL}/sync/vinamilk-orders/${encodeURIComponent(orderNumber)}/lines/${line.lineId}`;

  async function submit(kind: "replace" | "delete") {
    if (!line) return;
    if (kind === "delete" && !window.confirm(`Xóa sản phẩm ${line.productCode} khỏi đơn ${orderNumber}?`)) return;
    if (kind === "replace") {
      if (!selected || selected.unit_price === null) return;
      const newAmount = line.currentPrice > 0
        ? line.currentAmount * selected.unit_price / line.currentPrice
        : line.quantity * selected.unit_price;
      if (!window.confirm(
        `Thay ${line.productCode} bằng ${selected.product_code}?\n` +
        `Giá: ${line.currentPrice.toLocaleString("vi-VN")} → ${selected.unit_price.toLocaleString("vi-VN")}\n` +
        `Tổng dòng ước tính: ${line.currentAmount.toLocaleString("vi-VN")} → ${newAmount.toLocaleString("vi-VN")}\n` +
        `Bảng giá: ${selected.price_list_name || "—"}`
      )) return;
    }
    setBusy(kind);
    setError("");
    try {
      const res = await apiFetch(
        kind === "replace" ? `${base}/product` : `${base}?${new URLSearchParams({ reason })}`,
        kind === "replace"
          ? {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                new_product_code: selected?.product_code,
                expected_unit_price: selected?.unit_price,
                reason: reason || null,
              }),
            }
          : { method: "DELETE" }
      );
      const data = (await res.json().catch(() => ({}))) as { detail?: string };
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Không thể cập nhật dòng sản phẩm.");
      onDone(
        kind === "replace"
          ? `Đã thay ${line.productCode} bằng ${selected?.product_code} trong đơn ${orderNumber}.`
          : `Đã xóa sản phẩm ${line.productCode} khỏi đơn ${orderNumber}.`
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không thể cập nhật dòng sản phẩm.");
    } finally {
      setBusy("");
    }
  }

  return (
    <div className="fixed inset-0 z-[80] flex items-center justify-center bg-slate-900/50 p-4">
      <div className="w-full max-w-xl border border-slate-400 bg-white shadow-lg">
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <Repeat size={17} className="text-red-500" />
            <h3 className="text-xs font-bold uppercase tracking-wide text-white">Thay thế / Xóa sản phẩm</h3>
          </div>
          <button type="button" onClick={onClose} className="rounded p-1 text-white hover:bg-white/10">
            <X size={16} />
          </button>
        </div>

        <div className="border-b border-slate-200 px-3 py-2.5">
          <p className="text-[11px] text-slate-600">
            Đơn <b>{orderNumber}</b> · Dòng hiện tại:{" "}
            <b className="font-mono text-sky-800">{line.productCode}</b> {line.productName}
          </p>
          <div className="mt-2 grid gap-x-3 gap-y-2">
            <div>
              <label className={labelCls}>Tìm mã sản phẩm thay thế (Sản phẩm DMS đã đăng ký)</label>
              <input
                className={inputCls}
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value);
                  setSelected(null);
                }}
                placeholder="Mã hoặc tên sản phẩm..."
              />
            </div>
            <div className="max-h-48 overflow-y-auto border border-slate-200">
              {options.length === 0 ? (
                <p className="px-2 py-3 text-center text-[11px] text-slate-400">Không có sản phẩm phù hợp.</p>
              ) : (
                options.map((opt) => (
                  <button
                    type="button"
                    key={opt.product_code}
                    onClick={() => setSelected(opt)}
                    className={`flex w-full items-center justify-between gap-2 border-b border-slate-100 px-2 py-1 text-left text-[11px] hover:bg-sky-50 ${
                      selected?.product_code === opt.product_code ? "bg-sky-100" : ""
                    }`}
                  >
                    <span>
                      <span className="font-mono font-semibold text-sky-800">{opt.product_code}</span> {opt.product_name}
                    </span>
                    <span className="text-right text-slate-500">
                      {opt.unit}
                      <span className="block text-[10px] font-semibold">
                        {opt.unit_price === null ? "Chưa có bảng giá" : `${opt.unit_price.toLocaleString("vi-VN")} · ${opt.price_list_name || ""}`}
                      </span>
                    </span>
                  </button>
                ))
              )}
            </div>
            <div>
              <label className={labelCls}>Lý do (tùy chọn)</label>
              <input className={inputCls} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="VD: Kho hết hàng" maxLength={300} />
            </div>
            <p className="text-[10px] text-slate-500">
              Thay thế giữ nguyên số lượng, áp dụng giá hiện hành theo khách hàng và đồng bộ DO nháp. Không áp dụng khi đơn đã xuất hóa đơn hoặc kỳ kế toán đã khóa.
            </p>
            {error && <p className="text-[11px] font-semibold text-red-600">{error}</p>}
          </div>
        </div>

        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <button
            type="button"
            disabled={busy !== ""}
            onClick={() => void submit("delete")}
            className="inline-flex items-center gap-1.5 rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800 disabled:cursor-not-allowed disabled:bg-slate-300"
          >
            {busy === "delete" ? <Loader2 size={13} className="animate-spin" /> : <Trash2 size={13} />}
            Xóa sản phẩm (hết hàng)
          </button>
          <button
            type="button"
            disabled={busy !== "" || !selected || selected.unit_price === null}
            onClick={() => void submit("replace")}
            className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
          >
            {busy === "replace" ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
            Thay thế
          </button>
        </div>
      </div>
    </div>
  );
}

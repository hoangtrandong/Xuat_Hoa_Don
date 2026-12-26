"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  FileText,
  Loader2,
  Plus,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatNumber, formatVNDFull } from "@/lib/format";
import { cn } from "@/lib/utils";

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

interface CompanyOption {
  id: number;
  code: string;
  name: string;
  short_name?: string | null;
  tax_code: string;
}

interface InvoiceProductOption {
  id: number;
  code: string;
  name: string;
  unit_name: string;
  vat_rate: number | null;
}

export interface EditableManualPurchaseInvoice {
  id: number;
  distributor_id?: number;
  buyer_tax_code: string;
  buyer_name: string;
  seller_tax_code: string;
  seller_cccd?: string;
  seller_name: string;
  seller_address: string;
  invoice_template: string;
  invoice_symbol: string;
  invoice_number: string;
  invoice_date_iso?: string | null;
  note?: string;
  items: Array<{
    item_nature?: number;
    product_code: string;
    product_name: string;
    unit_name: string;
    quantity: number;
    unit_price: number;
    discount_amount: number;
    amount_before_tax: number;
    vat_rate: string;
  }>;
}

interface LineItem {
  key: string;
  item_nature: number;
  product_code: string;
  product_name: string;
  unit_name: string;
  quantity: number;
  unit_price: number;
  discount_amount: number;
  vat_rate: string;
}

const ITEM_NATURES = [
  { value: 1, label: "1 - Hàng hóa" },
  { value: 2, label: "2 - Khuyến mãi" },
  { value: 3, label: "3 - Chiết khấu TM" },
  { value: 4, label: "4 - Ghi chú" },
] as const;

const VAT_OPTIONS = ["0%", "5%", "8%", "10%", "KCT", "KKKNT"] as const;

function todayStr(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function normalizeText(value: string): string {
  return value
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/đ/g, "d")
    .replace(/Đ/g, "D")
    .toLowerCase();
}

function parseVatPct(vatStr: string): number {
  const clean = (vatStr || "").trim().toUpperCase().replace("%", "").replace(",", ".");
  if (!clean || clean === "KCT" || clean === "KKKNT") return 0;
  const num = Number(clean);
  if (Number.isNaN(num)) return 0;
  return Math.max(0, Math.min(100, num));
}

function calcLineBeforeTax(line: LineItem): number {
  if (line.item_nature === 2 || line.item_nature === 4) return 0;
  const base = line.quantity * line.unit_price - line.discount_amount;
  if (line.item_nature === 3) {
    const raw = line.quantity && line.unit_price ? base : line.discount_amount;
    return -Math.abs(Math.round(raw * 100) / 100);
  }
  return Math.round(base * 100) / 100;
}

function formatVatOption(vatRate: number | null | undefined): string {
  if (vatRate == null || Number.isNaN(Number(vatRate))) return "8%";
  const v = Number(vatRate);
  if (v < 0) return "KCT";
  return `${v}%`;
}

export default function CreateManualPurchaseInvoiceModal({
  distributorId,
  editInvoice,
  onClose,
  onSaved,
}: {
  distributorId: number;
  editInvoice?: EditableManualPurchaseInvoice | null;
  onClose: () => void;
  onSaved: (savedInvoiceNumber: string, isEdit: boolean) => void;
}) {
  const isEditMode = Boolean(editInvoice);

  const [companies, setCompanies] = useState<CompanyOption[]>([]);
  const [invoiceProducts, setInvoiceProducts] = useState<InvoiceProductOption[]>([]);
  const [loadingMeta, setLoadingMeta] = useState(true);
  const [metaError, setMetaError] = useState("");

  // Thông tin Bên mua (MST pháp nhân - bắt buộc)
  const [buyerTaxCode, setBuyerTaxCode] = useState(editInvoice?.buyer_tax_code || "");
  const [buyerName, setBuyerName] = useState(editInvoice?.buyer_name || "");

  // Thông tin hóa đơn
  const [invoiceDate, setInvoiceDate] = useState(
    editInvoice?.invoice_date_iso ? editInvoice.invoice_date_iso.slice(0, 10) : todayStr()
  );
  const [invoiceTemplate, setInvoiceTemplate] = useState(editInvoice?.invoice_template || "1");
  const [invoiceSymbol, setInvoiceSymbol] = useState(editInvoice?.invoice_symbol || "");
  const [invoiceNumber, setInvoiceNumber] = useState(editInvoice?.invoice_number || "");
  const [note, setNote] = useState(editInvoice?.note || "");

  // Thông tin Bên bán (mặc định để trống, tùy chọn)
  const [sellerTaxCode, setSellerTaxCode] = useState(editInvoice?.seller_tax_code || "");
  const [sellerCccd, setSellerCccd] = useState(editInvoice?.seller_cccd || "");
  const [sellerName, setSellerName] = useState(editInvoice?.seller_name || "");
  const [sellerAddress, setSellerAddress] = useState(editInvoice?.seller_address || "");

  // Danh sách dòng hàng hóa
  const [lines, setLines] = useState<LineItem[]>(() =>
    editInvoice?.items?.length
      ? editInvoice.items.map((it, idx) => ({
          key: `init-${idx}-${Date.now()}`,
          item_nature: Number(it.item_nature || 1),
          product_code: it.product_code || "",
          product_name: it.product_name || "",
          unit_name: it.unit_name || "",
          quantity: Number(it.quantity || 0),
          unit_price: Number(it.unit_price || 0),
          discount_amount: Number(it.discount_amount || 0),
          vat_rate: it.vat_rate || "8%",
        }))
      : []
  );

  // Tìm nhanh Mã SP Xuất Hóa Đơn
  const [productQuery, setProductQuery] = useState("");
  const [productOpen, setProductOpen] = useState(false);
  const [productVisibleCount, setProductVisibleCount] = useState(80);

  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState("");

  useEffect(() => {
    let cancelled = false;
    async function loadMeta() {
      setLoadingMeta(true);
      setMetaError("");
      try {
        const compQs = distributorId ? `?distributor_id=${distributorId}` : "";
        const prodQs = distributorId ? `?distributor_id=${distributorId}&limit=5000` : "?limit=5000";
        const [compRes, prodRes] = await Promise.all([
          apiFetch(`${API_URL}/companies/${compQs}`),
          apiFetch(`${API_URL}/invoice-products${prodQs}`),
        ]);
        if (!compRes.ok) throw new Error("Không thể tải danh mục Công ty / MST pháp nhân.");
        if (!prodRes.ok) throw new Error("Không thể tải danh mục Sản phẩm xuất hóa đơn.");

        const compRows = (await compRes.json()) as Array<Record<string, unknown>>;
        const prodPayload = (await prodRes.json()) as
          | Array<Record<string, unknown>>
          | { items?: Array<Record<string, unknown>> };
        const prodRows = Array.isArray(prodPayload)
          ? prodPayload
          : Array.isArray(prodPayload?.items)
          ? prodPayload.items
          : [];

        if (cancelled) return;

        const loadedCompanies: CompanyOption[] = compRows
          .filter((c) => Boolean(String(c.tax_code ?? "").trim()))
          .map((c) => ({
            id: Number(c.id),
            code: String(c.code ?? ""),
            name: String(c.name ?? ""),
            short_name: c.short_name ? String(c.short_name) : null,
            tax_code: String(c.tax_code ?? "").trim(),
          }));
        setCompanies(loadedCompanies);

        if (!editInvoice && !buyerTaxCode && loadedCompanies.length === 1) {
          setBuyerTaxCode(loadedCompanies[0].tax_code);
          setBuyerName(loadedCompanies[0].name || loadedCompanies[0].short_name || "");
        }

        const loadedProducts: InvoiceProductOption[] = prodRows
          .filter((p) => String(p.status ?? "active").toLowerCase() !== "inactive")
          .map((p) => ({
            id: Number(p.id),
            code: String(p.code ?? "").trim(),
            name: String(p.name ?? "").trim(),
            unit_name: String(p.unit_name ?? "").trim(),
            vat_rate: p.vat_rate != null ? Number(p.vat_rate) : null,
          }))
          .filter((p) => Boolean(p.code || p.name));
        setInvoiceProducts(loadedProducts);
      } catch (err) {
        if (!cancelled) {
          setMetaError(err instanceof Error ? err.message : "Không thể tải dữ liệu danh mục.");
        }
      } finally {
        if (!cancelled) setLoadingMeta(false);
      }
    }
    void loadMeta();
    return () => {
      cancelled = true;
    };
  }, [distributorId, editInvoice]);

  const matchedProducts = useMemo(() => {
    const q = normalizeText(productQuery.trim());
    if (!q) return invoiceProducts;
    return invoiceProducts.filter((p) =>
      [p.code, p.name, p.unit_name].some((v) => normalizeText(v).includes(q))
    );
  }, [productQuery, invoiceProducts]);

  const visibleProducts = useMemo(
    () => matchedProducts.slice(0, productVisibleCount),
    [matchedProducts, productVisibleCount]
  );

  function handleSelectCompany(mst: string) {
    setBuyerTaxCode(mst);
    const matched = companies.find((c) => c.tax_code === mst);
    setBuyerName(matched ? matched.name || matched.short_name || "" : "");
  }

  function addProductFromCatalog(prod: InvoiceProductOption) {
    setLines((prev) => [
      ...prev,
      {
        key: `line-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        item_nature: 1,
        product_code: prod.code,
        product_name: prod.name,
        unit_name: prod.unit_name || "Gói",
        quantity: 1,
        unit_price: 0,
        discount_amount: 0,
        vat_rate: formatVatOption(prod.vat_rate),
      },
    ]);
    setProductQuery("");
    setProductOpen(false);
  }

  function addEmptyLine() {
    setLines((prev) => [
      ...prev,
      {
        key: `empty-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        item_nature: 1,
        product_code: "",
        product_name: "",
        unit_name: "",
        quantity: 1,
        unit_price: 0,
        discount_amount: 0,
        vat_rate: "8%",
      },
    ]);
  }

  function updateLine(idx: number, patch: Partial<LineItem>) {
    setLines((prev) => prev.map((line, i) => (i === idx ? { ...line, ...patch } : line)));
  }

  function removeLine(idx: number) {
    setLines((prev) => prev.filter((_, i) => i !== idx));
  }

  const totals = useMemo(() => {
    let beforeTax = 0;
    let tax = 0;
    for (const line of lines) {
      const amt = calcLineBeforeTax(line);
      const vat = Math.round((amt * parseVatPct(line.vat_rate)) / 100 * 100) / 100;
      beforeTax += amt;
      tax += vat;
    }
    beforeTax = Math.round(beforeTax * 100) / 100;
    tax = Math.round(tax * 100) / 100;
    return {
      beforeTax,
      tax,
      total: Math.round((beforeTax + tax) * 100) / 100,
    };
  }, [lines]);

  async function handleSubmit() {
    setSubmitError("");
    if (!buyerTaxCode.trim()) {
      setSubmitError("Vui lòng chọn MST pháp nhân bên mua.");
      return;
    }
    if (lines.length === 0) {
      setSubmitError("Vui lòng thêm ít nhất 1 dòng hàng hóa vào hóa đơn.");
      return;
    }
    const invalidIdx = lines.findIndex((l) => !l.product_name.trim());
    if (invalidIdx !== -1) {
      setSubmitError(`Dòng ${invalidIdx + 1}: Tên hàng hóa / dịch vụ không được để trống.`);
      return;
    }

    setSubmitting(true);
    try {
      const endpoint =
        isEditMode && editInvoice
          ? `${API_URL}/einvoice/purchase-invoices/manual/${editInvoice.id}`
          : `${API_URL}/einvoice/purchase-invoices/manual`;
      const res = await apiFetch(endpoint, {
        method: isEditMode ? "PUT" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          distributor_id: distributorId,
          buyer_tax_code: buyerTaxCode.trim(),
          buyer_name: buyerName.trim(),
          seller_tax_code: sellerTaxCode.trim(),
          seller_cccd: sellerCccd.trim(),
          seller_name: sellerName.trim(),
          seller_address: sellerAddress.trim(),
          invoice_template: invoiceTemplate.trim() || "1",
          invoice_symbol: invoiceSymbol.trim().toUpperCase(),
          invoice_number: invoiceNumber.trim(),
          invoice_date: invoiceDate || todayStr(),
          note: note.trim(),
          lines: lines.map((l) => ({
            item_nature: l.item_nature,
            product_code: l.product_code.trim().toUpperCase(),
            product_name: l.product_name.trim(),
            unit_name: l.unit_name.trim(),
            quantity: Number(l.quantity || 0),
            unit_price: Number(l.unit_price || 0),
            discount_amount: Number(l.discount_amount || 0),
            vat_rate: l.vat_rate.trim() || "8%",
          })),
        }),
      });
      const data = (await res.json().catch(() => ({}))) as {
        invoice_number?: string;
        detail?: unknown;
      };
      if (!res.ok) {
        throw new Error(
          typeof data.detail === "string"
            ? data.detail
            : "Không thể lưu hóa đơn đầu vào thủ công."
        );
      }
      onSaved(data.invoice_number || invoiceNumber.trim(), isEditMode);
    } catch (err) {
      setSubmitError(
        err instanceof Error ? err.message : "Không thể lưu hóa đơn đầu vào thủ công."
      );
    } finally {
      setSubmitting(false);
    }
  }

  const submitRef = useRef(handleSubmit);
  submitRef.current = handleSubmit;

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "F9") return;
      event.preventDefault();
      if (!buyerTaxCode.trim() || lines.length === 0 || submitting) return;
      void submitRef.current();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [buyerTaxCode, lines.length, submitting]);

  const hasBuyerInList = companies.some((c) => c.tax_code === buyerTaxCode);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-3">
      <div
        role="dialog"
        aria-modal="true"
        aria-label={
          isEditMode
            ? `Chỉnh sửa hóa đơn đầu vào thủ công ${editInvoice?.invoice_number}`
            : "Tạo hóa đơn đầu vào thủ công"
        }
        className="flex max-h-[94vh] w-full max-w-[1280px] flex-col overflow-hidden border border-slate-400 bg-white shadow-lg"
      >
        {/* Header chuẩn CreateOrderForm */}
        <header className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <FileText size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              {isEditMode
                ? `Chỉnh sửa hóa đơn đầu vào thủ công #${editInvoice?.invoice_number}`
                : "Tạo mới hóa đơn đầu vào thủ công"}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-white hover:bg-white/10"
            aria-label="Đóng"
          >
            <X size={16} />
          </button>
        </header>

        {/* Body */}
        <div className="flex-1 overflow-y-auto">
          {(submitError || metaError) && (
            <div
              role="alert"
              className="mx-3 mt-2 flex items-center gap-2 border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700"
            >
              <AlertTriangle size={14} /> {submitError || metaError}
            </div>
          )}

          {/* Khối 1: Bên mua & Thông tin hóa đơn */}
          <section className="border-b border-slate-200 px-3 py-2.5">
            <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
              <div className="sm:col-span-2">
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Bên mua — MST pháp nhân <span className="text-red-600">*</span>
                </label>
                <select
                  value={buyerTaxCode}
                  onChange={(e) => handleSelectCompany(e.target.value)}
                  disabled={loadingMeta}
                  className={inputCls}
                >
                  <option value="">
                    {loadingMeta ? "Đang tải danh sách công ty..." : "-- Chọn MST pháp nhân bên mua --"}
                  </option>
                  {!hasBuyerInList && buyerTaxCode && (
                    <option value={buyerTaxCode}>
                      {buyerTaxCode} {buyerName ? `· ${buyerName}` : ""}
                    </option>
                  )}
                  {companies.map((c) => (
                    <option key={c.id} value={c.tax_code}>
                      {c.tax_code} · {c.short_name || c.name}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Ngày hóa đơn <span className="text-red-600">*</span>
                </label>
                <input
                  type="date"
                  value={invoiceDate}
                  onChange={(e) => setInvoiceDate(e.target.value)}
                  className={inputCls}
                />
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Số hóa đơn (tùy chọn)
                </label>
                <input
                  type="text"
                  value={invoiceNumber}
                  onChange={(e) => setInvoiceNumber(e.target.value)}
                  placeholder="Để trống tự sinh HDV-..."
                  className={inputCls}
                />
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Mẫu số (tùy chọn)
                </label>
                <input
                  type="text"
                  value={invoiceTemplate}
                  onChange={(e) => setInvoiceTemplate(e.target.value)}
                  placeholder="VD: 1"
                  className={inputCls}
                />
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Ký hiệu (tùy chọn)
                </label>
                <input
                  type="text"
                  value={invoiceSymbol}
                  onChange={(e) => setInvoiceSymbol(e.target.value)}
                  placeholder="VD: 1C26TAA"
                  className={inputCls}
                />
              </div>

              <div className="sm:col-span-2">
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Ghi chú / Diễn giải (tùy chọn)
                </label>
                <input
                  type="text"
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder="VD: Bổ sung hóa đơn đầu vào chờ đồng bộ CQT..."
                  className={inputCls}
                />
              </div>
            </div>
          </section>

          {/* Khối 2: Thông tin Bên bán (Tùy chọn - mặc định để trống) */}
          <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-1.5 text-[11px] font-bold uppercase text-sky-800">
            Thông tin bên bán (Tùy chọn — có thể để trống)
          </div>
          <section className="border-b border-slate-200 px-3 py-2.5">
            <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  MST bên bán
                </label>
                <input
                  type="text"
                  value={sellerTaxCode}
                  onChange={(e) => setSellerTaxCode(e.target.value)}
                  placeholder="Để trống nếu không có"
                  className={inputCls}
                />
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  CCCD bên bán
                </label>
                <input
                  type="text"
                  value={sellerCccd}
                  onChange={(e) => setSellerCccd(e.target.value)}
                  placeholder="Để trống nếu không có"
                  className={inputCls}
                />
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Tên bên bán
                </label>
                <input
                  type="text"
                  value={sellerName}
                  onChange={(e) => setSellerName(e.target.value)}
                  placeholder="Để trống nếu không có"
                  className={inputCls}
                />
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Địa chỉ bên bán
                </label>
                <input
                  type="text"
                  value={sellerAddress}
                  onChange={(e) => setSellerAddress(e.target.value)}
                  placeholder="Để trống nếu không có"
                  className={inputCls}
                />
              </div>
            </div>
          </section>

          {/* Khối 3: Danh sách hàng hóa / dịch vụ */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2">
            <span className="text-[11px] font-bold uppercase text-sky-800">
              Danh sách hàng hóa / dịch vụ ({lines.length} dòng)
            </span>
            <button
              type="button"
              onClick={addEmptyLine}
              className="inline-flex items-center gap-1 rounded border border-sky-300 bg-white px-2 py-0.5 text-[11px] font-semibold text-sky-700 hover:bg-sky-50"
            >
              <Plus size={12} /> Thêm dòng trống
            </button>
          </div>

          <div className="relative border-b border-slate-100 px-3 py-2">
            <Search
              size={13}
              className="pointer-events-none absolute left-5 top-1/2 -translate-y-1/2 text-slate-400"
            />
            <input
              value={productQuery}
              onChange={(e) => {
                setProductQuery(e.target.value);
                setProductVisibleCount(80);
                setProductOpen(true);
              }}
              onFocus={() => {
                setProductVisibleCount(80);
                setProductOpen(true);
              }}
              onBlur={() => setTimeout(() => setProductOpen(false), 150)}
              placeholder={
                loadingMeta
                  ? "Đang tải danh mục Mã SP xuất hóa đơn..."
                  : `Tìm theo Mã SP XHĐ hoặc Tên hàng hóa (${formatNumber(invoiceProducts.length)} mã SP XHĐ) để thêm vào hóa đơn`
              }
              className="w-full rounded border border-slate-300 py-1.5 pl-7 pr-2 text-xs focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
            />
            {productOpen && !loadingMeta && (
              <div
                className="absolute left-3 right-3 top-full z-30 max-h-72 overflow-y-auto border border-slate-200 bg-white shadow-xl"
                onScroll={(e) => {
                  const el = e.currentTarget;
                  if (
                    visibleProducts.length < matchedProducts.length &&
                    el.scrollTop + el.clientHeight >= el.scrollHeight - 80
                  ) {
                    setProductVisibleCount((prev) => prev + 80);
                  }
                }}
              >
                {matchedProducts.length > 0 && (
                  <div className="sticky top-0 border-b border-slate-100 bg-slate-50 px-3 py-1 text-[10px] text-slate-500">
                    Hiển thị {formatNumber(visibleProducts.length)} /{" "}
                    {formatNumber(matchedProducts.length)} mã SP XHĐ
                  </div>
                )}
                {visibleProducts.length === 0 ? (
                  <p className="px-3 py-2.5 text-xs text-slate-400">
                    Không tìm thấy mã SP XHĐ phù hợp. Bạn có thể bấm &ldquo;Thêm dòng trống&rdquo; để nhập tự do.
                  </p>
                ) : (
                  visibleProducts.map((prod) => (
                    <button
                      key={prod.id}
                      type="button"
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={() => addProductFromCatalog(prod)}
                      className="flex w-full items-center justify-between gap-2 border-b border-slate-100 px-3 py-1.5 text-left hover:bg-sky-50"
                    >
                      <span className="min-w-0">
                        <span className="block truncate text-xs font-semibold text-slate-800">
                          {prod.code} · {prod.name}
                        </span>
                        <span className="block truncate text-[10px] text-slate-500">
                          ĐVT: {prod.unit_name || "—"} · VAT: {formatVatOption(prod.vat_rate)}
                        </span>
                      </span>
                      <span className="shrink-0 rounded bg-sky-50 px-1.5 py-0.5 text-[10px] font-semibold text-sky-700">
                        + Chọn
                      </span>
                    </button>
                  ))
                )}
              </div>
            )}
          </div>

          <div className="overflow-x-auto">
            <table className="w-full min-w-[960px] border-collapse text-left">
              <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                <tr>
                  <th className="w-8 px-2 py-2 text-center">TT</th>
                  <th className="w-[125px] px-2 py-2">Tính chất</th>
                  <th className="w-[115px] px-2 py-2">Mã SP XHĐ</th>
                  <th className="min-w-[200px] px-2 py-2">Tên hàng hóa / dịch vụ</th>
                  <th className="w-[74px] px-2 py-2 text-center">ĐVT</th>
                  <th className="w-[82px] px-2 py-2 text-center">Số lượng</th>
                  <th className="w-[100px] px-2 py-2 text-right">Đơn giá</th>
                  <th className="w-[88px] px-2 py-2 text-right">Chiết khấu</th>
                  <th className="w-[76px] px-2 py-2 text-center">VAT</th>
                  <th className="w-[105px] px-2 py-2 text-right">Thành tiền</th>
                  <th className="w-8 px-1 py-2" />
                </tr>
              </thead>
              <tbody className="text-[11px]">
                {lines.length === 0 ? (
                  <tr>
                    <td colSpan={11} className="px-3 py-7 text-center text-xs text-slate-400">
                      Chưa có dòng hàng hóa. Tìm Mã SP XHĐ ở ô phía trên hoặc bấm &ldquo;Thêm dòng trống&rdquo;.
                    </td>
                  </tr>
                ) : (
                  lines.map((line, idx) => {
                    const amtBefore = calcLineBeforeTax(line);
                    return (
                      <tr
                        key={line.key}
                        className="border-b border-slate-100 even:bg-amber-50/40 hover:bg-sky-50/50"
                      >
                        <td className="px-2 py-1.5 text-center text-slate-500">{idx + 1}</td>
                        <td className="px-1.5 py-1.5">
                          <select
                            value={line.item_nature}
                            onChange={(e) => updateLine(idx, { item_nature: Number(e.target.value) })}
                            className={inputCls}
                          >
                            {ITEM_NATURES.map((n) => (
                              <option key={n.value} value={n.value}>
                                {n.label}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td className="px-1.5 py-1.5">
                          <input
                            type="text"
                            value={line.product_code}
                            onChange={(e) => updateLine(idx, { product_code: e.target.value })}
                            placeholder="Mã SP XHĐ"
                            className={cn(inputCls, "font-mono")}
                          />
                        </td>
                        <td className="px-1.5 py-1.5">
                          <input
                            type="text"
                            value={line.product_name}
                            onChange={(e) => updateLine(idx, { product_name: e.target.value })}
                            placeholder="Tên hàng hóa / dịch vụ"
                            className={inputCls}
                          />
                        </td>
                        <td className="px-1.5 py-1.5">
                          <input
                            type="text"
                            value={line.unit_name}
                            onChange={(e) => updateLine(idx, { unit_name: e.target.value })}
                            placeholder="ĐVT"
                            className={cn(inputCls, "text-center")}
                          />
                        </td>
                        <td className="px-1.5 py-1.5">
                          <input
                            type="number"
                            step="any"
                            value={line.quantity}
                            onChange={(e) => updateLine(idx, { quantity: Number(e.target.value) || 0 })}
                            className={cn(inputCls, "text-center font-semibold")}
                          />
                        </td>
                        <td className="px-1.5 py-1.5">
                          <input
                            type="number"
                            step="any"
                            min={0}
                            value={line.unit_price}
                            onChange={(e) => updateLine(idx, { unit_price: Number(e.target.value) || 0 })}
                            className={cn(inputCls, "text-right")}
                          />
                        </td>
                        <td className="px-1.5 py-1.5">
                          <input
                            type="number"
                            step="any"
                            min={0}
                            value={line.discount_amount}
                            onChange={(e) => updateLine(idx, { discount_amount: Number(e.target.value) || 0 })}
                            className={cn(inputCls, "text-right")}
                          />
                        </td>
                        <td className="px-1.5 py-1.5">
                          <select
                            value={
                              VAT_OPTIONS.includes(line.vat_rate as (typeof VAT_OPTIONS)[number])
                                ? line.vat_rate
                                : "8%"
                            }
                            onChange={(e) => updateLine(idx, { vat_rate: e.target.value })}
                            className={cn(inputCls, "text-center")}
                          >
                            {VAT_OPTIONS.map((v) => (
                              <option key={v} value={v}>
                                {v}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td className="px-2 py-1.5 text-right font-medium text-slate-700">
                          {formatVNDFull(amtBefore)}
                        </td>
                        <td className="px-1 py-1.5 text-center">
                          <button
                            type="button"
                            onClick={() => removeLine(idx)}
                            className="rounded p-1 text-slate-400 hover:bg-red-50 hover:text-red-600"
                            aria-label={`Xóa dòng ${idx + 1}`}
                          >
                            <Trash2 size={13} />
                          </button>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
              {lines.length > 0 && (
                <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600">
                  <tr>
                    <td colSpan={9} className="px-2 py-1.5 text-right">
                      Tiền hàng trước thuế:
                    </td>
                    <td className="px-2 py-1.5 text-right text-slate-800">
                      {formatVNDFull(totals.beforeTax)}
                    </td>
                    <td />
                  </tr>
                  <tr>
                    <td colSpan={9} className="px-2 py-1 text-right">
                      Tiền thuế GTGT:
                    </td>
                    <td className="px-2 py-1 text-right text-slate-800">
                      {formatVNDFull(totals.tax)}
                    </td>
                    <td />
                  </tr>
                  <tr className="text-xs font-bold text-sky-800">
                    <td colSpan={9} className="px-2 py-1.5 text-right">
                      Tổng tiền thanh toán:
                    </td>
                    <td className="px-2 py-1.5 text-right">{formatVNDFull(totals.total)}</td>
                    <td />
                  </tr>
                </tfoot>
              )}
            </table>
          </div>
        </div>

        {/* Footer Action Bar chuẩn CreateOrderForm */}
        <footer className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <p className="hidden text-[10px] text-slate-500 sm:block">
            Hóa đơn đầu vào thủ công được cộng trực tiếp vào Sổ Kho Thuế (TK 156) của MST bên mua.
          </p>
          <div className="ml-auto flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
            >
              Đóng
            </button>
            <button
              type="button"
              onClick={handleSubmit}
              disabled={!buyerTaxCode.trim() || lines.length === 0 || submitting}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
            >
              {submitting ? (
                <Loader2 size={13} className="animate-spin" />
              ) : (
                <CheckCircle2 size={13} />
              )}
              {isEditMode ? "Cập nhật hóa đơn (F9)" : "Lưu hóa đơn (F9)"}
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
}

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
import { formatCustomerCode, formatNumber, formatVNDFull } from "@/lib/format";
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

interface CustomerOption {
  id: number;
  code: string;
  name: string;
  tax_code: string;
  citizen_id: string;
  invoice_name: string;
  invoice_address: string;
  email: string;
}

interface InvoiceProductOption {
  id: number;
  code: string;
  name: string;
  unit_name: string;
  vat_rate: number | null;
}

export interface EditableManualInvoiceRequest {
  id: number;
  request_code: string;
  invoice_date: string;
  company_id: number | null;
  buyer_customer_code: string;
  buyer_name: string;
  buyer_tax_code: string;
  buyer_cccd: string;
  buyer_address: string;
  buyer_email: string;
  payment_method: string;
  is_retail_no_invoice: boolean;
  note: string;
  items: Array<{
    item_type?: string;
    product_code: string;
    product_name: string;
    unit_name: string;
    quantity: number;
    unit_price: number;
    discount_amount: number;
    vat_rate: number;
  }>;
}

interface LineItem {
  key: string;
  item_type: "NORMAL" | "PROMOTION" | "DISCOUNT" | "NOTE";
  product_code: string;
  product_name: string;
  unit_name: string;
  quantity: number;
  unit_price: number;
  discount_amount: number;
  vat_rate: number;
}

const ITEM_TYPES = [
  { value: "NORMAL", label: "Hàng hóa" },
  { value: "PROMOTION", label: "Khuyến mãi" },
  { value: "DISCOUNT", label: "Chiết khấu TM" },
  { value: "NOTE", label: "Ghi chú" },
] as const;

const VAT_RATES = [
  { value: 0, label: "0%" },
  { value: 5, label: "5%" },
  { value: 8, label: "8%" },
  { value: 10, label: "10%" },
  { value: -1, label: "KCT" },
] as const;

const PAYMENT_METHODS = ["TM/CK", "TM", "CK"] as const;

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

function calcLineBeforeTax(line: LineItem): number {
  if (line.item_type === "PROMOTION" || line.item_type === "NOTE") return 0;
  const base = line.quantity * line.unit_price - line.discount_amount;
  if (line.item_type === "DISCOUNT") {
    const raw = line.quantity && line.unit_price ? base : line.discount_amount;
    return -Math.abs(Math.round(raw * 100) / 100);
  }
  return Math.round(base * 100) / 100;
}

export default function CreateManualInvoiceRequestModal({
  distributorId,
  defaultDate,
  editRequest,
  onClose,
  onSaved,
}: {
  distributorId: number | null;
  defaultDate?: string;
  editRequest?: EditableManualInvoiceRequest | null;
  onClose: () => void;
  onSaved: (requestCode: string, isEdit: boolean) => void;
}) {
  const isEditMode = Boolean(editRequest);

  const [companies, setCompanies] = useState<CompanyOption[]>([]);
  const [customers, setCustomers] = useState<CustomerOption[]>([]);
  const [invoiceProducts, setInvoiceProducts] = useState<InvoiceProductOption[]>([]);
  const [taxStockMap, setTaxStockMap] = useState<Map<string, number>>(new Map());
  const [loadingTaxStock, setLoadingTaxStock] = useState(false);
  const [loadingMeta, setLoadingMeta] = useState(true);
  const [metaError, setMetaError] = useState("");

  // Thông tin lệnh & Bên bán
  const [companyId, setCompanyId] = useState<number | "">(editRequest?.company_id ?? "");
  const [invoiceDate, setInvoiceDate] = useState(
    editRequest?.invoice_date || defaultDate || todayStr()
  );
  const [paymentMethod, setPaymentMethod] = useState(editRequest?.payment_method || "TM/CK");
  const [note, setNote] = useState(editRequest?.note || "");

  // Thông tin Bên mua (chọn từ KH hoặc nhập tay)
  const [customerQuery, setCustomerQuery] = useState("");
  const [customerOpen, setCustomerOpen] = useState(false);
  const [buyerCustomerCode, setBuyerCustomerCode] = useState(editRequest?.buyer_customer_code || "");
  const [buyerName, setBuyerName] = useState(editRequest?.buyer_name || "");
  const [buyerTaxCode, setBuyerTaxCode] = useState(editRequest?.buyer_tax_code || "");
  const [buyerCccd, setBuyerCccd] = useState(editRequest?.buyer_cccd || "");
  const [buyerAddress, setBuyerAddress] = useState(editRequest?.buyer_address || "");
  const [buyerEmail, setBuyerEmail] = useState(editRequest?.buyer_email || "");
  const [isRetailNoInvoice, setIsRetailNoInvoice] = useState(
    Boolean(editRequest?.is_retail_no_invoice)
  );

  // Danh sách dòng hàng hóa
  const [lines, setLines] = useState<LineItem[]>(() =>
    editRequest?.items?.length
      ? editRequest.items.map((it, idx) => ({
          key: `init-${idx}-${Date.now()}`,
          item_type: (["NORMAL", "PROMOTION", "DISCOUNT", "NOTE"].includes(
            String(it.item_type || "NORMAL").toUpperCase()
          )
            ? String(it.item_type || "NORMAL").toUpperCase()
            : "NORMAL") as LineItem["item_type"],
          product_code: it.product_code || "",
          product_name: it.product_name || "",
          unit_name: it.unit_name || "",
          quantity: Number(it.quantity || 0),
          unit_price: Number(it.unit_price || 0),
          discount_amount: Number(it.discount_amount || 0),
          vat_rate: Number(it.vat_rate ?? 8),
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
        const compQs = distributorId != null ? `?distributor_id=${distributorId}` : "";
        const prodQs =
          distributorId != null
            ? `?distributor_id=${distributorId}&limit=5000`
            : "?limit=5000";
        const custQs =
          distributorId != null
            ? `?distributor_id=${distributorId}&limit=5000`
            : "?limit=5000";
        const [compRes, prodRes, custRes] = await Promise.all([
          apiFetch(`${API_URL}/companies/${compQs}`),
          apiFetch(`${API_URL}/invoice-products${prodQs}`),
          apiFetch(`${API_URL}/customers/${custQs}`),
        ]);
        if (!compRes.ok) throw new Error("Không thể tải danh mục Công ty / MST xuất hóa đơn.");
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
        const custRows = custRes.ok
          ? ((await custRes.json()) as Array<Record<string, unknown>>)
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
        if (!editRequest && companyId === "" && loadedCompanies.length > 0) {
          setCompanyId(loadedCompanies[0].id);
        }

        const loadedProducts: InvoiceProductOption[] = prodRows
          .filter((p) => String(p.status ?? "active").toLowerCase() !== "inactive")
          .map((p) => ({
            id: Number(p.id),
            code: String(p.code ?? "").trim(),
            name: String(p.name ?? "").trim(),
            unit_name: String(p.unit_name ?? "").trim(),
            vat_rate: p.vat_rate != null ? Number(p.vat_rate) : 8,
          }))
          .filter((p) => Boolean(p.code || p.name));
        setInvoiceProducts(loadedProducts);

        const loadedCustomers: CustomerOption[] = custRows
          .filter((c) => String(c.status ?? "active").toLowerCase() !== "inactive")
          .map((c) => {
            const addrs = Array.isArray(c.addresses) ? (c.addresses as Array<Record<string, unknown>>) : [];
            const firstAddr = addrs[0];
            const fallbackAddr = firstAddr
              ? [firstAddr.address, firstAddr.district, firstAddr.city]
                  .map((x) => String(x ?? "").trim())
                  .filter(Boolean)
                  .join(", ")
              : "";
            return {
              id: Number(c.id),
              code: String(c.code ?? "").trim(),
              name: String(c.name ?? "").trim(),
              tax_code: String(c.tax_code ?? "").trim(),
              citizen_id: String(c.citizen_id ?? "").trim(),
              invoice_name: String(c.invoice_name ?? "").trim(),
              invoice_address:
                String(c.address ?? c.invoice_address ?? "").trim() || fallbackAddr,
              email: String(c.email ?? "").trim(),
            };
          });
        setCustomers(loadedCustomers);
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
  }, [distributorId, editRequest]);

  const selectedCompany = useMemo(
    () => companies.find((c) => c.id === companyId) ?? null,
    [companies, companyId]
  );

  // Nạp tồn kho thuế hiện có của MST xuất HĐ đang chọn để cảnh báo ngay khi lập lệnh
  useEffect(() => {
    const mst = selectedCompany?.tax_code?.trim();
    if (!mst) {
      setTaxStockMap(new Map());
      return;
    }
    let cancelled = false;
    setLoadingTaxStock(true);
    const params = new URLSearchParams({
      company_tax_code: mst,
      group_by: "MST_SKU",
      page_size: "0",
    });
    if (distributorId != null) params.set("distributor_id", String(distributorId));
    apiFetch(`${API_URL}/einvoice/tax-inventory?${params.toString()}`)
      .then(async (res) => {
        if (!res.ok) return null;
        return (await res.json()) as { items?: Array<{ sku?: string; invoice_product_code?: string; balance_qty?: number }> };
      })
      .then((payload) => {
        if (cancelled || !payload?.items) return;
        const map = new Map<string, number>();
        for (const row of payload.items) {
          const code = String(row.invoice_product_code || row.sku || "").trim().toUpperCase();
          if (code) map.set(code, Number(row.balance_qty ?? 0));
        }
        setTaxStockMap(map);
      })
      .catch(() => {
        // Non-blocking hint
      })
      .finally(() => {
        if (!cancelled) setLoadingTaxStock(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedCompany?.tax_code, distributorId]);

  const filteredCustomers = useMemo(() => {
    const q = normalizeText(customerQuery.trim());
    const list = q
      ? customers.filter((c) =>
          [c.code, c.name, c.invoice_name, c.tax_code, c.citizen_id].some((v) =>
            normalizeText(v).includes(q)
          )
        )
      : customers;
    return list.slice(0, 60);
  }, [customerQuery, customers]);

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

  function pickCustomer(c: CustomerOption) {
    setBuyerCustomerCode(c.code);
    setBuyerName(c.invoice_name || c.name);
    setBuyerTaxCode(c.tax_code);
    setBuyerCccd(c.tax_code ? "" : c.citizen_id);
    setBuyerAddress(c.invoice_address);
    setBuyerEmail(c.email);
    setIsRetailNoInvoice(!c.tax_code && !c.citizen_id);
    setCustomerQuery("");
    setCustomerOpen(false);
  }

  function addProductFromCatalog(prod: InvoiceProductOption) {
    setLines((prev) => [
      ...prev,
      {
        key: `line-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        item_type: "NORMAL",
        product_code: prod.code,
        product_name: prod.name,
        unit_name: prod.unit_name || "Gói",
        quantity: 1,
        unit_price: 0,
        discount_amount: 0,
        vat_rate: prod.vat_rate != null ? prod.vat_rate : 8,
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
        item_type: "NORMAL",
        product_code: "",
        product_name: "",
        unit_name: "",
        quantity: 1,
        unit_price: 0,
        discount_amount: 0,
        vat_rate: 8,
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
    let vat = 0;
    for (const line of lines) {
      const amt = calcLineBeforeTax(line);
      const pct = line.vat_rate > 0 ? line.vat_rate : 0;
      const vatAmt = Math.round(((amt * pct) / 100) * 100) / 100;
      beforeTax += amt;
      vat += vatAmt;
    }
    beforeTax = Math.round(beforeTax * 100) / 100;
    vat = Math.round(vat * 100) / 100;
    return {
      beforeTax,
      vat,
      total: Math.round((beforeTax + vat) * 100) / 100,
    };
  }, [lines]);

  async function handleSubmit() {
    setSubmitError("");
    if (companyId === "") {
      setSubmitError("Vui lòng chọn Công ty / MST xuất hóa đơn.");
      return;
    }
    if (!buyerName.trim()) {
      setSubmitError("Vui lòng nhập tên người mua / khách hàng.");
      return;
    }
    if (buyerTaxCode.trim() && buyerCccd.trim()) {
      setSubmitError("Chỉ được nhập MST hoặc CCCD người mua, không nhập đồng thời cả hai.");
      return;
    }
    if (lines.length === 0) {
      setSubmitError("Vui lòng thêm ít nhất 1 dòng hàng hóa.");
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
        isEditMode && editRequest
          ? `${API_URL}/einvoice/manual-invoice-requests/${editRequest.id}`
          : `${API_URL}/einvoice/manual-invoice-requests`;
      const res = await apiFetch(endpoint, {
        method: isEditMode ? "PUT" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          distributor_id: distributorId,
          invoice_date: invoiceDate || todayStr(),
          company_id: Number(companyId),
          buyer_customer_code: buyerCustomerCode.trim(),
          buyer_name: buyerName.trim(),
          buyer_tax_code: buyerTaxCode.trim(),
          buyer_cccd: buyerCccd.trim(),
          buyer_address: buyerAddress.trim(),
          buyer_email: buyerEmail.trim(),
          payment_method: paymentMethod,
          is_retail_no_invoice:
            isRetailNoInvoice || (!buyerTaxCode.trim() && !buyerCccd.trim()),
          note: note.trim(),
          lines: lines.map((l) => ({
            item_type: l.item_type,
            product_code: l.product_code.trim().toUpperCase(),
            product_name: l.product_name.trim(),
            unit_name: l.unit_name.trim(),
            quantity: Number(l.quantity || 0),
            unit_price: Number(l.unit_price || 0),
            discount_amount: Number(l.discount_amount || 0),
            vat_rate: Number(l.vat_rate ?? 8),
          })),
        }),
      });
      const data = (await res.json().catch(() => ({}))) as {
        request_code?: string;
        detail?: unknown;
      };
      if (!res.ok) {
        throw new Error(
          typeof data.detail === "string"
            ? data.detail
            : "Không thể lưu lệnh xuất hóa đơn thủ công."
        );
      }
      onSaved(data.request_code || editRequest?.request_code || "", isEditMode);
    } catch (err) {
      setSubmitError(
        err instanceof Error ? err.message : "Không thể lưu lệnh xuất hóa đơn thủ công."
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
      if (companyId === "" || !buyerName.trim() || lines.length === 0 || submitting) return;
      void submitRef.current();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [companyId, buyerName, lines.length, submitting]);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-3">
      <div
        role="dialog"
        aria-modal="true"
        aria-label={
          isEditMode
            ? `Chỉnh sửa lệnh xuất HĐ thủ công ${editRequest?.request_code}`
            : "Tạo lệnh xuất hóa đơn thủ công"
        }
        className="flex max-h-[94vh] w-full max-w-[1320px] flex-col overflow-hidden border border-slate-400 bg-white shadow-lg"
      >
        {/* Header chuẩn CreateOrderForm */}
        <header className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <FileText size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              {isEditMode
                ? `Chỉnh sửa lệnh xuất HĐĐT thủ công ${editRequest?.request_code}`
                : "Tạo lệnh xuất hóa đơn thủ công (không qua đơn DMS)"}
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

        <div className="flex-1 overflow-y-auto">
          {(submitError || metaError) && (
            <div
              role="alert"
              className="mx-3 mt-2 flex items-center gap-2 border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700"
            >
              <AlertTriangle size={14} /> {submitError || metaError}
            </div>
          )}

          {/* Khối 1: Bên bán (MST xuất HĐ) & Thông tin chung */}
          <section className="border-b border-slate-200 px-3 py-2.5">
            <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
              <div className="sm:col-span-2">
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Công ty / MST xuất hóa đơn <span className="text-red-600">*</span>
                </label>
                <select
                  value={companyId}
                  onChange={(e) => setCompanyId(e.target.value ? Number(e.target.value) : "")}
                  disabled={loadingMeta}
                  className={inputCls}
                >
                  <option value="">
                    {loadingMeta ? "Đang tải danh sách công ty..." : "-- Chọn MST pháp nhân xuất HĐ --"}
                  </option>
                  {companies.map((c) => (
                    <option key={c.id} value={c.id}>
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
                  Hình thức thanh toán
                </label>
                <select
                  value={paymentMethod}
                  onChange={(e) => setPaymentMethod(e.target.value)}
                  className={inputCls}
                >
                  {PAYMENT_METHODS.map((pm) => (
                    <option key={pm} value={pm}>
                      {pm}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          </section>

          {/* Khối 2: Thông tin Bên mua */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-1.5">
            <span className="text-[11px] font-bold uppercase text-sky-800">
              Thông tin khách hàng / người mua (Chọn nhanh hoặc nhập tay)
            </span>
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-[10px] font-semibold text-slate-700">
              <input
                type="checkbox"
                checked={isRetailNoInvoice}
                onChange={(e) => {
                  const checked = e.target.checked;
                  setIsRetailNoInvoice(checked);
                  if (checked) {
                    setBuyerTaxCode("");
                    setBuyerCccd("");
                  }
                }}
              />
              Khách lẻ không lấy MST/CCCD (Mẫu M)
            </label>
          </div>
          <section className="border-b border-slate-200 px-3 py-2.5">
            <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
              {/* Tìm nhanh khách hàng có sẵn */}
              <div className="relative sm:col-span-2">
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Chọn nhanh từ danh mục khách hàng (tùy chọn)
                </label>
                <div className="relative">
                  <Search
                    size={12}
                    className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400"
                  />
                  <input
                    value={customerQuery}
                    onChange={(e) => {
                      setCustomerQuery(e.target.value);
                      setCustomerOpen(true);
                    }}
                    onFocus={() => setCustomerOpen(true)}
                    onBlur={() => setTimeout(() => setCustomerOpen(false), 150)}
                    placeholder={`Tìm mã KH, tên, MST, CCCD (${formatNumber(customers.length)} KH)...`}
                    className={cn(inputCls, "pl-6")}
                  />
                </div>
                {customerOpen && !loadingMeta && (
                  <div className="absolute left-0 right-0 top-full z-30 mt-1 max-h-56 overflow-y-auto border border-slate-200 bg-white shadow-xl">
                    {filteredCustomers.length === 0 ? (
                      <p className="px-2.5 py-2 text-[11px] text-slate-400">
                        Không tìm thấy khách hàng. Bạn có thể nhập tay trực tiếp bên dưới.
                      </p>
                    ) : (
                      filteredCustomers.map((c) => (
                        <button
                          key={c.id}
                          type="button"
                          onMouseDown={(e) => e.preventDefault()}
                          onClick={() => pickCustomer(c)}
                          className="flex w-full items-center justify-between gap-2 border-b border-slate-100 px-2.5 py-1.5 text-left hover:bg-sky-50"
                        >
                          <span className="min-w-0">
                            <span className="block truncate text-xs font-medium text-slate-800">
                              {formatCustomerCode(c.code)} · {c.invoice_name || c.name}
                            </span>
                            <span className="block truncate text-[10px] text-slate-500">
                              {c.tax_code
                                ? `MST: ${c.tax_code}`
                                : c.citizen_id
                                ? `CCCD: ${c.citizen_id}`
                                : "Khách lẻ"}
                              {c.invoice_address ? ` · ${c.invoice_address}` : ""}
                            </span>
                          </span>
                        </button>
                      ))
                    )}
                  </div>
                )}
              </div>

              <div className="sm:col-span-2">
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Tên người mua / Đơn vị <span className="text-red-600">*</span>
                </label>
                <input
                  type="text"
                  value={buyerName}
                  onChange={(e) => setBuyerName(e.target.value)}
                  placeholder="Tên công ty hoặc tên khách hàng trên HĐĐT"
                  className={inputCls}
                />
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  MST người mua
                </label>
                <input
                  type="text"
                  value={buyerTaxCode}
                  disabled={isRetailNoInvoice}
                  onChange={(e) => {
                    setBuyerTaxCode(e.target.value);
                    if (e.target.value.trim()) setBuyerCccd("");
                  }}
                  placeholder="Để trống nếu dùng CCCD/bán lẻ"
                  className={inputCls}
                />
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  CCCD người mua
                </label>
                <input
                  type="text"
                  value={buyerCccd}
                  disabled={isRetailNoInvoice}
                  onChange={(e) => {
                    setBuyerCccd(e.target.value);
                    if (e.target.value.trim()) setBuyerTaxCode("");
                  }}
                  placeholder="Để trống nếu dùng MST/bán lẻ"
                  className={inputCls}
                />
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Địa chỉ người mua
                </label>
                <input
                  type="text"
                  value={buyerAddress}
                  onChange={(e) => setBuyerAddress(e.target.value)}
                  placeholder="Địa chỉ xuất hóa đơn"
                  className={inputCls}
                />
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Email / Ghi chú
                </label>
                <input
                  type="text"
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder="Ghi chú lệnh xuất thủ công"
                  className={inputCls}
                />
              </div>
            </div>
          </section>

          {/* Khối 3: Danh sách hàng hóa */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2">
            <span className="text-[11px] font-bold uppercase text-sky-800">
              Danh sách hàng hóa / dịch vụ ({lines.length} dòng)
              {selectedCompany && (
                <span className="ml-2 font-normal normal-case text-slate-500">
                  (Tồn kho thuế theo MST {selectedCompany.tax_code}
                  {loadingTaxStock ? " — đang tải..." : ""})
                </span>
              )}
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
                  : `Tìm Mã SP XHĐ hoặc Tên hàng hóa (${formatNumber(invoiceProducts.length)} mã SP XHĐ) để thêm vào lệnh xuất`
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
                    Không tìm thấy mã SP XHĐ phù hợp.
                  </p>
                ) : (
                  visibleProducts.map((prod) => {
                    const taxAvail = taxStockMap.get(prod.code.toUpperCase());
                    return (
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
                            ĐVT: {prod.unit_name || "—"} · VAT:{" "}
                            {prod.vat_rate != null && prod.vat_rate < 0
                              ? "KCT"
                              : `${prod.vat_rate ?? 8}%`}
                          </span>
                        </span>
                        <span
                          className={cn(
                            "shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold",
                            taxAvail == null
                              ? "bg-slate-100 text-slate-500"
                              : taxAvail > 0
                              ? "bg-emerald-50 text-emerald-700"
                              : "bg-red-50 text-red-700"
                          )}
                        >
                          Tồn thuế: {taxAvail == null ? "0" : formatNumber(taxAvail)}
                        </span>
                      </button>
                    );
                  })
                )}
              </div>
            )}
          </div>

          <div className="overflow-x-auto">
            <table className="w-full min-w-[1000px] border-collapse text-left">
              <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                <tr>
                  <th className="w-8 px-2 py-2 text-center">TT</th>
                  <th className="w-[116px] px-2 py-2">Tính chất</th>
                  <th className="w-[110px] px-2 py-2">Mã SP XHĐ</th>
                  <th className="min-w-[190px] px-2 py-2">Tên hàng hóa / dịch vụ</th>
                  <th className="w-[70px] px-2 py-2 text-center">ĐVT</th>
                  <th className="w-[78px] px-2 py-2 text-center">SL</th>
                  <th className="w-[96px] px-2 py-2 text-right">Đơn giá</th>
                  <th className="w-[82px] px-2 py-2 text-right">Chiết khấu</th>
                  <th className="w-[72px] px-2 py-2 text-center">VAT</th>
                  <th className="w-[100px] px-2 py-2 text-right">Thành tiền</th>
                  <th className="w-[78px] px-2 py-2 text-center">Tồn thuế</th>
                  <th className="w-8 px-1 py-2" />
                </tr>
              </thead>
              <tbody className="text-[11px]">
                {lines.length === 0 ? (
                  <tr>
                    <td colSpan={12} className="px-3 py-7 text-center text-xs text-slate-400">
                      Chưa có dòng hàng hóa. Tìm Mã SP XHĐ phía trên để thêm vào lệnh xuất.
                    </td>
                  </tr>
                ) : (
                  lines.map((line, idx) => {
                    const amtBefore = calcLineBeforeTax(line);
                    const taxAvail = line.product_code.trim()
                      ? taxStockMap.get(line.product_code.trim().toUpperCase()) ?? 0
                      : null;
                    const overTax =
                      line.item_type !== "DISCOUNT" &&
                      line.item_type !== "NOTE" &&
                      taxAvail != null &&
                      line.quantity > taxAvail;
                    return (
                      <tr
                        key={line.key}
                        className="border-b border-slate-100 even:bg-amber-50/40 hover:bg-sky-50/50"
                      >
                        <td className="px-2 py-1.5 text-center text-slate-500">{idx + 1}</td>
                        <td className="px-1.5 py-1.5">
                          <select
                            value={line.item_type}
                            onChange={(e) =>
                              updateLine(idx, {
                                item_type: e.target.value as LineItem["item_type"],
                              })
                            }
                            className={inputCls}
                          >
                            {ITEM_TYPES.map((t) => (
                              <option key={t.value} value={t.value}>
                                {t.label}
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
                            placeholder="Tên hàng hóa"
                            className={inputCls}
                          />
                        </td>
                        <td className="px-1.5 py-1.5">
                          <input
                            type="text"
                            value={line.unit_name}
                            onChange={(e) => updateLine(idx, { unit_name: e.target.value })}
                            className={cn(inputCls, "text-center")}
                          />
                        </td>
                        <td className="px-1.5 py-1.5">
                          <input
                            type="number"
                            step="any"
                            value={line.quantity}
                            onChange={(e) =>
                              updateLine(idx, { quantity: Number(e.target.value) || 0 })
                            }
                            className={cn(
                              inputCls,
                              "text-center font-semibold",
                              overTax && "border-red-400 bg-red-50 text-red-700"
                            )}
                          />
                        </td>
                        <td className="px-1.5 py-1.5">
                          <input
                            type="number"
                            step="any"
                            min={0}
                            value={line.unit_price}
                            onChange={(e) =>
                              updateLine(idx, { unit_price: Number(e.target.value) || 0 })
                            }
                            className={cn(inputCls, "text-right")}
                          />
                        </td>
                        <td className="px-1.5 py-1.5">
                          <input
                            type="number"
                            step="any"
                            min={0}
                            value={line.discount_amount}
                            onChange={(e) =>
                              updateLine(idx, { discount_amount: Number(e.target.value) || 0 })
                            }
                            className={cn(inputCls, "text-right")}
                          />
                        </td>
                        <td className="px-1.5 py-1.5">
                          <select
                            value={line.vat_rate}
                            onChange={(e) =>
                              updateLine(idx, { vat_rate: Number(e.target.value) })
                            }
                            className={cn(inputCls, "text-center")}
                          >
                            {VAT_RATES.map((v) => (
                              <option key={v.value} value={v.value}>
                                {v.label}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td className="px-2 py-1.5 text-right font-medium text-slate-700">
                          {formatVNDFull(amtBefore)}
                        </td>
                        <td
                          className={cn(
                            "px-2 py-1.5 text-center font-semibold",
                            taxAvail == null
                              ? "text-slate-400"
                              : overTax
                              ? "text-red-600"
                              : "text-emerald-700"
                          )}
                          title={overTax ? "Số lượng xuất vượt tồn kho thuế của MST này" : undefined}
                        >
                          {taxAvail == null ? "—" : formatNumber(taxAvail)}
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
                    <td colSpan={2} />
                  </tr>
                  <tr>
                    <td colSpan={9} className="px-2 py-1 text-right">
                      Tiền thuế GTGT:
                    </td>
                    <td className="px-2 py-1 text-right text-slate-800">
                      {formatVNDFull(totals.vat)}
                    </td>
                    <td colSpan={2} />
                  </tr>
                  <tr className="text-xs font-bold text-sky-800">
                    <td colSpan={9} className="px-2 py-1.5 text-right">
                      Tổng tiền thanh toán:
                    </td>
                    <td className="px-2 py-1.5 text-right">{formatVNDFull(totals.total)}</td>
                    <td colSpan={2} />
                  </tr>
                </tfoot>
              )}
            </table>
          </div>
        </div>

        {/* Footer Action Bar chuẩn CreateOrderForm */}
        <footer className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <p className="hidden text-[10px] text-slate-500 sm:block">
            Sau khi lưu, lệnh xuất xuất hiện ngay trong danh sách chờ xuất để Xem PDF / Gửi nháp / Phát hành Intrust / Xuất Excel.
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
              disabled={companyId === "" || !buyerName.trim() || lines.length === 0 || submitting}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
            >
              {submitting ? (
                <Loader2 size={13} className="animate-spin" />
              ) : (
                <CheckCircle2 size={13} />
              )}
              {isEditMode ? "Cập nhật lệnh xuất (F9)" : "Lưu lệnh xuất (F9)"}
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
}

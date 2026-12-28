"use client";

import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Building2,
  Calendar,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Download,
  ExternalLink,
  Eye,
  FileSpreadsheet,
  Filter,
  Layers,
  Loader2,
  Package,
  Pencil,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Trash2,
  Users,
  X,
} from "lucide-react";
import Badge from "@/components/ui/Badge";
import CreateManualInvoiceRequestModal, {
  type EditableManualInvoiceRequest,
} from "@/components/sales/CreateManualInvoiceRequestModal";
import {
  API_URL,
  apiFetch,
  clearPayloadIdempotencyKey,
  getOrCreatePayloadIdempotencyKey,
} from "@/lib/api";
import { formatNumber } from "@/lib/format";

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

interface ConsolidatedItem {
  line_number: number;
  product_code: string;
  source_product_code: string;
  product_name: string;
  unit_name: string;
  is_promo: boolean;
  is_registered: boolean;
  is_missing_info?: boolean;
  will_be_excluded?: boolean;
  exclude_reason?: string | null;
  quantity: number;
  unit_price: number;
  discount_amount: number;
  amount_before_tax: number;
  vat_rate: number;
  vat_label?: string;
  vat_amount: number;
  total_amount: number;
  source_unit?: string;
  source_quantity?: number;
  conversion_ratio?: string | null;
  is_converted?: boolean;
  tax_balance_qty?: number | null;
  is_tax_stock_negative?: boolean;
  promotion_code?: string | null;
  promotion_name?: string | null;
}

interface ConsolidatedGroup {
  group_key: string;
  source_type?: "DMS_SYNC" | "MANUAL_ORDER" | "MANUAL_INVOICE";
  source_label?: string;
  manual_request_id?: number | null;
  manual_request_code?: string | null;
  manual_note?: string | null;
  manual_payment_method?: string | null;
  is_valid: boolean;
  validation_errors: string[];
  warnings?: string[];
  missing_flags: string[];
  is_no_invoice_retail?: boolean;
  use_retail_m_template?: boolean;
  retail_template_label?: string | null;
  retail_m_config_id?: number | null;
  retail_m_template_code?: string | null;
  retail_m_series?: string | null;
  retail_m_configured?: boolean;
  eligible_item_count?: number;
  excluded_item_count?: number;
  require_bank_transfer?: boolean;
  export_status?: "PENDING" | "EXPORTED" | "CANCELLED_TAX_STOCK";
  export_invoice_id?: number | null;
  export_invoice_number?: string | null;
  export_provider?: string | null;
  export_provider_status?: string | null;
  export_cancel_reason?: string | null;
  exported_at?: string | null;
  has_tax_stock_shortage?: boolean;
  tax_shortage_reasons?: string[];
  company_invoice_item_mode?: string;
  allocation_source?: "BY_PRODUCT" | "BY_CUSTOMER" | "HYBRID" | "UNASSIGNED";
  company_id: number | null;
  company_code: string;
  company_name: string;
  company_tax_code: string;
  identity_type: "TAX_CODE" | "CITIZEN_ID" | "MISSING_ID";
  identity_value: string;
  buyer_name: string;
  buyer_tax_code: string;
  buyer_citizen_id: string;
  buyer_address: string;
  buyer_email: string;
  buyer_phone: string;
  customer_codes: string[];
  customer_count: number;
  order_numbers: string[];
  order_count: number;
  order_dates?: string[];
  suppliers: string[];
  item_count: number;
  items: ConsolidatedItem[];
  subtotal_before_tax: number;
  vat_amount: number;
  total_payment: number;
}

interface ProviderOption {
  code: string;
  name: string;
  ext: string;
}

interface CompanySummaryOption {
  id: number;
  code: string;
  name: string;
  tax_code: string;
}

interface ReconciliationNonInvoiceItem {
  order_number: string;
  product_code: string;
  product_name: string;
  sale_qty: number;
  promo_qty: number;
  amount: number;
}

interface ReconciliationData {
  is_matched: boolean;
  dms_total_orders: number;
  dms_total_sale_qty: number;
  dms_total_promo_qty: number;
  dms_total_before_tax: number;
  excluded_invoiced_orders: number;
  excluded_invoiced_lines: number;
  excluded_invoiced_sale_qty: number;
  excluded_invoiced_promo_qty: number;
  excluded_invoiced_amount: number;
  excluded_non_invoice_orders: number;
  excluded_non_invoice_lines: number;
  excluded_non_invoice_sale_qty: number;
  excluded_non_invoice_promo_qty: number;
  excluded_non_invoice_amount: number;
  excluded_non_invoice_details: ReconciliationNonInvoiceItem[];
  excluded_other_company_orders: number;
  excluded_other_company_lines: number;
  excluded_other_company_sale_qty: number;
  excluded_other_company_promo_qty: number;
  excluded_other_company_amount: number;
  expected_sale_qty: number;
  expected_promo_qty: number;
  expected_before_tax: number;
  invoice_orders: number;
  invoice_sale_qty: number;
  invoice_promo_qty: number;
  invoice_before_tax: number;
  diff_sale_qty: number;
  diff_promo_qty: number;
  diff_before_tax: number;
}

interface ConsolidationResponse {
  from_date: string;
  to_date: string;
  date_field: string;
  distributor_id: number | null;
  company_allocation_mode?: string;
  invoice_source_mode?: "DMS_ORDER" | "ACTUAL_DELIVERY";
  only_delivered_applied?: boolean;
  default_vat_rate: number;
  summary: {
    total_groups: number;
    valid_groups: number;
    invalid_groups: number;
    exported_groups?: number;
    cancelled_tax_stock_groups?: number;
    pending_groups?: number;
    ready_with_tax_stock_groups?: number;
    shortage_pending_groups?: number;
    total_orders: number;
    total_customers: number;
    total_before_tax: number;
    total_vat: number;
    total_payment: number;
    excluded_non_invoice_lines?: number;
    companies: CompanySummaryOption[];
  };
  reconciliation?: ReconciliationData;
  groups: ConsolidatedGroup[];
  supported_providers: ProviderOption[];
}

interface DmsInvoiceConsolidationPanelProps {
  distributorId: number | null;
  distributorLabel?: string;
}

function formatDateInput(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function formatIsoDateVN(iso: string): string {
  const parts = iso.split("-");
  if (parts.length !== 3) return iso;
  return `${parts[2]}/${parts[1]}/${parts[0]}`;
}

export default function DmsInvoiceConsolidationPanel({
  distributorId,
  distributorLabel,
}: DmsInvoiceConsolidationPanelProps) {
  const dMinus2Str = useMemo(() => {
    const d = new Date();
    d.setDate(d.getDate() - 2);
    return formatDateInput(d);
  }, []);

  const [fromDate, setFromDate] = useState<string>(dMinus2Str);
  const [toDate, setToDate] = useState<string>(dMinus2Str);
  const [dateField, setDateField] = useState<"order_created_date" | "delivery_date">(
    "order_created_date",
  );
  const [companyId, setCompanyId] = useState<string>("ALL");
  const [supplierCode, setSupplierCode] = useState<string>("ALL");
  const [vatRate, setVatRate] = useState<number>(8);
  const [excludeInvoiced, setExcludeInvoiced] = useState<boolean>(false);
  const [allowMissingTaxAsRetail, setAllowMissingTaxAsRetail] = useState<boolean>(false);
  const [excludeShortageItems, setExcludeShortageItems] = useState<boolean>(false);
  const [deliveryFilterMode, setDeliveryFilterMode] = useState<"AUTO" | "DELIVERED" | "ALL">("AUTO");
  const [validityFilter, setValidityFilter] = useState<"ALL" | "VALID" | "INVALID">("ALL");
  const [exportStatusFilter, setExportStatusFilter] = useState<
    "ALL" | "PENDING" | "EXPORTED" | "CANCELLED_TAX_STOCK"
  >("ALL");
  const [sourceFilter, setSourceFilter] = useState<
    "ALL" | "DMS_SYNC" | "MANUAL_ORDER" | "MANUAL_INVOICE"
  >("ALL");
  const [missingFlagFilter, setMissingFlagFilter] = useState<string>("ALL");
  const [restoringIds, setRestoringIds] = useState<Record<number, boolean>>({});
  const [manualModalOpen, setManualModalOpen] = useState<boolean>(false);
  const [editingManualRequest, setEditingManualRequest] =
    useState<EditableManualInvoiceRequest | null>(null);
  const [deletingManualId, setDeletingManualId] = useState<number | null>(null);

  const [companyOptions, setCompanyOptions] = useState<CompanySummaryOption[]>([]);
  const [supplierOptions, setSupplierOptions] = useState<string[]>(["VINAMILK"]);
  const [data, setData] = useState<ConsolidationResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string>("");
  const [message, setMessage] = useState<string>("");

  const [selectedKeys, setSelectedKeys] = useState<string[]>([]);
  const [expandedKeys, setExpandedKeys] = useState<Record<string, boolean>>({});

  // Modal Xuất file HĐĐT
  const [exportModalOpen, setExportModalOpen] = useState<boolean>(false);
  const [reconcileModalOpen, setReconcileModalOpen] = useState<boolean>(false);
  const [provider, setProvider] = useState<string>("VIETTEL");
  const [customNote, setCustomNote] = useState<string>("");
  const [splitByCompany, setSplitByCompany] = useState<boolean>(true);
  const [exporting, setExporting] = useState<boolean>(false);
  const [exportError, setExportError] = useState<string>("");
  const [intrustConfigs, setIntrustConfigs] = useState<
    Array<{
      id: number;
      config_name: string;
      invoice_template_code: string;
      invoice_series: string;
      is_default: boolean;
    }>
  >([]);
  const [selectedIntrustConfigId, setSelectedIntrustConfigId] = useState<string>("AUTO");

  // Nạp danh sách Công ty quản lý của NPP đang chọn
  useEffect(() => {
    const params = new URLSearchParams({ limit: "5000" });
    if (distributorId !== null) params.set("distributor_id", String(distributorId));
    apiFetch(`${API_URL}/companies/?${params.toString()}`)
      .then((r) => (r.ok ? r.json() : []))
      .then((list: Array<Record<string, unknown>>) => {
        const mapped = list.map((c) => ({
          id: Number(c.id),
          code: String(c.code ?? ""),
          name: String(c.name ?? ""),
          tax_code: String(c.tax_code ?? ""),
        }));
        setCompanyOptions(mapped);
        setCompanyId((prev) =>
          prev === "ALL" || mapped.some((c) => String(c.id) === prev) ? prev : "ALL",
        );
      })
      .catch(() => {});
  }, [distributorId]);

  // Nạp danh sách cấu hình mẫu HĐĐT IntrustDSS của NPP đang chọn
  useEffect(() => {
    const params = new URLSearchParams();
    if (distributorId !== null) params.set("distributor_id", String(distributorId));
    apiFetch(`${API_URL}/einvoice/invoice-configs?${params.toString()}`)
      .then((r) => (r.ok ? r.json() : []))
      .then((list: Array<Record<string, unknown>>) => {
        const mapped = list
          .filter(
            (item) =>
              String(item.provider ?? "").toUpperCase() === "INTRUST" &&
              String(item.status ?? "active").toLowerCase() === "active",
          )
          .map((item) => ({
            id: Number(item.id),
            config_name: String(item.config_name ?? ""),
            invoice_template_code: String(item.invoice_template_code ?? ""),
            invoice_series: String(item.invoice_series ?? ""),
            is_default: Boolean(item.is_default),
          }));
        setIntrustConfigs(mapped);
        setSelectedIntrustConfigId((prev) =>
          prev === "AUTO" || mapped.some((c) => String(c.id) === prev) ? prev : "AUTO",
        );
      })
      .catch(() => {});
  }, [distributorId]);

  // Nạp danh sách Nhà cung cấp của NPP đang chọn
  useEffect(() => {
    const params = new URLSearchParams();
    if (distributorId !== null) params.set("distributor_id", String(distributorId));
    apiFetch(`${API_URL}/einvoice/supplier-configs?${params.toString()}`)
      .then((r) => (r.ok ? r.json() : []))
      .then((list: Array<Record<string, unknown>>) => {
        const codes = new Set<string>(["VINAMILK"]);
        for (const item of list) {
          const code = String(item.supplier_code ?? "").trim().toUpperCase();
          if (code) codes.add(code);
        }
        const sorted = Array.from(codes).sort();
        setSupplierOptions(sorted);
        setSupplierCode((prev) => (prev === "ALL" || sorted.includes(prev) ? prev : "ALL"));
      })
      .catch(() => {});
  }, [distributorId]);

  const fetchConsolidation = useCallback(async () => {
    setLoading(true);
    setError("");
    setMessage("");
    try {
      const params = new URLSearchParams({
        from_date: fromDate,
        to_date: toDate,
        date_field: dateField,
        default_vat_rate: String(vatRate),
        exclude_invoiced: String(excludeInvoiced),
        allow_missing_tax_as_retail: String(allowMissingTaxAsRetail),
        exclude_shortage_items: String(excludeShortageItems),
      });
      if (distributorId !== null) params.set("distributor_id", String(distributorId));
      if (companyId !== "ALL") params.set("company_id", companyId);
      if (supplierCode !== "ALL") params.set("supplier_code", supplierCode);
      if (deliveryFilterMode === "DELIVERED") params.set("only_delivered", "true");
      else if (deliveryFilterMode === "ALL") params.set("only_delivered", "false");

      const res = await apiFetch(`${API_URL}/einvoice/dms-consolidation?${params.toString()}`);
      const rawText = await res.text();
      let payload: Record<string, unknown> | null = null;
      try {
        payload = rawText ? (JSON.parse(rawText) as Record<string, unknown>) : null;
      } catch {
        payload = null;
      }
      if (!res.ok) {
        const detail =
          (payload && typeof payload.detail === "string" ? payload.detail : "") ||
          (res.status === 504
            ? "Máy chủ phản hồi quá chậm (504 Gateway Timeout). Vui lòng thử thu hẹp khoảng ngày hoặc bấm Làm mới."
            : res.status === 502 || res.status === 503
              ? "Hệ thống đang khởi động lại hoặc quá tải tạm thời. Vui lòng thử lại sau vài giây."
              : rawText?.slice(0, 200) || `Không thể tổng hợp đơn hàng DMS (HTTP ${res.status}).`);
        throw new Error(detail);
      }
      if (!payload) {
        throw new Error("Phản hồi từ máy chủ không hợp lệ.");
      }
      const typed = payload as unknown as ConsolidationResponse;
      setData(typed);
      // Tự động tích chọn tất cả các nhóm hợp lệ đang Chờ xuất (không tích nhóm đã xuất / đã hủy)
      setSelectedKeys(
        typed.groups
          .filter((g) => g.is_valid && (g.export_status || "PENDING") === "PENDING")
          .map((g) => g.group_key),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi khi tổng hợp đơn hàng DMS.");
    } finally {
      setLoading(false);
    }
  }, [fromDate, toDate, dateField, vatRate, excludeInvoiced, allowMissingTaxAsRetail, excludeShortageItems, deliveryFilterMode, distributorId, companyId, supplierCode]);

  useEffect(() => {
    void fetchConsolidation();
  }, [fetchConsolidation]);

  function applyQuickRange(kind: "d2" | "today" | "yesterday" | "7days" | "month") {
    const now = new Date();
    if (kind === "d2") {
      const d2 = new Date(now);
      d2.setDate(d2.getDate() - 2);
      const s = formatDateInput(d2);
      setFromDate(s);
      setToDate(s);
    } else if (kind === "today") {
      const s = formatDateInput(now);
      setFromDate(s);
      setToDate(s);
    } else if (kind === "yesterday") {
      const y = new Date(now);
      y.setDate(y.getDate() - 1);
      const s = formatDateInput(y);
      setFromDate(s);
      setToDate(s);
    } else if (kind === "7days") {
      const past = new Date(now);
      past.setDate(past.getDate() - 6);
      setFromDate(formatDateInput(past));
      setToDate(formatDateInput(now));
    } else {
      const first = new Date(now.getFullYear(), now.getMonth(), 1);
      setFromDate(formatDateInput(first));
      setToDate(formatDateInput(now));
    }
  }

  const missingFlagCounts = useMemo(() => {
    const counts: Record<string, number> = {
      CUSTOMER: 0,
      TAX_OR_CCCD: 0,
      BOTH_TAX_AND_CCCD: 0,
      COMPANY: 0,
      INVOICE_PRODUCT: 0,
      PRODUCT: 0,
    };
    if (!data) return counts;
    for (const g of data.groups) {
      for (const flag of g.missing_flags || []) {
        counts[flag] = (counts[flag] || 0) + 1;
      }
    }
    return counts;
  }, [data]);

  const sourceCounts = useMemo(() => {
    const counts = { DMS_SYNC: 0, MANUAL_ORDER: 0, MANUAL_INVOICE: 0 };
    if (!data) return counts;
    for (const g of data.groups) {
      const st = g.source_type || "DMS_SYNC";
      if (st in counts) counts[st as keyof typeof counts] += 1;
    }
    return counts;
  }, [data]);

  const visibleGroups = useMemo(() => {
    if (!data) return [];
    let list = data.groups;
    if (validityFilter === "VALID") list = list.filter((g) => g.is_valid);
    else if (validityFilter === "INVALID") list = list.filter((g) => !g.is_valid);
    if (exportStatusFilter !== "ALL") {
      list = list.filter((g) => (g.export_status || "PENDING") === exportStatusFilter);
    }
    if (sourceFilter !== "ALL") {
      list = list.filter((g) => (g.source_type || "DMS_SYNC") === sourceFilter);
    }
    if (missingFlagFilter !== "ALL") {
      list = list.filter((g) => (g.missing_flags || []).includes(missingFlagFilter));
    }
    return list;
  }, [data, validityFilter, exportStatusFilter, sourceFilter, missingFlagFilter]);

  async function handleDeleteManualRequest(reqId: number, reqCode: string) {
    if (!window.confirm(`Xóa lệnh xuất hóa đơn thủ công ${reqCode}?`)) return;
    setDeletingManualId(reqId);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/einvoice/manual-invoice-requests/${reqId}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        const payload = (await res.json().catch(() => ({}))) as { detail?: string };
        throw new Error(payload.detail || "Không thể xóa lệnh xuất hóa đơn thủ công.");
      }
      setMessage(`Đã xóa lệnh xuất hóa đơn thủ công ${reqCode}.`);
      await fetchConsolidation();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi khi xóa lệnh xuất hóa đơn thủ công.");
    } finally {
      setDeletingManualId(null);
    }
  }

  const validGroups = useMemo(
    () =>
      data
        ? data.groups.filter((g) => g.is_valid && (g.export_status || "PENDING") === "PENDING")
        : [],
    [data],
  );

  const selectedGroups = useMemo(
    () =>
      data
        ? data.groups.filter(
            (g) =>
              selectedKeys.includes(g.group_key) &&
              g.is_valid &&
              (g.export_status || "PENDING") === "PENDING",
          )
        : [],
    [data, selectedKeys],
  );

  const selectedReadyGroups = useMemo(
    () => selectedGroups.filter((g) => !g.has_tax_stock_shortage),
    [selectedGroups],
  );

  const selectedShortageGroups = useMemo(
    () => selectedGroups.filter((g) => Boolean(g.has_tax_stock_shortage)),
    [selectedGroups],
  );

  const selectedReadyTotalPayment = useMemo(
    () => selectedReadyGroups.reduce((sum, g) => sum + g.total_payment, 0),
    [selectedReadyGroups],
  );

  const selectedShortageTotalPayment = useMemo(
    () => selectedShortageGroups.reduce((sum, g) => sum + g.total_payment, 0),
    [selectedShortageGroups],
  );

  const selectedCompaniesCount = useMemo(() => {
    const set = new Set(selectedGroups.map((g) => g.company_code || "NONE"));
    return set.size;
  }, [selectedGroups]);

  const selectedTotalPayment = useMemo(
    () => selectedGroups.reduce((sum, g) => sum + g.total_payment, 0),
    [selectedGroups],
  );

  function toggleGroup(key: string) {
    setSelectedKeys((prev) =>
      prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key],
    );
  }

  function toggleSelectAllValid() {
    if (selectedKeys.length === validGroups.length && validGroups.length > 0) {
      setSelectedKeys([]);
    } else {
      setSelectedKeys(validGroups.map((g) => g.group_key));
    }
  }

  function toggleExpand(key: string) {
    setExpandedKeys((prev) => ({ ...prev, [key]: !prev[key] }));
  }

  async function handleExportFile() {
    if (selectedGroups.length === 0) {
      setExportError("Chưa có nhóm hóa đơn hợp lệ (chờ xuất) nào được chọn.");
      return;
    }
    setExporting(true);
    setExportError("");
    setMessage("");
    try {
      const res = await apiFetch(`${API_URL}/einvoice/dms-consolidation/export-batch`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          from_date: fromDate,
          to_date: toDate,
          date_field: dateField,
          distributor_id: distributorId,
          company_id: companyId !== "ALL" ? Number(companyId) : null,
          supplier_code: supplierCode !== "ALL" ? supplierCode : null,
          default_vat_rate: vatRate,
          exclude_invoiced: false,
          allow_missing_tax_as_retail: allowMissingTaxAsRetail,
          exclude_shortage_items: excludeShortageItems,
          only_delivered:
            deliveryFilterMode === "DELIVERED"
              ? true
              : deliveryFilterMode === "ALL"
              ? false
              : null,
          group_keys: selectedGroups.map((g) => g.group_key),
          provider,
          custom_note: customNote.trim(),
          split_by_company: splitByCompany,
        }),
      });
      const result = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(result.detail || "Không thể xuất file hóa đơn điện tử.");
      }

      const exportedCount = Number(result.exported_count || 0);
      const cancelledCount = Number(result.cancelled_count || 0);
      const excludedItemsTotal = Number(result.excluded_items_total || 0);
      const retailMCount = Number(result.retail_m_exported_count || 0);
      const batchId = String(result.batch_id || "");

      if (result.has_file && batchId) {
        const dlRes = await apiFetch(
          `${API_URL}/einvoice/dms-consolidation/export-batch/${encodeURIComponent(batchId)}/download`,
        );
        if (!dlRes.ok) {
          throw new Error("Đã chốt trạng thái xuất nhưng không thể tải file Excel.");
        }
        const disp = dlRes.headers.get("Content-Disposition") || "";
        const match = disp.match(/filename="?([^"]+)"?/i);
        const ext = provider === "VIETTEL" ? "xls" : "xlsx";
        const fallbackName =
          String(result.filename || "") ||
          `HD_${provider}_${fromDate}_${toDate}.${selectedCompaniesCount > 1 && splitByCompany ? "zip" : ext}`;
        const filename = match?.[1] || fallbackName;

        const blob = await dlRes.blob();
        const url = window.URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        window.URL.revokeObjectURL(url);
      }

      setExportModalOpen(false);
      // Tắt ẩn đơn đã xuất để kế toán thấy ngay cả 2 trạng thái Đã xuất & Đã hủy trên bảng
      if (excludeInvoiced) {
        setExcludeInvoiced(false);
      } else {
        await fetchConsolidation();
      }
      const summaryParts: string[] = [];
      if (exportedCount > 0) {
        summaryParts.push(
          `Đã xuất Excel thành công ${exportedCount} hóa đơn (${formatNumber(Number(result.exported_total_payment || 0))}) → trạng thái "Đã xuất hóa đơn"`,
        );
      }
      if (retailMCount > 0) {
        summaryParts.push(`trong đó ${retailMCount} HĐ xuất theo Mẫu bán lẻ Mẫu M`);
      }
      if (excludedItemsTotal > 0) {
        summaryParts.push(`đã loại bỏ ${excludedItemsTotal} dòng SP thiếu thông tin / thiếu tồn thuế`);
      }
      if (cancelledCount > 0) {
        summaryParts.push(
          `${cancelledCount} hóa đơn thiếu tồn kho thuế → chuyển trạng thái "Đã hủy (Thiếu tồn thuế)"`,
        );
      }
      setMessage(summaryParts.join(" · ") || "Đã hoàn tất xử lý đợt xuất Excel HĐĐT.");
    } catch (err) {
      setExportError(err instanceof Error ? err.message : "Lỗi khi xuất file HĐĐT.");
    } finally {
      setExporting(false);
    }
  }

  async function handleRestoreCancelled(invoiceId: number) {
    setRestoringIds((prev) => ({ ...prev, [invoiceId]: true }));
    setError("");
    setMessage("");
    try {
      const res = await apiFetch(`${API_URL}/einvoice/dms-consolidation/restore-cancelled`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          invoice_ids: [invoiceId],
          distributor_id: distributorId,
        }),
      });
      const payload = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(payload.detail || "Không thể khôi phục hóa đơn.");
      }
      await fetchConsolidation();
      setMessage(payload.message || "Đã khôi phục hóa đơn về trạng thái Chờ xuất.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi khi khôi phục hóa đơn.");
    } finally {
      setRestoringIds((prev) => {
        const next = { ...prev };
        delete next[invoiceId];
        return next;
      });
    }
  }

  async function handleIntrustIssue(publishImmediately: boolean) {
    if (selectedGroups.length === 0) {
      setError("Chưa có nhóm hóa đơn hợp lệ nào được chọn.");
      return;
    }
    if (
      publishImmediately &&
      !window.confirm(
        `Xác nhận PHÁT HÀNH TRỰC TIẾP ${selectedGroups.length} hóa đơn sang cổng IntrustDSS (sẽ cấp số hóa đơn và gửi CQT)?`,
      )
    ) {
      return;
    }
    setExporting(true);
    setError("");
    setMessage("");
    try {
      const intrustPayload = {
        from_date: fromDate,
        to_date: toDate,
        date_field: dateField,
        distributor_id: distributorId,
        company_id: companyId !== "ALL" ? Number(companyId) : null,
        supplier_code: supplierCode !== "ALL" ? supplierCode : null,
        default_vat_rate: vatRate,
        exclude_invoiced: excludeInvoiced,
        allow_missing_tax_as_retail: allowMissingTaxAsRetail,
        exclude_shortage_items: excludeShortageItems,
        only_delivered:
          deliveryFilterMode === "DELIVERED"
            ? true
            : deliveryFilterMode === "ALL"
            ? false
            : null,
        group_keys: selectedGroups.map((g) => g.group_key),
        invoice_config_id: selectedIntrustConfigId !== "AUTO" ? Number(selectedIntrustConfigId) : null,
        publish_immediately: publishImmediately,
        custom_note: customNote.trim(),
      };
      const idempotencyKey = getOrCreatePayloadIdempotencyKey("intrust-issue", intrustPayload);
      const res = await apiFetch(`${API_URL}/einvoice/dms-consolidation/intrust-issue`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": idempotencyKey,
        },
        body: JSON.stringify(intrustPayload),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || "Không thể gửi hóa đơn sang IntrustDSS.");
      }
      clearPayloadIdempotencyKey("intrust-issue");
      const actionLabel = publishImmediately ? "phát hành trực tiếp" : "gửi nháp";
      const failNote =
        data.failed_count > 0
          ? ` (${data.failed_count} nhóm lỗi: ${(data.results || [])
              .filter((r: { success?: boolean }) => !r.success)
              .map((r: { buyer_name?: string; error?: string }) => `${r.buyer_name}: ${r.error}`)
              .join(" | ")})`
          : "";
      setMessage(
        `Đã ${actionLabel} thành công ${data.issued_count ?? 0}/${selectedGroups.length} hóa đơn sang IntrustDSS${failNote}. Xem chi tiết ở tab Lịch Sử Hóa Đơn Đã Phát Hành.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi khi gửi hóa đơn sang IntrustDSS.");
    } finally {
      setExporting(false);
    }
  }

  async function handleIntrustPreview() {
    if (selectedGroups.length === 0) {
      setError("Vui lòng chọn ít nhất 1 nhóm hóa đơn hợp lệ để xem trước PDF IntrustDSS.");
      return;
    }
    setExporting(true);
    setError("");
    setMessage("");
    try {
      const targetGroup = selectedGroups[0];
      const res = await apiFetch(`${API_URL}/einvoice/dms-consolidation/intrust-preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          from_date: fromDate,
          to_date: toDate,
          date_field: dateField,
          distributor_id: distributorId,
          company_id: companyId !== "ALL" ? Number(companyId) : null,
          supplier_code: supplierCode !== "ALL" ? supplierCode : null,
          default_vat_rate: vatRate,
          exclude_invoiced: excludeInvoiced,
          allow_missing_tax_as_retail: allowMissingTaxAsRetail,
          exclude_shortage_items: excludeShortageItems,
          only_delivered:
            deliveryFilterMode === "DELIVERED"
              ? true
              : deliveryFilterMode === "ALL"
              ? false
              : null,
          group_keys: [targetGroup.group_key],
          invoice_config_id: selectedIntrustConfigId !== "AUTO" ? Number(selectedIntrustConfigId) : null,
          publish_immediately: false,
          custom_note: customNote.trim(),
        }),
      });
      const resData = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(resData.detail || "Không thể xem trước PDF hóa đơn từ IntrustDSS.");
      }
      const b64 = String(resData.file_content || "").replace(/^data:application\/pdf;base64,/, "");
      const binary = window.atob(b64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) {
        bytes[i] = binary.charCodeAt(i);
      }
      const blob = new Blob([bytes], { type: "application/pdf" });
      const blobUrl = URL.createObjectURL(blob);
      window.open(blobUrl, "_blank", "noopener,noreferrer");
      setMessage(
        `Đã mở bản xem trước PDF IntrustDSS (${resData.file_name || "invoice_preview.pdf"}) cho "${targetGroup.buyer_name}".`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi khi xem trước PDF IntrustDSS.");
    } finally {
      setExporting(false);
    }
  }

  const providers: ProviderOption[] = data?.supported_providers?.length
    ? data.supported_providers
    : [
        { code: "VIETTEL", name: "Viettel S-Invoice (Mẫu C26TTD .xls)", ext: "xls" },
        { code: "MISA", name: "MISA meInvoice (Mẫu nhập khẩu .xlsx)", ext: "xlsx" },
        { code: "VNPT", name: "VNPT Invoice (Mẫu nhập khẩu .xlsx)", ext: "xlsx" },
        { code: "EASYINVOICE", name: "EasyInvoice (Mẫu nhập khẩu .xlsx)", ext: "xlsx" },
      ];

  return (
    <div className="space-y-4">
      {/* Khung bộ lọc chuẩn CreateOrderForm */}
      <div className="border border-slate-400 bg-white shadow-sm">
        <div className="bg-[#14263d] px-3 py-2 text-white flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Calendar size={16} className="text-red-500" />
            <span className="text-xs font-bold uppercase tracking-wide">
              Tổng hợp đơn hàng DMS & Tự động gom Hóa đơn theo MST / CCCD & Công ty quản lý
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            {(
              [
                ["d2", "D-2"],
                ["today", "Hôm nay"],
                ["yesterday", "Hôm qua"],
                ["7days", "7 ngày"],
                ["month", "Tháng này"],
              ] as const
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => applyQuickRange(k)}
                className="rounded bg-white/10 hover:bg-white/20 px-2 py-0.5 text-[10px] font-semibold text-white transition-colors"
              >
                {lbl}
              </button>
            ))}
          </div>
        </div>

        <div className="px-3 py-2 grid gap-x-2.5 gap-y-2 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-7 items-end">
          <div>
            <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
              Từ ngày
            </label>
            <input
              type="date"
              value={fromDate}
              onChange={(e) => setFromDate(e.target.value)}
              className={inputCls}
            />
          </div>

          <div>
            <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
              Đến ngày
            </label>
            <input
              type="date"
              value={toDate}
              onChange={(e) => setToDate(e.target.value)}
              className={inputCls}
            />
          </div>

          <div>
            <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
              Tiêu chí ngày lọc
            </label>
            <select
              value={dateField}
              onChange={(e) =>
                setDateField(e.target.value as "order_created_date" | "delivery_date")
              }
              className={inputCls}
            >
              <option value="order_created_date">Ngày tạo đơn DMS</option>
              <option value="delivery_date">Ngày giao hàng</option>
            </select>
          </div>

          <div>
            <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
              Công ty quản lý
            </label>
            <select
              value={companyId}
              onChange={(e) => setCompanyId(e.target.value)}
              className={inputCls}
            >
              <option value="ALL">Tất cả công ty ({companyOptions.length})</option>
              {companyOptions.map((c) => (
                <option key={c.id} value={String(c.id)}>
                  {c.code} · {c.name}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
              Nhà cung cấp
            </label>
            <select
              value={supplierCode}
              onChange={(e) => setSupplierCode(e.target.value)}
              className={inputCls}
            >
              <option value="ALL">Tất cả NCC ({supplierOptions.length})</option>
              {supplierOptions.map((sup) => (
                <option key={sup} value={sup}>
                  {sup}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
              Giao hàng
            </label>
            <select
              value={deliveryFilterMode}
              onChange={(e) =>
                setDeliveryFilterMode(e.target.value as "AUTO" | "DELIVERED" | "ALL")
              }
              className={inputCls}
              title={`Chế độ NPP hiện tại: ${data?.invoice_source_mode === "ACTUAL_DELIVERY" ? "Chỉ đơn đã giao" : "Tất cả đơn DMS"}`}
            >
              <option value="AUTO">Theo cấu hình NPP</option>
              <option value="DELIVERED">Đã giao thành công</option>
              <option value="ALL">Tất cả đơn</option>
            </select>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void fetchConsolidation()}
              disabled={loading}
              className="w-full inline-flex items-center justify-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:bg-sky-800/70 disabled:text-sky-100 disabled:cursor-wait"
            >
              {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
              Tổng hợp dữ liệu
            </button>
          </div>
        </div>

        <div className="border-t border-slate-200 bg-slate-50 px-3 py-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px]">
          <label className="inline-flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={excludeInvoiced}
              onChange={(e) => setExcludeInvoiced(e.target.checked)}
              className="rounded border-slate-300 text-sky-600 focus:ring-sky-500"
            />
            Chỉ lấy các đơn hàng DMS <strong>chưa xuất hóa đơn</strong>
          </label>
          <label className="inline-flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={allowMissingTaxAsRetail}
              onChange={(e) => {
                const checked = e.target.checked;
                setAllowMissingTaxAsRetail(checked);
                if (
                  checked &&
                  (missingFlagFilter === "TAX_OR_CCCD" || missingFlagFilter === "CUSTOMER")
                ) {
                  setValidityFilter("ALL");
                }
              }}
              className="rounded border-slate-300 text-sky-600 focus:ring-sky-500"
            />
            Cho phép xuất KH <strong>Chưa ĐK / Thiếu MST-CCCD</strong> theo{" "}
            <strong>Mẫu bán lẻ Mẫu M</strong>
          </label>
          <label className="inline-flex items-center gap-1.5 text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={excludeShortageItems}
              onChange={(e) => setExcludeShortageItems(e.target.checked)}
              className="rounded border-slate-300 text-amber-600 focus:ring-amber-500"
            />
            <strong>Loại bỏ SP thiếu thông tin / thiếu tồn thuế</strong> (vẫn xuất các SP còn lại)
          </label>
          <div className="flex items-center gap-2">
            <span className="text-slate-500 flex items-center gap-1">
              <Filter size={12} /> Trạng thái hồ sơ:
            </span>
            {(
              [
                ["ALL", `Tất cả (${data?.summary.total_groups ?? 0})`],
                ["VALID", `Đủ điều kiện (${data?.summary.valid_groups ?? 0})`],
                ["INVALID", `Thiếu thông tin (${data?.summary.invalid_groups ?? 0})`],
              ] as const
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => {
                  setValidityFilter(k);
                  if (k === "VALID") setMissingFlagFilter("ALL");
                }}
                className={`rounded px-2 py-0.5 text-[10px] font-semibold transition-colors ${
                  validityFilter === k
                    ? "bg-[#14263d] text-white"
                    : "bg-white border border-slate-300 text-slate-600 hover:bg-slate-100"
                }`}
              >
                {lbl}
              </button>
            ))}
            <select
              value={missingFlagFilter}
              onChange={(e) => {
                const val = e.target.value;
                setMissingFlagFilter(val);
                if (
                  (val === "TAX_OR_CCCD" || val === "CUSTOMER") &&
                  allowMissingTaxAsRetail
                ) {
                  setValidityFilter("ALL");
                } else if (val !== "ALL" && validityFilter === "VALID") {
                  setValidityFilter("INVALID");
                }
              }}
              aria-label="Lọc theo điều kiện thiếu"
              className={`rounded border px-2 py-0.5 text-[10px] font-semibold focus:border-sky-500 focus:outline-none ${
                missingFlagFilter !== "ALL"
                  ? "border-red-400 bg-red-50 text-red-800"
                  : "border-slate-300 bg-white text-slate-700"
              }`}
            >
              <option value="ALL">Lọc điều kiện thiếu: Tất cả</option>
              <option value="CUSTOMER">
                Chưa đăng ký KH ({missingFlagCounts.CUSTOMER})
              </option>
              <option value="TAX_OR_CCCD">
                Thiếu MST / CCCD ({missingFlagCounts.TAX_OR_CCCD})
              </option>
              <option value="BOTH_TAX_AND_CCCD">
                Trùng cả MST &amp; CCCD ({missingFlagCounts.BOTH_TAX_AND_CCCD})
              </option>
              <option value="COMPANY">
                Thiếu Công ty quản lý ({missingFlagCounts.COMPANY})
              </option>
              <option value="INVOICE_PRODUCT">
                Chưa gán Sản phẩm XHĐ ({missingFlagCounts.INVOICE_PRODUCT})
              </option>
              <option value="PRODUCT">
                SP chưa đăng ký danh mục ({missingFlagCounts.PRODUCT})
              </option>
            </select>
          </div>
        </div>
      </div>

      {error && (
        <div className="rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-700 flex items-center gap-2">
          <AlertTriangle size={15} /> {error}
        </div>
      )}
      {message && (
        <div className="rounded border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs text-emerald-700 flex items-center gap-2">
          <CheckCircle2 size={15} /> {message}
        </div>
      )}

      {/* Cảnh báo bắt buộc đăng ký thông tin trước khi xuất (compact & actionable) */}
      {data && data.summary.invalid_groups > 0 && (() => {
        const issueChips: { key: string; label: string; count: number; href: string }[] = [
          { key: "CUSTOMER", label: "Chưa ĐK KH", count: missingFlagCounts.CUSTOMER, href: "/customers" },
          { key: "TAX_OR_CCCD", label: "Thiếu MST/CCCD", count: missingFlagCounts.TAX_OR_CCCD, href: "/customers" },
          { key: "BOTH_TAX_AND_CCCD", label: "Trùng MST & CCCD", count: missingFlagCounts.BOTH_TAX_AND_CCCD, href: "/customers" },
          { key: "COMPANY", label: "Thiếu Cty quản lý", count: missingFlagCounts.COMPANY, href: "/customers/companies" },
          { key: "INVOICE_PRODUCT", label: "Chưa gán SP XHĐ", count: missingFlagCounts.INVOICE_PRODUCT, href: "/products/company-management" },
          { key: "PRODUCT", label: "SP chưa ĐK DM", count: missingFlagCounts.PRODUCT, href: "/products" },
        ].filter((item) => item.count > 0);

        return (
          <div className="rounded border border-amber-300/90 bg-amber-50/80 px-3 py-1.5 text-xs text-amber-950 dark:border-amber-500/35 dark:bg-amber-950/25 dark:text-amber-100">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex items-center gap-1.5">
                  <ShieldAlert size={15} className="shrink-0 text-amber-600 dark:text-amber-400" />
                  <span className="font-bold text-amber-900 dark:text-amber-200">
                    {data.summary.invalid_groups} nhóm chưa đủ điều kiện xuất
                  </span>
                </div>
                {issueChips.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    {issueChips.map((chip) => {
                      const isActive = validityFilter === "INVALID" && missingFlagFilter === chip.key;
                      return (
                        <button
                          key={chip.key}
                          type="button"
                          onClick={() => {
                            setValidityFilter("INVALID");
                            setMissingFlagFilter(isActive ? "ALL" : chip.key);
                          }}
                          className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-medium transition-colors ${
                            isActive
                              ? "border-amber-600 bg-amber-600 text-white shadow-sm"
                              : "border-amber-300/90 bg-white/90 text-amber-900 hover:border-amber-500 hover:bg-amber-100/70 dark:border-amber-500/35 dark:bg-slate-900/70 dark:text-amber-200 dark:hover:bg-amber-900/40"
                          }`}
                        >
                          <span>{chip.label}</span>
                          <span
                            className={`rounded-full px-1.5 text-[10px] font-bold ${
                              isActive
                                ? "bg-white/20 text-white"
                                : "bg-amber-200/80 text-amber-950 dark:bg-amber-500/25 dark:text-amber-200"
                            }`}
                          >
                            {chip.count}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => {
                    setValidityFilter("INVALID");
                    setMissingFlagFilter("ALL");
                  }}
                  className={`rounded border px-2 py-0.5 text-[11px] font-semibold transition-colors ${
                    validityFilter === "INVALID" && missingFlagFilter === "ALL"
                      ? "border-amber-600 bg-amber-600 text-white"
                      : "border-amber-400/80 bg-white/80 text-amber-900 hover:bg-amber-100 dark:border-amber-500/40 dark:bg-slate-900/60 dark:text-amber-200 dark:hover:bg-amber-900/40"
                  }`}
                >
                  Lọc tất cả ({data.summary.invalid_groups})
                </button>
                <span className="text-amber-400/60">|</span>
                <Link
                  href="/customers"
                  className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium text-amber-900 hover:bg-amber-200/60 dark:text-amber-200 dark:hover:bg-amber-900/40"
                >
                  <Users size={11} /> Khách hàng <ExternalLink size={10} />
                </Link>
                <Link
                  href="/customers/companies"
                  className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium text-amber-900 hover:bg-amber-200/60 dark:text-amber-200 dark:hover:bg-amber-900/40"
                >
                  <Building2 size={11} /> Công ty <ExternalLink size={10} />
                </Link>
                <Link
                  href="/products/company-management"
                  className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium text-amber-900 hover:bg-amber-200/60 dark:text-amber-200 dark:hover:bg-amber-900/40"
                >
                  <Package size={11} /> SP DMS <ExternalLink size={10} />
                </Link>
                <Link
                  href="/products/invoice-products"
                  className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium text-amber-900 hover:bg-amber-200/60 dark:text-amber-200 dark:hover:bg-amber-900/40"
                >
                  <Package size={11} /> SP XHĐ <ExternalLink size={10} />
                </Link>
              </div>
            </div>
          </div>
        );
      })()}

      {/* KPI tóm tắt */}
      {data && (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-2">
          <div className="rounded border border-slate-300 bg-white px-3 py-1.5">
            <p className="text-[10px] font-semibold uppercase text-slate-500">Hóa đơn dự kiến sau gom</p>
            <p className="text-base font-bold text-slate-900">
              {data.summary.total_groups}{" "}
              <span className="text-xs font-semibold text-emerald-600">
                ({data.summary.valid_groups} hợp lệ)
              </span>
            </p>
          </div>
          <div className="rounded border border-slate-300 bg-white px-3 py-1.5">
            <p className="text-[10px] font-semibold uppercase text-slate-500">Đơn DMS & Mã KH đã gom</p>
            <p className="text-base font-bold text-sky-700">
              {data.summary.total_orders} đơn{" "}
              <span className="text-xs font-normal text-slate-500">
                / {data.summary.total_customers} mã KH
              </span>
            </p>
          </div>
          <div className="rounded border border-slate-300 bg-white px-3 py-1.5">
            <p className="text-[10px] font-semibold uppercase text-slate-500">Tiền hàng trước thuế</p>
            <p className="text-base font-bold text-slate-800">
              {formatNumber(data.summary.total_before_tax)}
            </p>
          </div>
          <div className="rounded border border-slate-300 bg-white px-3 py-1.5">
            <p className="text-[10px] font-semibold uppercase text-slate-500">Tổng thanh toán (gồm VAT)</p>
            <p className="text-base font-bold text-emerald-700">
              {formatNumber(data.summary.total_payment)}
            </p>
          </div>
        </div>
      )}

      {/* Thanh Đối soát DMS <-> HĐĐT (Compact 1-line subtle strip) */}
      {data?.reconciliation && (
        <div
          className={`flex flex-wrap items-center justify-between gap-2 rounded border px-3 py-1.5 text-xs ${
            data.reconciliation.is_matched
              ? "border-emerald-300 bg-emerald-50/90 text-emerald-900 dark:border-emerald-500/40 dark:bg-emerald-950/35 dark:text-emerald-200"
              : "border-red-300 bg-red-50/90 text-red-900 dark:border-red-500/40 dark:bg-red-950/35 dark:text-red-200"
          }`}
        >
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5">
            {data.reconciliation.is_matched ? (
              <span className="inline-flex items-center gap-1 font-bold text-emerald-700 dark:text-emerald-300">
                <CheckCircle2 size={14} className="shrink-0 text-emerald-600 dark:text-emerald-400" />
                Đối soát DMS ↔ HĐĐT: Khớp 100%
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 font-bold text-red-700 dark:text-red-300">
                <AlertTriangle size={14} className="shrink-0 text-red-600 dark:text-red-400" />
                Lệch đối soát DMS ↔ HĐĐT (Tiền: {formatNumber(data.reconciliation.diff_before_tax)} · SL bán:{" "}
                {formatNumber(data.reconciliation.diff_sale_qty)} · SL KM: {formatNumber(data.reconciliation.diff_promo_qty)})
              </span>
            )}
            <span className="text-[11px] opacity-90">
              DMS gốc: <strong>{data.reconciliation.dms_total_orders}</strong> đơn ({formatNumber(data.reconciliation.dms_total_before_tax)})
              {" · "}HĐĐT: <strong>{data.reconciliation.invoice_orders}</strong> đơn ({formatNumber(data.reconciliation.invoice_before_tax)})
              {data.reconciliation.excluded_non_invoice_lines > 0 && (
                <>
                  {" · "}Loại trừ hợp lệ SP không XHĐ:{" "}
                  <strong>{data.reconciliation.excluded_non_invoice_lines}</strong> dòng (
                  {formatNumber(data.reconciliation.excluded_non_invoice_amount)})
                </>
              )}
              {data.reconciliation.excluded_invoiced_orders > 0 && (
                <>
                  {" · "}Đã xuất HĐ trước đó:{" "}
                  <strong>{data.reconciliation.excluded_invoiced_orders}</strong> đơn
                </>
              )}
            </span>
          </div>
          <button
            type="button"
            onClick={() => setReconcileModalOpen(true)}
            className={`inline-flex shrink-0 items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-semibold transition-colors ${
              data.reconciliation.is_matched
                ? "border-emerald-400/80 bg-white/80 text-emerald-800 hover:bg-emerald-100 dark:border-emerald-500/40 dark:bg-emerald-900/40 dark:text-emerald-200 dark:hover:bg-emerald-900/70"
                : "border-red-400/80 bg-white/80 text-red-800 hover:bg-red-100 dark:border-red-500/40 dark:bg-red-900/40 dark:text-red-200 dark:hover:bg-red-900/70"
            }`}
          >
            Xem bảng đối soát
          </button>
        </div>
      )}

      {/* Bảng kết quả tổng hợp & gom nhóm */}
      <div className="border border-slate-400 bg-white shadow-sm">
        <div className="border-b border-sky-100 bg-sky-50/70 px-3 py-2 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <Layers size={15} className="text-sky-700" />
            <span className="text-[11px] font-bold uppercase text-sky-900">
              Danh sách Hóa đơn đã gom tự động ({visibleGroups.length})
            </span>
            <div className="flex flex-wrap items-center gap-1 ml-1">
              {(
                [
                  ["ALL", `Tất cả (${data?.summary.total_groups ?? 0})`, "bg-[#14263d] text-white"],
                  [
                    "PENDING",
                    `Chờ xuất (${data?.summary.pending_groups ?? 0})`,
                    "bg-sky-700 text-white",
                  ],
                  [
                    "EXPORTED",
                    `Đã xuất HĐ (${data?.summary.exported_groups ?? 0})`,
                    "bg-emerald-700 text-white",
                  ],
                  [
                    "CANCELLED_TAX_STOCK",
                    `Đã hủy - Thiếu tồn thuế (${data?.summary.cancelled_tax_stock_groups ?? 0})`,
                    "bg-red-700 text-white",
                  ],
                ] as const
              ).map(([k, lbl, activeCls]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => setExportStatusFilter(k)}
                  className={`rounded px-2 py-0.5 text-[10px] font-semibold transition-colors ${
                    exportStatusFilter === k
                      ? activeCls
                      : "bg-white border border-slate-300 text-slate-600 hover:bg-slate-100"
                  }`}
                >
                  {lbl}
                </button>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-1 ml-1 border-l border-slate-300 pl-2">
              <span className="text-[10px] font-semibold text-slate-500">Nguồn:</span>
              {(
                [
                  ["ALL", "Tất cả", "bg-[#14263d] text-white"],
                  ["DMS_SYNC", `Đồng bộ DMS (${sourceCounts.DMS_SYNC})`, "bg-sky-700 text-white"],
                  ["MANUAL_ORDER", `Đơn tự tạo (${sourceCounts.MANUAL_ORDER})`, "bg-violet-700 text-white"],
                  ["MANUAL_INVOICE", `Xuất thủ công (${sourceCounts.MANUAL_INVOICE})`, "bg-amber-700 text-white"],
                ] as const
              ).map(([k, lbl, activeCls]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => setSourceFilter(k)}
                  className={`rounded px-2 py-0.5 text-[10px] font-semibold transition-colors ${
                    sourceFilter === k
                      ? activeCls
                      : "bg-white border border-slate-300 text-slate-600 hover:bg-slate-100"
                  }`}
                >
                  {lbl}
                </button>
              ))}
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => {
                setEditingManualRequest(null);
                setManualModalOpen(true);
              }}
              className="inline-flex items-center gap-1.5 rounded bg-violet-600 hover:bg-violet-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
              title="Tạo lệnh xuất hóa đơn thủ công trực tiếp (không cần tạo đơn hàng DMS)"
            >
              <Plus size={13} /> Tạo lệnh xuất HĐ thủ công
            </button>
            <span className="text-[11px] text-slate-600">
              Đã chọn: <strong>{selectedGroups.length}</strong> nhóm hợp lệ ({formatNumber(selectedTotalPayment)})
            </span>
            {intrustConfigs.length > 0 && (
              <select
                value={selectedIntrustConfigId}
                onChange={(e) => setSelectedIntrustConfigId(e.target.value)}
                disabled={exporting}
                title="Chọn mẫu hóa đơn IntrustDSS dùng khi Xem trước / Gửi nháp / Phát hành"
                className="rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-xs font-medium text-white focus:border-sky-400 focus:outline-none"
              >
                <option value="AUTO">Mẫu Intrust: Tự động (GTGT / Mẫu M)</option>
                {intrustConfigs.map((cfg) => (
                  <option key={cfg.id} value={String(cfg.id)}>
                    {cfg.invoice_series} — {cfg.config_name}
                    {cfg.is_default ? " (Mặc định)" : ""}
                  </option>
                ))}
              </select>
            )}
            <button
              type="button"
              disabled={selectedGroups.length === 0 || exporting}
              onClick={() => void handleIntrustPreview()}
              className="inline-flex items-center gap-1.5 rounded bg-slate-700 hover:bg-slate-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-400"
              title="Xem trước bản PDF hóa đơn mẫu thật từ cổng IntrustDSS cho nhóm đầu tiên đang chọn"
            >
              <Eye size={13} /> Xem trước PDF Intrust
            </button>
            <button
              type="button"
              disabled={selectedGroups.length === 0 || exporting}
              onClick={() => void handleIntrustIssue(false)}
              className="inline-flex items-center gap-1.5 rounded bg-amber-600 hover:bg-amber-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-700 disabled:text-slate-400"
              title="Tạo hóa đơn ghi tạm (nháp) trực tiếp trên cổng IntrustDSS để kiểm tra trước khi ký phát hành"
            >
              Gửi nháp Intrust ({selectedGroups.length})
            </button>
            <button
              type="button"
              disabled={selectedGroups.length === 0 || exporting}
              onClick={() => void handleIntrustIssue(true)}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-700 disabled:text-slate-400"
              title="Phát hành hóa đơn trực tiếp qua API IntrustDSS (không cần xuất Excel)"
            >
              Phát hành Intrust ({selectedGroups.length})
            </button>
            <button
              type="button"
              disabled={selectedGroups.length === 0}
              onClick={() => {
                setExportError("");
                setExportModalOpen(true);
              }}
              className="inline-flex items-center gap-1.5 rounded bg-emerald-600 hover:bg-emerald-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-700 disabled:text-slate-400"
            >
              <FileSpreadsheet size={14} /> Xuất file theo mẫu HĐĐT ({selectedGroups.length})
            </button>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="invoice-consolidation-table w-full border-collapse text-left">
            <thead className="bg-slate-100 text-[11px] font-semibold text-slate-600 uppercase">
              <tr className="border-b border-slate-200">
                <th className="px-2.5 py-2 w-8 text-center">
                  <input
                    type="checkbox"
                    aria-label="Chọn tất cả nhóm hợp lệ"
                    disabled={validGroups.length === 0}
                    checked={validGroups.length > 0 && selectedKeys.length === validGroups.length}
                    onChange={toggleSelectAllValid}
                  />
                </th>
                <th className="px-2 py-2 w-7"></th>
                <th className="px-2.5 py-2 whitespace-nowrap">Công ty quản lý</th>
                <th className="px-2.5 py-2 whitespace-nowrap">Nguồn</th>
                <th className="px-2.5 py-2 whitespace-nowrap">NCC</th>
                <th className="px-2.5 py-2 min-w-[240px] whitespace-nowrap">Khách hàng / Định danh gom</th>
                <th className="px-2.5 py-2 text-center whitespace-nowrap">Mã KH gom</th>
                <th className="px-2.5 py-2 text-center whitespace-nowrap">Ngày đặt đơn</th>
                <th className="px-2.5 py-2 text-center whitespace-nowrap">Số đơn</th>
                <th className="px-2.5 py-2 text-right whitespace-nowrap">Trước thuế</th>
                <th className="px-2.5 py-2 text-right whitespace-nowrap">Thuế GTGT</th>
                <th className="px-2.5 py-2 text-right whitespace-nowrap">Tổng cộng</th>
                <th className="px-2.5 py-2 whitespace-nowrap">Điều kiện xuất</th>
                <th className="px-2.5 py-2 whitespace-nowrap">Trạng thái xuất HĐ</th>
              </tr>
            </thead>
            <tbody>
              {loading && (
                <tr>
                  <td colSpan={14} className="px-4 py-8 text-center text-xs text-slate-500">
                    <Loader2 size={18} className="animate-spin inline mr-2 text-sky-600" />
                    Đang tổng hợp và gom nhóm đơn hàng DMS...
                  </td>
                </tr>
              )}
              {!loading && visibleGroups.length === 0 && (
                <tr>
                  <td colSpan={14} className="px-4 py-8 text-center text-xs text-slate-500">
                    Không có hóa đơn / lệnh xuất nào trong khoảng ngày {fromDate} → {toDate}.
                  </td>
                </tr>
              )}
              {!loading &&
                visibleGroups.map((grp) => {
                  const isExpanded = Boolean(expandedKeys[grp.group_key]);
                  const expStatus = grp.export_status || "PENDING";
                  const canSelect = grp.is_valid && expStatus === "PENDING";
                  const isChecked = selectedKeys.includes(grp.group_key) && canSelect;
                  return (
                    <Fragment key={grp.group_key}>
                      <tr
                        onClick={() => toggleExpand(grp.group_key)}
                        className={`invoice-consolidation-group-row border-b border-slate-100 text-xs cursor-pointer transition-colors ${
                          expStatus === "EXPORTED"
                            ? "bg-emerald-50/45 hover:bg-emerald-50/80"
                            : expStatus === "CANCELLED_TAX_STOCK"
                            ? "bg-red-50/50 hover:bg-red-50/80"
                            : !grp.is_valid
                            ? "invoice-row-invalid bg-red-50/40 hover:bg-red-50/70"
                            : "invoice-row-valid even:bg-amber-50/40 hover:bg-sky-50/50"
                        }`}
                      >
                        <td
                          className="px-2.5 py-2 text-center"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <input
                            type="checkbox"
                            disabled={!canSelect}
                            checked={isChecked}
                            title={
                              expStatus === "EXPORTED"
                                ? "Nhóm hóa đơn này đã xuất hóa đơn"
                                : expStatus === "CANCELLED_TAX_STOCK"
                                ? "Nhóm hóa đơn đang ở trạng thái Đã hủy (Thiếu tồn thuế). Bấm Khôi phục để xuất lại."
                                : grp.is_valid
                                ? "Chọn xuất hóa đơn này"
                                : "Chưa đủ thông tin đăng ký (Khách hàng / Công ty QL / Sản phẩm)"
                            }
                            onChange={() => toggleGroup(grp.group_key)}
                          />
                        </td>
                        <td className="px-2 py-2 text-slate-500">
                          {isExpanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                        </td>
                        <td className="px-2.5 py-2">
                          {grp.company_code ? (
                            <div>
                              <div className="flex flex-wrap items-center gap-1">
                                <span className="font-mono text-[10px] font-bold text-sky-800 bg-sky-50 border border-sky-200 rounded px-1 py-0.5">
                                  {grp.company_code}
                                </span>
                                {grp.allocation_source === "BY_PRODUCT" && (
                                  <span className="rounded bg-violet-100 px-1 py-0.5 text-[9px] font-semibold text-violet-800">
                                    Theo SP XHĐ
                                  </span>
                                )}
                                {grp.allocation_source === "BY_CUSTOMER" && (
                                  <span className="rounded bg-emerald-100 px-1 py-0.5 text-[9px] font-semibold text-emerald-800">
                                    Theo KH
                                  </span>
                                )}
                                {grp.allocation_source === "HYBRID" && (
                                  <span className="rounded bg-amber-100 px-1 py-0.5 text-[9px] font-semibold text-amber-800">
                                    Hỗn hợp
                                  </span>
                                )}
                              </div>
                              <p className="text-[11px] text-slate-700 font-medium truncate max-w-[180px] mt-0.5">
                                {grp.company_name}
                              </p>
                            </div>
                          ) : (
                            <Badge variant="danger">Chưa gán Công ty QL</Badge>
                          )}
                        </td>
                        <td className="px-2.5 py-2 whitespace-nowrap">
                          {grp.source_type === "MANUAL_INVOICE" ? (
                            <div className="flex flex-col gap-0.5">
                              <span className="inline-flex w-fit items-center rounded border border-amber-300 bg-amber-100 px-1.5 py-0.5 text-[10px] font-bold text-amber-800">
                                Xuất thủ công
                              </span>
                              {grp.manual_request_code && (
                                <span className="font-mono text-[9px] text-slate-500">
                                  {grp.manual_request_code}
                                </span>
                              )}
                            </div>
                          ) : grp.source_type === "MANUAL_ORDER" ? (
                            <span className="inline-flex w-fit items-center rounded border border-violet-300 bg-violet-100 px-1.5 py-0.5 text-[10px] font-bold text-violet-800">
                              Đơn tự tạo
                            </span>
                          ) : (
                            <span className="inline-flex w-fit items-center rounded border border-sky-200 bg-sky-50 px-1.5 py-0.5 text-[10px] font-semibold text-sky-800">
                              Đồng bộ DMS
                            </span>
                          )}
                        </td>
                        <td className="px-2.5 py-2">
                          <div className="flex flex-wrap gap-1">
                            {grp.suppliers && grp.suppliers.length > 0 ? (
                              grp.suppliers.map((sup) => (
                                <span
                                  key={sup}
                                  className="inline-block rounded border border-indigo-200 bg-indigo-50 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-indigo-800"
                                >
                                  {sup}
                                </span>
                              ))
                            ) : (
                              <span className="text-[11px] text-slate-400">—</span>
                            )}
                          </div>
                        </td>
                        <td className="px-2.5 py-2 min-w-[240px] max-w-[320px]">
                          <p className="font-semibold text-slate-900 line-clamp-2" title={grp.buyer_name}>
                            {grp.buyer_name}
                          </p>
                          <div className="flex flex-wrap items-center gap-1.5 mt-0.5">
                            {grp.buyer_tax_code && grp.buyer_citizen_id ? (
                              <>
                                <span className="font-mono text-[10px] whitespace-nowrap bg-red-50 text-red-700 border border-red-200 rounded px-1">
                                  MST: {grp.buyer_tax_code}
                                </span>
                                <span className="font-mono text-[10px] whitespace-nowrap bg-red-50 text-red-700 border border-red-200 rounded px-1">
                                  CCCD: {grp.buyer_citizen_id}
                                </span>
                                <span className="text-[10px] text-red-600 font-semibold whitespace-nowrap">
                                  (Trùng MST &amp; CCCD - chỉ giữ 1)
                                </span>
                              </>
                            ) : grp.buyer_tax_code ? (
                              <span className="font-mono text-[10px] whitespace-nowrap bg-indigo-50 text-indigo-800 border border-indigo-200 rounded px-1">
                                MST: {grp.buyer_tax_code}
                              </span>
                            ) : grp.buyer_citizen_id ? (
                              <span className="font-mono text-[10px] whitespace-nowrap bg-purple-50 text-purple-800 border border-purple-200 rounded px-1">
                                CCCD: {grp.buyer_citizen_id}
                              </span>
                            ) : grp.is_no_invoice_retail ? (
                              <div className="flex flex-wrap items-center gap-1">
                                <span className="inline-flex items-center rounded border border-purple-300 bg-purple-50 px-1.5 py-0.5 text-[10px] font-bold text-purple-800">
                                  Mẫu M ({grp.retail_m_series || "1C26M"})
                                </span>
                                <span className="inline-flex items-center rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800">
                                  KH thiếu thông tin (Bán lẻ)
                                </span>
                              </div>
                            ) : (
                              <span className="text-[10px] text-red-600 font-semibold">
                                Thiếu MST / CCCD
                              </span>
                            )}
                            {(grp.excluded_item_count || 0) > 0 && (
                              <span className="inline-flex items-center rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800">
                                Sẽ loại {grp.excluded_item_count} SP thiếu TT/tồn
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="px-2.5 py-2 text-center font-semibold">
                          <Badge variant={grp.customer_count > 1 ? "purple" : "default"}>
                            {grp.customer_count > 1
                              ? `Gộp ${grp.customer_count} mã KH`
                              : grp.customer_codes[0] || "—"}
                          </Badge>
                        </td>
                        <td className="px-2.5 py-2 text-center text-[11px] text-slate-700 whitespace-nowrap">
                          {grp.order_dates && grp.order_dates.length > 0 ? (
                            grp.order_dates.length === 1 ? (
                              formatIsoDateVN(grp.order_dates[0])
                            ) : (
                              <span title={grp.order_dates.map(formatIsoDateVN).join(", ")}>
                                {formatIsoDateVN(grp.order_dates[0])} →{" "}
                                {formatIsoDateVN(grp.order_dates[grp.order_dates.length - 1])}
                              </span>
                            )
                          ) : (
                            "—"
                          )}
                        </td>
                        <td className="px-2.5 py-2 text-center font-semibold text-slate-700 whitespace-nowrap">
                          {grp.order_count} đơn
                        </td>
                        <td className="px-2.5 py-2 text-right font-medium text-slate-700 whitespace-nowrap tabular-nums">
                          {formatNumber(grp.subtotal_before_tax)}
                        </td>
                        <td className="px-2.5 py-2 text-right font-medium text-slate-600 whitespace-nowrap tabular-nums">
                          {formatNumber(grp.vat_amount)}
                        </td>
                        <td className="px-2.5 py-2 text-right font-bold text-slate-900 whitespace-nowrap tabular-nums">
                          {formatNumber(grp.total_payment)}
                        </td>
                        <td className="px-2.5 py-2 whitespace-nowrap">
                          <div className="flex items-center gap-1">
                            {grp.is_valid ? (
                              <Badge variant="success">Đủ điều kiện xuất</Badge>
                            ) : (
                              <Badge variant="danger">
                                Thiếu {grp.validation_errors.length} mục
                              </Badge>
                            )}
                            {grp.warnings && grp.warnings.length > 0 && (
                              <span
                                title={grp.warnings.join("\n")}
                                className="inline-flex items-center gap-0.5 whitespace-nowrap rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-[9px] font-bold text-amber-800"
                              >
                                <AlertTriangle size={10} /> {grp.warnings.length} lưu ý
                              </span>
                            )}
                            {grp.require_bank_transfer && (
                              <span
                                title="Hóa đơn >= 20 triệu đồng: bắt buộc thanh toán chuyển khoản (CK)"
                                className="whitespace-nowrap rounded border border-sky-300 bg-sky-50 px-1 py-0.5 text-[9px] font-bold text-sky-800"
                              >
                                CK ≥ 20tr
                              </span>
                            )}
                          </div>
                        </td>
                        <td
                          className="px-2.5 py-2 whitespace-nowrap"
                          onClick={(e) => e.stopPropagation()}
                        >
                          {expStatus === "EXPORTED" ? (
                            <div className="flex flex-col gap-0.5">
                              <span className="inline-flex w-fit items-center gap-1 rounded border border-emerald-300 bg-emerald-100 px-1.5 py-0.5 text-[10px] font-bold text-emerald-800">
                                <CheckCircle2 size={11} /> Đã xuất hóa đơn
                              </span>
                              <span className="text-[9px] text-slate-500">
                                {grp.export_provider_status === "EXCEL_EXPORTED"
                                  ? `Excel ${grp.export_provider || ""}`
                                  : grp.export_provider || "HĐĐT"}
                                {grp.export_invoice_number ? ` · ${grp.export_invoice_number}` : ""}
                              </span>
                            </div>
                          ) : expStatus === "CANCELLED_TAX_STOCK" ? (
                            <div className="flex flex-col gap-1">
                              <div className="flex items-center gap-1.5">
                                <span
                                  title={grp.export_cancel_reason || "Thiếu tồn kho thuế khi xuất Excel"}
                                  className="inline-flex w-fit items-center gap-1 rounded border border-red-300 bg-red-100 px-1.5 py-0.5 text-[10px] font-bold text-red-800"
                                >
                                  <AlertTriangle size={11} /> Đã hủy
                                </span>
                                {grp.export_invoice_id && (
                                  <button
                                    type="button"
                                    disabled={Boolean(restoringIds[grp.export_invoice_id])}
                                    onClick={() => void handleRestoreCancelled(grp.export_invoice_id!)}
                                    title="Khôi phục về Chờ xuất để xuất bù khi đã có hóa đơn đầu vào"
                                    className="inline-flex items-center gap-0.5 rounded border border-slate-300 bg-white px-1.5 py-0.5 text-[9px] font-semibold text-slate-700 hover:bg-sky-50 hover:border-sky-400 hover:text-sky-800 disabled:opacity-50"
                                  >
                                    {restoringIds[grp.export_invoice_id] ? (
                                      <Loader2 size={9} className="animate-spin" />
                                    ) : (
                                      <RotateCcw size={9} />
                                    )}
                                    Khôi phục
                                  </button>
                                )}
                              </div>
                              <span
                                title={grp.export_cancel_reason || undefined}
                                className="max-w-[175px] truncate text-[9px] text-red-700"
                              >
                                Thiếu tồn kho thuế
                              </span>
                            </div>
                          ) : grp.has_tax_stock_shortage ? (
                            <div className="flex flex-col gap-1">
                              <span
                                title={(grp.tax_shortage_reasons || []).join("\n")}
                                className="inline-flex w-fit items-center gap-1 rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800"
                              >
                                <AlertTriangle size={10} /> Chờ xuất (Thiếu tồn thuế)
                              </span>
                              {grp.source_type === "MANUAL_INVOICE" && grp.manual_request_id && (
                                <div className="flex items-center gap-1">
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setEditingManualRequest({
                                        id: grp.manual_request_id!,
                                        request_code: grp.manual_request_code || "",
                                        invoice_date: grp.order_dates?.[0] || fromDate,
                                        company_id: grp.company_id,
                                        buyer_customer_code: grp.customer_codes?.[0] || "",
                                        buyer_name: grp.buyer_name,
                                        buyer_tax_code: grp.buyer_tax_code,
                                        buyer_cccd: grp.buyer_citizen_id,
                                        buyer_address: grp.buyer_address,
                                        buyer_email: grp.buyer_email,
                                        payment_method: grp.manual_payment_method || "TM/CK",
                                        is_retail_no_invoice: Boolean(grp.is_no_invoice_retail),
                                        note: grp.manual_note || "",
                                        items: grp.items.map((it) => ({
                                          item_type: it.is_promo ? "PROMOTION" : "NORMAL",
                                          product_code: it.product_code,
                                          product_name: it.product_name,
                                          unit_name: it.unit_name,
                                          quantity: it.quantity,
                                          unit_price: it.unit_price,
                                          discount_amount: it.discount_amount,
                                          vat_rate: it.vat_rate,
                                        })),
                                      });
                                      setManualModalOpen(true);
                                    }}
                                    className="inline-flex items-center gap-0.5 rounded bg-amber-600 hover:bg-amber-700 px-1.5 py-0.5 text-[9px] font-semibold text-white"
                                  >
                                    <Pencil size={9} /> Sửa
                                  </button>
                                  <button
                                    type="button"
                                    disabled={deletingManualId === grp.manual_request_id}
                                    onClick={() =>
                                      void handleDeleteManualRequest(
                                        grp.manual_request_id!,
                                        grp.manual_request_code || `#${grp.manual_request_id}`
                                      )
                                    }
                                    className="inline-flex items-center gap-0.5 rounded bg-red-700 hover:bg-red-800 px-1.5 py-0.5 text-[9px] font-semibold text-white disabled:opacity-50"
                                  >
                                    <Trash2 size={9} /> Xóa
                                  </button>
                                </div>
                              )}
                            </div>
                          ) : (
                            <div className="flex items-center gap-1.5">
                              <span className="inline-flex items-center rounded border border-slate-200 bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                                Chờ xuất
                              </span>
                              {grp.source_type === "MANUAL_INVOICE" && grp.manual_request_id && (
                                <>
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setEditingManualRequest({
                                        id: grp.manual_request_id!,
                                        request_code: grp.manual_request_code || "",
                                        invoice_date: grp.order_dates?.[0] || fromDate,
                                        company_id: grp.company_id,
                                        buyer_customer_code: grp.customer_codes?.[0] || "",
                                        buyer_name: grp.buyer_name,
                                        buyer_tax_code: grp.buyer_tax_code,
                                        buyer_cccd: grp.buyer_citizen_id,
                                        buyer_address: grp.buyer_address,
                                        buyer_email: grp.buyer_email,
                                        payment_method: grp.manual_payment_method || "TM/CK",
                                        is_retail_no_invoice: Boolean(grp.is_no_invoice_retail),
                                        note: grp.manual_note || "",
                                        items: grp.items.map((it) => ({
                                          item_type: it.is_promo ? "PROMOTION" : "NORMAL",
                                          product_code: it.product_code,
                                          product_name: it.product_name,
                                          unit_name: it.unit_name,
                                          quantity: it.quantity,
                                          unit_price: it.unit_price,
                                          discount_amount: it.discount_amount,
                                          vat_rate: it.vat_rate,
                                        })),
                                      });
                                      setManualModalOpen(true);
                                    }}
                                    className="inline-flex items-center gap-0.5 rounded bg-amber-600 hover:bg-amber-700 px-1.5 py-0.5 text-[9px] font-semibold text-white"
                                    title="Chỉnh sửa lệnh xuất thủ công"
                                  >
                                    <Pencil size={9} /> Sửa
                                  </button>
                                  <button
                                    type="button"
                                    disabled={deletingManualId === grp.manual_request_id}
                                    onClick={() =>
                                      void handleDeleteManualRequest(
                                        grp.manual_request_id!,
                                        grp.manual_request_code || `#${grp.manual_request_id}`
                                      )
                                    }
                                    className="inline-flex items-center gap-0.5 rounded bg-red-700 hover:bg-red-800 px-1.5 py-0.5 text-[9px] font-semibold text-white disabled:opacity-50"
                                    title="Xóa lệnh xuất thủ công"
                                  >
                                    <Trash2 size={9} /> Xóa
                                  </button>
                                </>
                              )}
                            </div>
                          )}
                        </td>
                      </tr>

                      {isExpanded && (
                        <tr className="bg-slate-50/90 border-b border-slate-200">
                          <td colSpan={14} className="px-4 py-3 space-y-2.5">
                            {(!grp.is_valid || (grp.warnings && grp.warnings.length > 0)) && (
                              <div
                                className={`grid gap-2.5 ${
                                  !grp.is_valid && grp.warnings && grp.warnings.length > 0
                                    ? "grid-cols-1 lg:grid-cols-2"
                                    : "grid-cols-1"
                                }`}
                              >
                                {!grp.is_valid && (
                                  <div className="rounded border border-red-200 bg-red-50 px-3 py-2 text-[11px] text-red-800 space-y-1.5">
                                    <div className="flex flex-wrap items-center justify-between gap-2">
                                      <p className="font-bold flex items-center gap-1.5">
                                        <AlertTriangle size={13} /> Lý do chưa cho phép xuất hóa đơn:
                                      </p>
                                      <div className="flex flex-wrap items-center gap-1.5">
                                        <a
                                          href="/customers"
                                          target="_blank"
                                          rel="noreferrer"
                                          className="rounded border border-red-300 bg-white px-2 py-0.5 text-[10px] font-semibold text-red-700 hover:bg-red-100"
                                        >
                                          Đăng ký / Sửa KH →
                                        </a>
                                        <a
                                          href="/products/dms-non-invoice"
                                          target="_blank"
                                          rel="noreferrer"
                                          className="rounded border border-red-300 bg-white px-2 py-0.5 text-[10px] font-semibold text-red-700 hover:bg-red-100"
                                        >
                                          Gán mã SP DMS →
                                        </a>
                                        <a
                                          href="/products/invoice-products"
                                          target="_blank"
                                          rel="noreferrer"
                                          className="rounded border border-red-300 bg-white px-2 py-0.5 text-[10px] font-semibold text-red-700 hover:bg-red-100"
                                        >
                                          Khai báo VAT SP →
                                        </a>
                                      </div>
                                    </div>
                                    <ul className="list-disc pl-5 space-y-0.5">
                                      {grp.validation_errors.map((errText, idx) => (
                                        <li key={idx}>{errText}</li>
                                      ))}
                                    </ul>
                                  </div>
                                )}

                                {grp.warnings && grp.warnings.length > 0 && (
                                  <div className="rounded border border-amber-300 bg-amber-50 px-3 py-2 text-[11px] text-amber-900 space-y-1">
                                    <p className="font-bold flex items-center gap-1.5">
                                      <ShieldAlert size={13} className="text-amber-700" /> Cảnh báo nghiệp vụ &amp; Tồn kho thuế:
                                    </p>
                                    <ul className="list-disc pl-5 space-y-0.5">
                                      {grp.warnings.map((wText, idx) => (
                                        <li key={idx}>{wText}</li>
                                      ))}
                                    </ul>
                                  </div>
                                )}
                              </div>
                            )}

                            <div className="flex flex-wrap gap-4 text-[11px] text-slate-600">
                              <span>
                                <strong>Các mã KH được gom:</strong>{" "}
                                <span className="font-mono text-slate-800">
                                  {grp.customer_codes.join(", ")}
                                </span>
                              </span>
                              <span>
                                <strong>Số đơn DMS:</strong>{" "}
                                <span className="font-mono text-slate-800">
                                  {grp.order_numbers.join(", ")}
                                </span>
                              </span>
                              {grp.buyer_address && (
                                <span>
                                  <strong>Địa chỉ:</strong> {grp.buyer_address}
                                </span>
                              )}
                            </div>

                            <div className="overflow-x-auto border border-slate-200 bg-white">
                              <table className="w-full border-collapse text-left text-[11px]">
                                <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                                  <tr className="border-b border-slate-200">
                                    <th className="px-2 py-1.5 w-10 text-center">STT</th>
                                    <th className="px-2 py-1.5">Mã SP xuất HĐ</th>
                                    <th className="px-2 py-1.5">Tên hàng hóa / dịch vụ</th>
                                    <th className="px-2 py-1.5">Mã CTKM</th>
                                    <th className="px-2 py-1.5">Tên CTKM</th>
                                    <th className="px-2 py-1.5 text-center">ĐVT</th>
                                    <th className="px-2 py-1.5 text-center">SL</th>
                                    <th className="px-2 py-1.5 text-right">Đơn giá</th>
                                    <th className="px-2 py-1.5 text-right">Thành tiền</th>
                                    <th className="px-2 py-1.5 text-center">VAT</th>
                                    <th className="px-2 py-1.5 text-right">Tổng tiền</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {(() => {
                                    let totalDiscountBeforeTax = 0;
                                    let totalDiscountAfterTax = 0;
                                    const discPromoCodes: string[] = [];
                                    const discPromoNames: string[] = [];

                                    const itemRows = grp.items.map((it) => {
                                      const discAmt = !it.is_promo ? Number(it.discount_amount || 0) : 0;
                                      const vatRateNum = Number(it.vat_rate || 0);
                                      let displayAmt = Number(it.amount_before_tax || 0);
                                      let displayPrice = Number(it.unit_price || 0);
                                      let displayTotal = Number(it.total_amount || 0);

                                      if (discAmt > 0) {
                                        displayAmt = Math.round((displayAmt + discAmt) * 100) / 100;
                                        displayPrice =
                                          it.quantity > 0
                                            ? Math.round((displayAmt / it.quantity) * 10000) / 10000
                                            : 0;
                                        const discAfterTax =
                                          Math.round(discAmt * (1 + vatRateNum / 100) * 100) / 100;
                                        displayTotal = Math.round((displayTotal + discAfterTax) * 100) / 100;
                                        totalDiscountBeforeTax += discAmt;
                                        totalDiscountAfterTax += discAfterTax;
                                        if (it.promotion_code && !discPromoCodes.includes(it.promotion_code)) {
                                          discPromoCodes.push(it.promotion_code);
                                        }
                                        if (it.promotion_name && !discPromoNames.includes(it.promotion_name)) {
                                          discPromoNames.push(it.promotion_name);
                                        }
                                      }

                                      const isPromoLine = Boolean(it.is_promo) || displayPrice <= 0;

                                      return (
                                        <tr
                                          key={`${it.line_number}-${it.product_code}`}
                                          className={`border-b border-slate-100 ${
                                            !it.is_registered ? "bg-red-50/60" : ""
                                          }`}
                                        >
                                          <td className="px-2 py-1 text-center">{it.line_number}</td>
                                          <td className="px-2 py-1 font-mono font-semibold">
                                            {it.product_code}
                                            {isPromoLine && (
                                              <span className="ml-1.5 rounded bg-emerald-100 px-1 text-[9px] font-bold text-emerald-700">
                                                KM
                                              </span>
                                            )}
                                            {it.source_product_code && it.source_product_code !== it.product_code && (
                                              <div className="text-[9px] font-normal text-slate-400">
                                                DMS: {it.source_product_code}
                                              </div>
                                            )}
                                            {!it.is_registered && (
                                              <>
                                                <span className="ml-1.5 rounded bg-red-100 px-1 text-[9px] text-red-700">
                                                  Chưa gán SP xuất HĐ
                                                </span>
                                                <a
                                                  href="/products/dms-non-invoice"
                                                  target="_blank"
                                                  rel="noreferrer"
                                                  className="ml-1 text-[9px] font-semibold text-sky-700 underline hover:text-sky-900"
                                                >
                                                  Gán mã →
                                                </a>
                                              </>
                                            )}
                                            {it.is_tax_stock_negative && (
                                              <span
                                                title={`Tồn kho thuế MST ${grp.company_tax_code}: ${it.tax_balance_qty ?? 0}`}
                                                className="ml-1.5 rounded border border-red-300 bg-red-100 px-1 text-[9px] font-bold text-red-800"
                                              >
                                                Âm kho thuế
                                              </span>
                                            )}
                                          </td>
                                          <td className="px-2 py-1">
                                            <div>{it.product_name}</div>
                                            {it.is_converted && (
                                              <div className="text-[10px] text-amber-700 font-medium">
                                                Đổi quy cách ({it.conversion_ratio || "ĐVT"}): {it.source_quantity} {it.source_unit} → {it.quantity} {it.unit_name}
                                              </div>
                                            )}
                                          </td>
                                          <td className="whitespace-nowrap px-2 py-1 font-mono text-[10px] font-semibold text-sky-700">
                                            {isPromoLine ? it.promotion_code || "—" : "—"}
                                          </td>
                                          <td
                                            className="max-w-[220px] px-2 py-1 text-[10px] text-slate-600"
                                            title={isPromoLine ? it.promotion_name || undefined : undefined}
                                          >
                                            {isPromoLine ? it.promotion_name || "—" : "—"}
                                          </td>
                                          <td className="px-2 py-1 text-center">{it.unit_name}</td>
                                          <td className="px-2 py-1 text-center font-semibold">{it.quantity}</td>
                                          <td className="px-2 py-1 text-right">
                                            {displayPrice.toLocaleString("vi-VN", { maximumFractionDigits: 4 })}
                                          </td>
                                          <td className="px-2 py-1 text-right font-medium">
                                            {formatNumber(displayAmt)}
                                          </td>
                                          <td className="px-2 py-1 text-center">
                                            {grp.validation_errors.some(
                                              (e) =>
                                                e.includes("chưa khai báo thuế suất VAT") &&
                                                (e.includes(it.product_code) ||
                                                  (it.source_product_code && e.includes(it.source_product_code)))
                                            ) ? (
                                              <span className="rounded bg-red-100 px-1.5 py-0.5 text-[9px] font-bold text-red-700">
                                                Chưa có VAT
                                              </span>
                                            ) : (
                                              it.vat_label || `${it.vat_rate}%`
                                            )}
                                          </td>
                                          <td className="px-2 py-1 text-right font-semibold">
                                            {formatNumber(displayTotal)}
                                          </td>
                                        </tr>
                                      );
                                    });

                                    const roundedDiscBefore = Math.round(totalDiscountBeforeTax * 100) / 100;
                                    const roundedDiscAfter = Math.round(totalDiscountAfterTax * 100) / 100;

                                    return (
                                      <>
                                        {itemRows}
                                        {roundedDiscBefore > 0 && (
                                          <tr className="border-b border-amber-200 bg-amber-50/70">
                                            <td className="px-2 py-1 text-center text-amber-800 font-semibold">
                                              {grp.items.length + 1}
                                            </td>
                                            <td className="px-2 py-1 font-mono font-bold text-amber-800">
                                              CK
                                            </td>
                                            <td className="px-2 py-1 font-semibold text-amber-900">
                                              Chiết khấu thương mại
                                            </td>
                                            <td className="whitespace-nowrap px-2 py-1 font-mono text-[10px] font-semibold text-amber-800">
                                              {discPromoCodes.join(", ") || "—"}
                                            </td>
                                            <td
                                              className="max-w-[220px] px-2 py-1 text-[10px] text-amber-900"
                                              title={discPromoNames.join("; ") || undefined}
                                            >
                                              {discPromoNames.join("; ") || "—"}
                                            </td>
                                            <td className="px-2 py-1 text-center text-slate-400">—</td>
                                            <td className="px-2 py-1 text-center text-slate-400">—</td>
                                            <td className="px-2 py-1 text-right text-slate-400">—</td>
                                            <td className="px-2 py-1 text-right font-semibold text-amber-800">
                                              -{formatNumber(roundedDiscBefore)}
                                            </td>
                                            <td className="px-2 py-1 text-center font-medium text-amber-800">8%</td>
                                            <td className="px-2 py-1 text-right font-bold text-amber-900">
                                              -{formatNumber(roundedDiscAfter)}
                                            </td>
                                          </tr>
                                        )}
                                      </>
                                    );
                                  })()}
                                </tbody>
                                <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-700">
                                  <tr>
                                    <td colSpan={6} className="px-2 py-1.5 text-right uppercase tracking-wide text-slate-600">
                                      Tổng cộng nhóm
                                    </td>
                                    <td className="px-2 py-1.5 text-center font-bold text-slate-800 whitespace-nowrap">
                                      {(() => {
                                        const saleQty = grp.items.reduce(
                                          (s, it) => s + (!it.is_promo ? Number(it.quantity || 0) : 0),
                                          0
                                        );
                                        const promoQty = grp.items.reduce(
                                          (s, it) => s + (it.is_promo ? Number(it.quantity || 0) : 0),
                                          0
                                        );
                                        return promoQty > 0
                                          ? `${formatNumber(saleQty)} + ${formatNumber(promoQty)} KM`
                                          : formatNumber(saleQty);
                                      })()}
                                    </td>
                                    <td className="px-2 py-1.5 text-right text-slate-400">—</td>
                                    <td className="px-2 py-1.5 text-right font-bold text-slate-800">
                                      {formatNumber(grp.subtotal_before_tax)}
                                    </td>
                                    <td className="px-2 py-1.5 text-center font-semibold text-slate-600">
                                      {formatNumber(grp.vat_amount)}
                                    </td>
                                    <td className="px-2 py-1.5 text-right text-[11px] font-bold text-emerald-700">
                                      {formatNumber(grp.total_payment)}
                                    </td>
                                  </tr>
                                </tfoot>
                              </table>
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Modal Xuất file theo mẫu HĐĐT (chuẩn CreateOrderForm.tsx - GEMINI.md) */}
      {exportModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <div className="w-full max-w-xl border border-slate-400 bg-white shadow-lg">
            <div className="bg-[#14263d] px-3 py-2 text-white flex items-center justify-between">
              <div className="flex items-center gap-2">
                <FileSpreadsheet size={17} className="text-red-500" />
                <span className="text-xs font-bold uppercase tracking-wide text-white">
                  Xuất File Hóa Đơn Điện Tử Theo Mẫu Nhà Cung Cấp
                </span>
              </div>
              <button
                type="button"
                onClick={() => setExportModalOpen(false)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>

            <div className="p-3.5 space-y-3">
              <div className="rounded border border-sky-200 bg-sky-50 px-3 py-2 text-xs text-sky-900 space-y-1">
                <p>
                  Tổng lựa chọn: <strong>{selectedGroups.length} nhóm hóa đơn hợp lệ</strong>{" "}
                  ({selectedCompaniesCount} Công ty quản lý) — Tổng thanh toán:{" "}
                  <strong>{formatNumber(selectedTotalPayment)}</strong>
                </p>
                {distributorLabel && (
                  <p className="text-[11px] text-sky-700">Phạm vi NPP: {distributorLabel}</p>
                )}
              </div>

              {/* Dự kiến phân bổ theo tồn kho thuế (Dry-run Preview) */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs">
                <div className="rounded border border-emerald-300 bg-emerald-50/80 px-2.5 py-2 text-emerald-900">
                  <div className="flex items-center gap-1.5 font-bold text-[11px] uppercase">
                    <CheckCircle2 size={13} className="text-emerald-600 shrink-0" />
                    Đủ tồn thuế → Xuất Excel
                  </div>
                  <p className="mt-0.5 text-sm font-bold text-emerald-800">
                    {selectedReadyGroups.length} hóa đơn{" "}
                    <span className="text-[11px] font-normal">
                      ({formatNumber(selectedReadyTotalPayment)})
                    </span>
                  </p>
                  <p className="text-[10px] text-emerald-700 mt-0.5">
                    Sẽ đưa vào file Excel &amp; chuyển trạng thái <strong>Đã xuất hóa đơn</strong>.
                  </p>
                </div>

                <div
                  className={`rounded border px-2.5 py-2 ${
                    selectedShortageGroups.length > 0
                      ? "border-red-300 bg-red-50/80 text-red-900"
                      : "border-slate-200 bg-slate-50 text-slate-600"
                  }`}
                >
                  <div className="flex items-center gap-1.5 font-bold text-[11px] uppercase">
                    <AlertTriangle
                      size={13}
                      className={
                        selectedShortageGroups.length > 0
                          ? "text-red-600 shrink-0"
                          : "text-slate-400 shrink-0"
                      }
                    />
                    {excludeShortageItems
                      ? "Loại bỏ SP thiếu tồn → Vẫn xuất"
                      : "Thiếu tồn thuế → Đã hủy"}
                  </div>
                  <p className="mt-0.5 text-sm font-bold">
                    {selectedShortageGroups.length} hóa đơn{" "}
                    <span className="text-[11px] font-normal">
                      ({formatNumber(selectedShortageTotalPayment)})
                    </span>
                  </p>
                  <p className="text-[10px] mt-0.5 opacity-90">
                    {selectedShortageGroups.length > 0
                      ? excludeShortageItems
                        ? "Chỉ loại bỏ các dòng SP thiếu thông tin / thiếu tồn thuế, giữ lại & xuất các SP còn lại."
                        : 'Không đưa vào Excel, chuyển trạng thái "Đã hủy" (có thể Khôi phục khi có tồn).'
                      : "Tất cả hóa đơn đã chọn đều đảm bảo tồn kho thuế."}
                  </p>
                </div>
              </div>

              <label className="flex items-start gap-2 rounded border border-amber-300 bg-amber-50/70 px-2.5 py-2 text-xs text-amber-950 cursor-pointer">
                <input
                  type="checkbox"
                  checked={excludeShortageItems}
                  onChange={(e) => setExcludeShortageItems(e.target.checked)}
                  className="mt-0.5 rounded border-amber-400 text-amber-600 focus:ring-amber-500"
                />
                <span>
                  <strong>Loại bỏ sản phẩm thiếu thông tin / thiếu tồn kho thuế</strong> và vẫn xuất
                  hóa đơn cho các sản phẩm còn lại (tự tính lại tiền hàng &amp; thuế GTGT).
                </span>
              </label>

              {selectedShortageGroups.length > 0 && (
                <div className="max-h-28 overflow-y-auto rounded border border-red-200 bg-red-50/50 px-2.5 py-1.5 text-[10px] text-red-800 space-y-1">
                  <p className="font-bold">
                    Danh sách hóa đơn sẽ chuyển "Đã hủy" do thiếu tồn kho thuế ({selectedShortageGroups.length}):
                  </p>
                  <ul className="list-disc pl-4 space-y-0.5">
                    {selectedShortageGroups.slice(0, 8).map((g) => (
                      <li key={g.group_key}>
                        <strong>{g.buyer_name}</strong> ({g.company_code}) —{" "}
                        {(g.tax_shortage_reasons && g.tax_shortage_reasons[0]) ||
                          "Thiếu tồn kho thuế"}
                      </li>
                    ))}
                    {selectedShortageGroups.length > 8 && (
                      <li className="italic">
                        ...và {selectedShortageGroups.length - 8} hóa đơn khác.
                      </li>
                    )}
                  </ul>
                </div>
              )}

              <div>
                <label className="text-[10px] font-semibold text-slate-600 block mb-1">
                  Chọn mẫu Hóa đơn điện tử <span className="text-red-600">*</span>
                </label>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {providers.map((p) => (
                    <button
                      key={p.code}
                      type="button"
                      onClick={() => setProvider(p.code)}
                      className={`text-left rounded border px-2.5 py-2 text-xs transition-colors ${
                        provider === p.code
                          ? "border-sky-600 bg-sky-50 font-bold text-sky-900 ring-1 ring-sky-500"
                          : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                      }`}
                    >
                      <div className="flex items-center justify-between">
                        <span>{p.code}</span>
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-mono text-slate-600">
                          .{p.ext}
                        </span>
                      </div>
                      <p className="text-[10px] font-normal text-slate-500 mt-0.5">{p.name}</p>
                    </button>
                  ))}
                </div>
              </div>

              {selectedCompaniesCount > 1 && (
                <label className="flex items-center gap-2 rounded border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs text-slate-700 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={splitByCompany}
                    onChange={(e) => setSplitByCompany(e.target.checked)}
                  />
                  <span>
                    Tự động tách mỗi <strong>Công ty quản lý</strong> thành 1 file riêng và nén thành{" "}
                    <strong>.ZIP</strong> (khuyến nghị khi nạp lên từng tài khoản HĐĐT)
                  </span>
                </label>
              )}

              <div>
                <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                  Ghi chú bổ sung trên hóa đơn (tùy chọn)
                </label>
                <input
                  placeholder="VD: Xuất hóa đơn bán hàng theo bảng kê ngày..."
                  value={customNote}
                  onChange={(e) => setCustomNote(e.target.value)}
                  className={inputCls}
                />
              </div>

              {exportError && (
                <div className="rounded border border-red-300 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
                  {exportError}
                </div>
              )}
            </div>

            <div className="border-t border-slate-300 bg-slate-100 px-3 py-2 flex items-center justify-between gap-3">
              <span className="text-[10px] text-slate-500">
                Chỉ các nhóm đã đủ thông tin KH, Công ty QL & SKU CQT mới được xuất file.
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setExportModalOpen(false)}
                  className="rounded bg-red-700 hover:bg-red-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
                >
                  Đóng
                </button>
                <button
                  type="button"
                  disabled={exporting || selectedGroups.length === 0}
                  onClick={() => void handleExportFile()}
                  className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-700 disabled:text-slate-400"
                >
                  {exporting ? <Loader2 size={13} className="animate-spin" /> : <Download size={13} />}
                  {exporting
                    ? "Đang xử lý & tạo file..."
                    : excludeShortageItems
                    ? `Xuất ${selectedGroups.length} HĐ mẫu ${provider} (loại SP thiếu tồn)`
                    : selectedReadyGroups.length > 0
                    ? `Xuất ${selectedReadyGroups.length} HĐ mẫu ${provider}`
                    : `Chốt Đã hủy (${selectedShortageGroups.length} HĐ thiếu tồn)`}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
      {/* Modal Bảng Đối Soát DMS <-> HĐĐT chuẩn CreateOrderForm */}
      {reconcileModalOpen && data?.reconciliation && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-3">
          <div className="flex max-h-[90vh] w-full max-w-4xl flex-col overflow-hidden border border-slate-400 bg-white shadow-2xl">
            <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <CheckCircle2 size={17} className="text-red-500" />
                <span className="text-xs font-bold uppercase tracking-wide text-white">
                  Bảng đối soát dữ liệu DMS ↔ Hóa đơn điện tử ({data.from_date} → {data.to_date})
                </span>
              </div>
              <button
                type="button"
                onClick={() => setReconcileModalOpen(false)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>

            <div className="flex-1 space-y-3 overflow-y-auto p-3 text-xs">
              <div className="border border-slate-300 bg-white">
                <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold uppercase text-sky-800">
                  1. Phương trình cân đối tổng hợp
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left">
                    <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                      <tr>
                        <th className="px-2.5 py-1.5">Hạng mục đối soát</th>
                        <th className="px-2.5 py-1.5 text-center">Số đơn</th>
                        <th className="px-2.5 py-1.5 text-right">SL Bán</th>
                        <th className="px-2.5 py-1.5 text-right">SL KM</th>
                        <th className="px-2.5 py-1.5 text-right">Tiền trước thuế</th>
                      </tr>
                    </thead>
                    <tbody className="text-[11px]">
                      <tr className="border-b border-slate-100 font-semibold">
                        <td className="px-2.5 py-1.5 text-slate-800">Tổng nguồn DMS đã đồng bộ</td>
                        <td className="px-2.5 py-1.5 text-center">{formatNumber(data.reconciliation.dms_total_orders)}</td>
                        <td className="px-2.5 py-1.5 text-right">{formatNumber(data.reconciliation.dms_total_sale_qty)}</td>
                        <td className="px-2.5 py-1.5 text-right">{formatNumber(data.reconciliation.dms_total_promo_qty)}</td>
                        <td className="px-2.5 py-1.5 text-right">{formatNumber(data.reconciliation.dms_total_before_tax)}</td>
                      </tr>
                      <tr className="border-b border-slate-100 even:bg-amber-50/40 text-slate-600">
                        <td className="px-2.5 py-1.5">(-) Trừ: Đơn đã xuất HĐ trước đó</td>
                        <td className="px-2.5 py-1.5 text-center">{formatNumber(data.reconciliation.excluded_invoiced_orders)}</td>
                        <td className="px-2.5 py-1.5 text-right">-{formatNumber(data.reconciliation.excluded_invoiced_sale_qty)}</td>
                        <td className="px-2.5 py-1.5 text-right">-{formatNumber(data.reconciliation.excluded_invoiced_promo_qty)}</td>
                        <td className="px-2.5 py-1.5 text-right">-{formatNumber(data.reconciliation.excluded_invoiced_amount)}</td>
                      </tr>
                      <tr className="border-b border-slate-100 text-slate-600">
                        <td className="px-2.5 py-1.5">
                          (-) Trừ: SP không xuất HĐ ({data.reconciliation.excluded_non_invoice_lines} dòng)
                        </td>
                        <td className="px-2.5 py-1.5 text-center">{formatNumber(data.reconciliation.excluded_non_invoice_orders)}</td>
                        <td className="px-2.5 py-1.5 text-right">-{formatNumber(data.reconciliation.excluded_non_invoice_sale_qty)}</td>
                        <td className="px-2.5 py-1.5 text-right">-{formatNumber(data.reconciliation.excluded_non_invoice_promo_qty)}</td>
                        <td className="px-2.5 py-1.5 text-right">-{formatNumber(data.reconciliation.excluded_non_invoice_amount)}</td>
                      </tr>
                      {data.reconciliation.excluded_other_company_lines > 0 && (
                        <tr className="border-b border-slate-100 text-slate-600">
                          <td className="px-2.5 py-1.5">(-) Trừ: Thuộc công ty quản lý khác</td>
                          <td className="px-2.5 py-1.5 text-center">{formatNumber(data.reconciliation.excluded_other_company_orders)}</td>
                          <td className="px-2.5 py-1.5 text-right">-{formatNumber(data.reconciliation.excluded_other_company_sale_qty)}</td>
                          <td className="px-2.5 py-1.5 text-right">-{formatNumber(data.reconciliation.excluded_other_company_promo_qty)}</td>
                          <td className="px-2.5 py-1.5 text-right">-{formatNumber(data.reconciliation.excluded_other_company_amount)}</td>
                        </tr>
                      )}
                      <tr className="border-b border-slate-200 bg-sky-50/50 font-semibold text-sky-900">
                        <td className="px-2.5 py-1.5">(=) Số phải xuất HĐĐT (Lý thuyết)</td>
                        <td className="px-2.5 py-1.5 text-center">—</td>
                        <td className="px-2.5 py-1.5 text-right">{formatNumber(data.reconciliation.expected_sale_qty)}</td>
                        <td className="px-2.5 py-1.5 text-right">{formatNumber(data.reconciliation.expected_promo_qty)}</td>
                        <td className="px-2.5 py-1.5 text-right">{formatNumber(data.reconciliation.expected_before_tax)}</td>
                      </tr>
                      <tr className="border-b border-slate-200 font-bold text-slate-900">
                        <td className="px-2.5 py-1.5">Thực tế đã gom lên HĐĐT</td>
                        <td className="px-2.5 py-1.5 text-center">{formatNumber(data.reconciliation.invoice_orders)}</td>
                        <td className="px-2.5 py-1.5 text-right">{formatNumber(data.reconciliation.invoice_sale_qty)}</td>
                        <td className="px-2.5 py-1.5 text-right">{formatNumber(data.reconciliation.invoice_promo_qty)}</td>
                        <td className="px-2.5 py-1.5 text-right">{formatNumber(data.reconciliation.invoice_before_tax)}</td>
                      </tr>
                    </tbody>
                    <tfoot className="border-t border-slate-300 bg-slate-50 text-[11px] font-bold">
                      <tr className={data.reconciliation.is_matched ? "text-emerald-700" : "text-red-700"}>
                        <td className="px-2.5 py-2">
                          Chênh lệch ({data.reconciliation.is_matched ? "✓ Khớp 100%" : "⚠ Có chênh lệch"})
                        </td>
                        <td className="px-2.5 py-2 text-center">—</td>
                        <td className="px-2.5 py-2 text-right">{formatNumber(data.reconciliation.diff_sale_qty)}</td>
                        <td className="px-2.5 py-2 text-right">{formatNumber(data.reconciliation.diff_promo_qty)}</td>
                        <td className="px-2.5 py-2 text-right">{formatNumber(data.reconciliation.diff_before_tax)}</td>
                      </tr>
                    </tfoot>
                  </table>
                </div>
              </div>

              {data.reconciliation.excluded_non_invoice_details.length > 0 && (
                <div className="border border-slate-300 bg-white">
                  <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-2 text-[11px] font-bold uppercase text-sky-800">
                    2. Chi tiết các dòng SP không xuất HĐ đã loại trừ hợp lệ ({data.reconciliation.excluded_non_invoice_lines} dòng)
                  </div>
                  <div className="max-h-60 overflow-y-auto">
                    <table className="w-full border-collapse text-left">
                      <thead className="sticky top-0 bg-slate-100 text-[10px] font-semibold text-slate-600">
                        <tr>
                          <th className="px-2.5 py-1.5">Số đơn DMS</th>
                          <th className="px-2.5 py-1.5">Mã SP</th>
                          <th className="px-2.5 py-1.5">Tên sản phẩm</th>
                          <th className="px-2.5 py-1.5 text-right">SL Bán</th>
                          <th className="px-2.5 py-1.5 text-right">SL KM</th>
                          <th className="px-2.5 py-1.5 text-right">Tiền loại trừ</th>
                        </tr>
                      </thead>
                      <tbody className="text-[11px]">
                        {data.reconciliation.excluded_non_invoice_details.map((item, idx) => (
                          <tr
                            key={`${item.order_number}-${item.product_code}-${idx}`}
                            className="border-b border-slate-100 even:bg-amber-50/40"
                          >
                            <td className="whitespace-nowrap px-2.5 py-1 font-mono text-slate-700">{item.order_number}</td>
                            <td className="whitespace-nowrap px-2.5 py-1 font-mono font-semibold text-sky-800">{item.product_code}</td>
                            <td className="px-2.5 py-1 text-slate-700">{item.product_name || "—"}</td>
                            <td className="px-2.5 py-1 text-right">{formatNumber(item.sale_qty)}</td>
                            <td className="px-2.5 py-1 text-right">{formatNumber(item.promo_qty)}</td>
                            <td className="px-2.5 py-1 text-right font-medium">{formatNumber(item.amount)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>

            <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
              <span className="text-[10px] text-slate-500">
                Công thức: Tổng DMS gốc − Loại trừ hợp lệ = Số phải xuất HĐĐT.
              </span>
              <button
                type="button"
                onClick={() => setReconcileModalOpen(false)}
                className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
              >
                Đóng
              </button>
            </div>
          </div>
        </div>
      )}
      {manualModalOpen && (
        <CreateManualInvoiceRequestModal
          distributorId={distributorId}
          defaultDate={toDate}
          editRequest={editingManualRequest}
          onClose={() => {
            setManualModalOpen(false);
            setEditingManualRequest(null);
          }}
          onSaved={(reqCode, isEdit) => {
            setManualModalOpen(false);
            setEditingManualRequest(null);
            setMessage(
              isEdit
                ? `Đã cập nhật lệnh xuất hóa đơn thủ công ${reqCode}.`
                : `Đã tạo lệnh xuất hóa đơn thủ công ${reqCode}.`
            );
            void fetchConsolidation();
          }}
        />
      )}
    </div>
  );
}

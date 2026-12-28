"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Receipt,
  CheckCircle2,
  AlertCircle,
  RefreshCw,
  FileCode2,
  Send,
  FileCheck2,
  Eye,
  Search,
  Sparkles,
  Layers,
  ShieldCheck,
  FileSpreadsheet,
  X,
} from "lucide-react";
import PageHeader from "@/components/ui/PageHeader";
import Badge from "@/components/ui/Badge";
import Drawer from "@/components/ui/Drawer";
import ExportViettelSinvoiceModal from "@/components/sales/ExportViettelSinvoiceModal";
import DmsInvoiceConsolidationPanel from "@/components/sales/DmsInvoiceConsolidationPanel";
import TaxInventoryByMstPanel from "@/components/sales/TaxInventoryByMstPanel";
import AdjustInvoiceModal from "@/components/sales/AdjustInvoiceModal";
import {
  API_URL,
  apiFetch,
  clearPayloadIdempotencyKey,
  getOrCreatePayloadIdempotencyKey,
} from "@/lib/api";
import { useAuthSession } from "@/lib/auth-session";
import { useDistributorContext } from "@/lib/distributor-context";
import { formatVND } from "@/lib/format";

interface DistributorOption {
  id: number;
  code: string;
  name: string;
  tax_code: string;
  address: string;
}

interface InvoiceConfigOption {
  id: number;
  distributor_id: number;
  config_name: string;
  provider: string;
  invoice_template_code: string;
  invoice_series: string;
  default_vat_rate: number;
  combine_orders: boolean;
  promo_handling: string;
  discount_display: string;
  product_code_source: string;
  default_payment_method: string;
  is_default: boolean;
}

interface CandidateOrder {
  order_number: string;
  supplier_code: string;
  order_date: string;
  customer_code: string;
  customer_name: string;
  customer_tax_code: string;
  customer_address: string;
  item_count: number;
  total_quantity: number;
  total_promo_quantity: number;
  subtotal: number;
  discount: number;
  net_amount: number;
  invoice_info?: {
    invoice_id: number;
    invoice_number: string;
    invoice_series: string;
    provider: string;
    status: string;
  } | null;
}

interface PreviewLine {
  line_number: number;
  item_type: string;
  product_code: string;
  product_name: string;
  unit_name: string;
  quantity: number;
  unit_price: number;
  discount_rate: number;
  discount_amount: number;
  amount_before_tax: number;
  vat_rate: number;
  vat_amount: number;
  total_amount: number;
  source_order_number?: string;
}

interface PreviewDocument {
  distributor_id: number;
  distributor_code: string;
  distributor_name: string;
  seller_tax_code: string;
  seller_address: string;
  seller_phone: string;
  seller_bank_account: string;
  seller_bank_name: string;
  invoice_config_id: number;
  provider: string;
  invoice_template_code: string;
  invoice_series: string;
  supplier_code: string;
  source_order_numbers: string[];
  buyer_code: string;
  buyer_name: string;
  buyer_legal_name: string;
  buyer_tax_code: string;
  buyer_address: string;
  payment_method: string;
  subtotal_before_tax: number;
  discount_amount: number;
  vat_rate: number;
  vat_amount: number;
  total_payment: number;
  amount_in_words: string;
  note: string;
  form_layout_config: {
    header_title?: string;
    theme_color?: string;
    footer_note?: string;
  };
  items: PreviewLine[];
  provider_payload_preview: Record<string, unknown>;
}

interface IssuedInvoiceRecord {
  id: number;
  distributor_code: string;
  distributor_name: string;
  provider: string;
  invoice_template_code: string;
  invoice_series: string;
  invoice_number: string;
  tax_authority_code: string;
  transaction_id: string;
  other_id?: string;
  verify_code?: string;
  link_pdf_file?: string;
  provider_status?: string;
  provider_error?: string;
  status: string;
  supplier_code: string;
  source_order_numbers: string[];
  buyer_code: string;
  buyer_name: string;
  buyer_legal_name: string;
  buyer_tax_code: string;
  buyer_address: string;
  payment_method: string;
  subtotal_before_tax: number;
  discount_amount: number;
  vat_rate: number;
  vat_amount: number;
  total_payment: number;
  amount_in_words: string;
  note: string;
  issued_at: string | null;
  created_at?: string | null;
  items: PreviewLine[];
  provider_payload: Record<string, unknown>;
}

function normalizeInvoiceSearch(value: string): string {
  return value
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLocaleLowerCase("vi")
    .trim();
}

export default function EInvoiceGatewayPage() {
  const authSession = useAuthSession();
  const { effectiveDistributorId } = useDistributorContext();
  const [activeTab, setActiveTab] = useState<"consolidate" | "issue" | "history" | "tax_inventory">("consolidate");
  const [adjustingInvoice, setAdjustingInvoice] = useState<IssuedInvoiceRecord | null>(null);
  const [distributors, setDistributors] = useState<DistributorOption[]>([]);
  const [selectedDistId, setSelectedDistId] = useState<number | null>(
    effectiveDistributorId ?? authSession.distributorId ?? null
  );

  useEffect(() => {
    if (effectiveDistributorId !== null && effectiveDistributorId !== selectedDistId) {
      setSelectedDistId(effectiveDistributorId);
    }
  }, [effectiveDistributorId, selectedDistId]);
  const [invoiceConfigs, setInvoiceConfigs] = useState<InvoiceConfigOption[]>([]);
  const [selectedConfigId, setSelectedConfigId] = useState<number | null>(null);
  const [supplierFilter, setSupplierFilter] = useState<string>("");
  const [candidateOrders, setCandidateOrders] = useState<CandidateOrder[]>([]);
  const [selectedOrders, setSelectedOrders] = useState<string[]>([]);
  const [previewDocs, setPreviewDocs] = useState<PreviewDocument[]>([]);
  const [issuedList, setIssuedList] = useState<IssuedInvoiceRecord[]>([]);
  const [historySearch, setHistorySearch] = useState("");
  const [historyStatusFilter, setHistoryStatusFilter] = useState("ALL");
  const [historyProviderFilter, setHistoryProviderFilter] = useState("ALL");
  const [historyFromDate, setHistoryFromDate] = useState("");
  const [historyToDate, setHistoryToDate] = useState("");
  const [showPayloadJson, setShowPayloadJson] = useState(false);
  const [selectedHistoryInvoice, setSelectedHistoryInvoice] = useState<IssuedInvoiceRecord | null>(null);
  const [isExportViettelModalOpen, setIsExportViettelModalOpen] = useState(false);

  // Tùy chỉnh nhanh thông tin người mua trên Form Preview
  const [buyerOverride, setBuyerOverride] = useState({
    buyer_name: "",
    buyer_tax_code: "",
    buyer_address: "",
    payment_method: "",
  });
  const [lookingUpMst, setLookingUpMst] = useState(false);
  const [previewingIntrustPdf, setPreviewingIntrustPdf] = useState(false);
  const [cancellingDraftId, setCancellingDraftId] = useState<number | null>(null);
  const [publishingReviewDraftId, setPublishingReviewDraftId] = useState<number | null>(null);

  const [loading, setLoading] = useState(false);
  const [issuing, setIssuing] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  const loadData = useCallback(async (distId?: number | null, supCode?: string) => {
    setLoading(true);
    setError("");
    try {
      const distRes = await apiFetch(`${API_URL}/einvoice/distributors`);
      const distList: DistributorOption[] = distRes.ok ? await distRes.json() : [];
      setDistributors(distList);

      const effDistId =
        authSession.distributorId ?? distId ?? selectedDistId ?? (distList[0]?.id ?? null);
      if (effDistId && effDistId !== selectedDistId) {
        setSelectedDistId(effDistId);
      }

      const candParams = new URLSearchParams();
      if (effDistId) candParams.set("distributor_id", String(effDistId));
      if (supCode ?? supplierFilter) {
        candParams.set("supplier_code", supCode ?? supplierFilter);
      }
      const candQs = candParams.toString();
      const issuedParams = new URLSearchParams({ limit: "500" });
      if (effDistId) issuedParams.set("distributor_id", String(effDistId));

      const [cfgRes, ordRes, issRes] = await Promise.all([
        apiFetch(`${API_URL}/einvoice/invoice-configs${effDistId ? `?distributor_id=${effDistId}` : ""}`),
        apiFetch(`${API_URL}/einvoice/candidate-orders${candQs ? `?${candQs}` : ""}`),
        apiFetch(`${API_URL}/einvoice/issued?${issuedParams.toString()}`),
      ]);

      const cfgList: InvoiceConfigOption[] = cfgRes.ok ? await cfgRes.json() : [];
      setInvoiceConfigs(cfgList);
      const defaultCfg = cfgList.find((c) => c.is_default) || cfgList[0] || null;
      setSelectedConfigId((prev) =>
        cfgList.some((c) => c.id === prev) ? prev : (defaultCfg?.id ?? null)
      );

      if (ordRes.ok) {
        const ords: CandidateOrder[] = await ordRes.json();
        setCandidateOrders(ords);
      }
      if (issRes.ok) {
        setIssuedList(await issRes.json());
      }
    } catch {
      setError("Không thể tải dữ liệu Cổng Hóa Đơn Điện Tử.");
    } finally {
      setLoading(false);
    }
  }, [selectedDistId, supplierFilter]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  // Tự động sinh Preview mỗi khi người dùng chọn đơn hàng hoặc đổi Mẫu Form Hóa Đơn của NPP
  const generatePreview = useCallback(async () => {
    if (!selectedDistId || !selectedConfigId || selectedOrders.length === 0) {
      setPreviewDocs([]);
      return;
    }
    try {
      const cleanOverride: Record<string, string> = {};
      if (buyerOverride.buyer_name.trim()) cleanOverride.buyer_name = buyerOverride.buyer_name.trim();
      if (buyerOverride.buyer_tax_code.trim()) cleanOverride.buyer_tax_code = buyerOverride.buyer_tax_code.trim();
      if (buyerOverride.buyer_address.trim()) cleanOverride.buyer_address = buyerOverride.buyer_address.trim();
      if (buyerOverride.payment_method.trim()) cleanOverride.payment_method = buyerOverride.payment_method.trim();

      const res = await apiFetch(`${API_URL}/einvoice/preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          distributor_id: selectedDistId,
          invoice_config_id: selectedConfigId,
          order_numbers: selectedOrders,
          buyer_override: Object.keys(cleanOverride).length > 0 ? cleanOverride : undefined,
        }),
      });
      if (res.ok) {
        const data = await res.json();
        setPreviewDocs(data.documents || []);
      }
    } catch {
      // ignore preview error
    }
  }, [selectedDistId, selectedConfigId, selectedOrders, buyerOverride]);

  useEffect(() => {
    generatePreview();
  }, [generatePreview]);

  function toggleOrderSelection(orderNumber: string) {
    setSelectedOrders((prev) =>
      prev.includes(orderNumber)
        ? prev.filter((o) => o !== orderNumber)
        : [...prev, orderNumber]
    );
  }

  function toggleSelectAllCandidateOrders() {
    if (selectedOrders.length === candidateOrders.length && candidateOrders.length > 0) {
      setSelectedOrders([]);
    } else {
      setSelectedOrders(candidateOrders.map((o) => o.order_number));
    }
  }

  async function quickSyncSampleMultiSupplierOrders() {
    if (!selectedDistId) return;
    setLoading(true);
    setError("");
    setMessage("");
    try {
      const supRes = await apiFetch(
        `${API_URL}/einvoice/supplier-configs?distributor_id=${selectedDistId}`
      );
      const sups: Array<{ id: number; supplier_code: string }> = supRes.ok
        ? await supRes.json()
        : [];
      let totalOrders = 0;
      for (const s of sups) {
        if (s.supplier_code !== "VINAMILK") {
          const r = await apiFetch(`${API_URL}/einvoice/supplier-configs/${s.id}/sync-orders`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({}),
          });
          if (r.ok) {
            const d = await r.json();
            totalOrders += Number(d.synced_orders || 0);
          }
        }
      }
      setMessage(
        `Đã nạp & chuẩn hóa thành công ${totalOrders} đơn hàng từ các Nhà cung cấp của NPP đang chọn!`
      );
      await loadData(selectedDistId);
    } catch {
      setError("Không thể nạp đơn hàng mẫu từ các NCC.");
    } finally {
      setLoading(false);
    }
  }

  async function handleIssueInvoices(publishImmediately: boolean) {
    if (!selectedDistId || !selectedConfigId || selectedOrders.length === 0) return;
    setIssuing(true);
    setError("");
    setMessage("");
    try {
      const cleanOverride: Record<string, string> = {};
      if (buyerOverride.buyer_name.trim()) cleanOverride.buyer_name = buyerOverride.buyer_name.trim();
      if (buyerOverride.buyer_tax_code.trim()) cleanOverride.buyer_tax_code = buyerOverride.buyer_tax_code.trim();
      if (buyerOverride.buyer_address.trim()) cleanOverride.buyer_address = buyerOverride.buyer_address.trim();
      if (buyerOverride.payment_method.trim()) cleanOverride.payment_method = buyerOverride.payment_method.trim();

      const issuePayload = {
        distributor_id: selectedDistId,
        invoice_config_id: selectedConfigId,
        order_numbers: selectedOrders,
        publish_immediately: publishImmediately,
        buyer_override: Object.keys(cleanOverride).length > 0 ? cleanOverride : undefined,
      };
      const idempotencyKey = getOrCreatePayloadIdempotencyKey("einvoice-issue", issuePayload);

      const res = await apiFetch(`${API_URL}/einvoice/issue`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": idempotencyKey,
        },
        body: JSON.stringify(issuePayload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Không thể phát hành Hóa đơn điện tử.");
      clearPayloadIdempotencyKey("einvoice-issue");

      const nums = (data.invoices || [])
        .map(
          (i: { invoice_series: string; invoice_number?: string; provider: string }) =>
            `${i.provider} [${i.invoice_series} - Số: ${i.invoice_number || "NHÁP"}]`
        )
        .join(", ");
      setMessage(
        publishImmediately
          ? `Đã ký số & phát hành thành công ${data.issued_count} Hóa đơn điện tử: ${nums}`
          : `Đã lưu ${data.issued_count} Hóa đơn nháp: ${nums}`
      );
      setSelectedOrders([]);
      setPreviewDocs([]);
      await loadData(selectedDistId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi khi phát hành HĐĐT.");
    } finally {
      setIssuing(false);
    }
  }

  const currentConfig = invoiceConfigs.find((c) => c.id === selectedConfigId) ?? null;

  async function handleLookupIntrustMst() {
    const mst = buyerOverride.buyer_tax_code.trim();
    if (!mst) {
      setError("Vui lòng nhập Mã số thuế bên mua trước khi tra cứu.");
      return;
    }
    setLookingUpMst(true);
    setError("");
    setMessage("");
    try {
      const res = await apiFetch(`${API_URL}/einvoice/intrust/business-info`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tax_code: mst,
          distributor_id: selectedDistId || undefined,
          invoice_config_id: selectedConfigId || undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Không thể tra cứu MST trên IntrustDSS.");
      setBuyerOverride((prev) => ({
        ...prev,
        buyer_name: data.company_name || prev.buyer_name,
        buyer_address: data.address || prev.buyer_address,
      }));
      const statusSuffix = data.status_label
        ? ` — Trạng thái: ${data.status ? `[${data.status}] ` : ""}${data.status_label}`
        : "";
      setMessage(
        `Tra cứu MST ${data.tax_code || mst} thành công${data.company_name ? `: ${data.company_name}` : ""}${statusSuffix}`
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi tra cứu MST qua IntrustDSS.");
    } finally {
      setLookingUpMst(false);
    }
  }

  async function handleIntrustPdfPreview() {
    if (!selectedDistId || selectedOrders.length === 0) return;
    setPreviewingIntrustPdf(true);
    setError("");
    setMessage("");
    try {
      const cleanOverride: Record<string, string> = {};
      if (buyerOverride.buyer_name.trim()) cleanOverride.buyer_name = buyerOverride.buyer_name.trim();
      if (buyerOverride.buyer_tax_code.trim()) cleanOverride.buyer_tax_code = buyerOverride.buyer_tax_code.trim();
      if (buyerOverride.buyer_address.trim()) cleanOverride.buyer_address = buyerOverride.buyer_address.trim();
      if (buyerOverride.payment_method.trim()) cleanOverride.payment_method = buyerOverride.payment_method.trim();

      const res = await apiFetch(`${API_URL}/einvoice/intrust/preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          distributor_id: selectedDistId,
          invoice_config_id: selectedConfigId,
          order_numbers: selectedOrders,
          buyer_override: Object.keys(cleanOverride).length > 0 ? cleanOverride : undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Không thể xem trước PDF từ IntrustDSS.");
      const b64 = String(data.file_content || "").replace(/^data:application\/pdf;base64,/, "");
      const binary = window.atob(b64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) {
        bytes[i] = binary.charCodeAt(i);
      }
      const blob = new Blob([bytes], { type: "application/pdf" });
      window.open(URL.createObjectURL(blob), "_blank", "noopener,noreferrer");
      setMessage(`Đã mở bản xem trước PDF IntrustDSS (${data.file_name || "invoice_preview.pdf"}).`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi xem trước PDF IntrustDSS.");
    } finally {
      setPreviewingIntrustPdf(false);
    }
  }

  async function handlePreviewHistoryInvoice(inv: IssuedInvoiceRecord) {
    setError("");
    setMessage("");
    const previewWindow = window.open("", "_blank");
    if (!previewWindow) {
      setError("Trình duyệt đã chặn cửa sổ xem PDF. Hãy cho phép popup rồi thử lại.");
      return;
    }
    try {
      const res = await apiFetch(`${API_URL}/einvoice/issued/${inv.id}/intrust-preview`, {
        method: "POST",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Không thể xem trước PDF hóa đơn.");
      const b64 = String(data.file_content || "").replace(/^data:application\/pdf;base64,/, "");
      const binary = window.atob(b64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      const blobUrl = URL.createObjectURL(new Blob([bytes], { type: "application/pdf" }));
      previewWindow.location.href = blobUrl;
      setMessage(`Đã mở PDF xem trước của ${inv.buyer_name}.`);
    } catch (err) {
      previewWindow.close();
      setError(err instanceof Error ? err.message : "Lỗi xem trước PDF hóa đơn.");
    }
  }

  async function handlePublishReviewDraft(inv: IssuedInvoiceRecord) {
    const uncertain = inv.provider_status === "DMS_ISSUE_UNCERTAIN";
    const confirmText = uncertain
      ? `Chưa xác định được Intrust đã nhận hóa đơn của ${inv.buyer_name} hay chưa.\n\nHãy kiểm tra cổng Intrust trước. Chỉ xác nhận tiếp tục nếu chắc chắn hóa đơn chưa được tạo/phát hành.`
      : `Xác nhận phát hành hóa đơn cho ${inv.buyer_name}?\n\nTổng thanh toán: ${formatVND(inv.total_payment)}\nKý hiệu: ${inv.invoice_series}\n\nHành động này sẽ gửi chính payload đã duyệt sang Intrust.`;
    if (!window.confirm(confirmText)) return;

    setPublishingReviewDraftId(inv.id);
    setError("");
    setMessage("");
    try {
      const res = await apiFetch(
        `${API_URL}/einvoice/issued/${inv.id}/publish-intrust-review-draft`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ confirm_not_issued: uncertain }),
        },
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Không thể phát hành nháp Intrust.");
      if (data.status === "reconciled") {
        setMessage(data.message || "Đã đối soát hóa đơn đã tồn tại trên Intrust; không gửi lại.");
      } else {
        setMessage(data.message || "Đã gửi phát hành bản nháp đã duyệt sang Intrust.");
      }
      await loadData(selectedDistId);
    } catch (err) {
      const errorMessage =
        err instanceof Error ? err.message : "Lỗi phát hành nháp Intrust.";
      await loadData(selectedDistId);
      setError(errorMessage);
    } finally {
      setPublishingReviewDraftId(null);
    }
  }

  async function handleCancelDraftInvoice(inv: IssuedInvoiceRecord) {
    const intrustHint =
      inv.provider === "INTRUST" && inv.provider_status !== "DMS_REVIEW_PENDING"
        ? "\n\nLưu ý: Nếu bản nháp này đã gửi lên cổng IntrustDSS (GHI_TAM), vui lòng xóa thêm bản ghi tạm trên web portal IntrustDSS nếu cần."
        : "";
    if (
      !window.confirm(
        `Bạn có chắc muốn HỦY NHÁP hóa đơn #${inv.id} (${inv.invoice_series} - ${inv.buyer_name})?\n\nHệ thống sẽ chuyển trạng thái sang Đã hủy và nhả khóa các đơn hàng liên kết về trạng thái Chờ xuất.${intrustHint}`,
      )
    ) {
      return;
    }

    setCancellingDraftId(inv.id);
    setError("");
    setMessage("");
    try {
      const res = await apiFetch(`${API_URL}/einvoice/issued/${inv.id}/cancel-draft`, {
        method: "POST",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || "Không thể hủy hóa đơn nháp.");
      }
      setIssuedList((prev) =>
        prev.map((item) => (item.id === inv.id ? { ...item, status: "CANCELLED" } : item)),
      );
      setMessage(data.message || `Đã hủy hóa đơn nháp #${inv.id} và nhả khóa đơn hàng.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi khi hủy hóa đơn nháp.");
    } finally {
      setCancellingDraftId(null);
    }
  }

  const historyProviders = useMemo(
    () =>
      Array.from(
        new Set(issuedList.map((invoice) => invoice.provider.trim()).filter(Boolean)),
      ).sort((a, b) => a.localeCompare(b)),
    [issuedList],
  );

  const filteredIssuedList = useMemo(() => {
    const query = normalizeInvoiceSearch(historySearch);
    return issuedList.filter((invoice) => {
      if (historyStatusFilter !== "ALL" && invoice.status !== historyStatusFilter) {
        return false;
      }
      if (
        historyProviderFilter !== "ALL" &&
        invoice.provider.toUpperCase() !== historyProviderFilter
      ) {
        return false;
      }
      const invoiceDate = (invoice.issued_at || invoice.created_at || "").slice(0, 10);
      if (historyFromDate && (!invoiceDate || invoiceDate < historyFromDate)) return false;
      if (historyToDate && (!invoiceDate || invoiceDate > historyToDate)) return false;
      if (!query) return true;

      const searchText = normalizeInvoiceSearch(
        [
          invoice.provider,
          invoice.invoice_series,
          invoice.invoice_number,
          invoice.tax_authority_code,
          invoice.source_order_numbers.join(" "),
          invoice.buyer_code,
          invoice.buyer_name,
          invoice.buyer_legal_name,
          invoice.buyer_tax_code,
          invoice.transaction_id,
          invoice.other_id,
        ].join(" "),
      );
      return searchText.includes(query);
    });
  }, [
    issuedList,
    historySearch,
    historyStatusFilter,
    historyProviderFilter,
    historyFromDate,
    historyToDate,
  ]);

  const hasHistoryFilters = Boolean(
    historySearch ||
      historyStatusFilter !== "ALL" ||
      historyProviderFilter !== "ALL" ||
      historyFromDate ||
      historyToDate,
  );

  function clearHistoryFilters() {
    setHistorySearch("");
    setHistoryStatusFilter("ALL");
    setHistoryProviderFilter("ALL");
    setHistoryFromDate("");
    setHistoryToDate("");
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Cổng Xuất Hóa Đơn Điện Tử Đa Nhà Phân Phối"
        subtitle="Tự động sinh Form Hóa đơn theo quy chuẩn riêng của từng Nhà phân phối (MISA meInvoice, Viettel S-Invoice, VNPT e-Invoice, EasyInvoice)"
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <button
              onClick={() => setIsExportViettelModalOpen(true)}
              className="flex items-center gap-2 px-3.5 py-2 rounded-lg bg-emerald-700 hover:bg-emerald-800 text-white text-sm font-semibold shadow-sm transition-colors"
              title="Xuất file Excel theo đúng định dạng mẫu của Viettel S-Invoice (C26TTD)"
            >
              <FileSpreadsheet size={16} /> Xuất Excel Viettel S-Invoice (C26TTD)
            </button>
            <button
              onClick={quickSyncSampleMultiSupplierOrders}
              className="flex items-center gap-2 px-3.5 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-medium shadow-sm"
            >
              <Sparkles size={15} /> Đồng bộ nhanh Đơn đa NCC (Masan/Unilever)
            </button>
            <button
              onClick={() => loadData(selectedDistId)}
              className="flex items-center gap-2 px-3 py-2 rounded-lg border border-gray-200 bg-white text-gray-700 hover:bg-gray-50 text-sm font-medium"
            >
              <RefreshCw size={15} className={loading ? "animate-spin" : ""} /> Làm mới
            </button>
          </div>
        }
      />

      {error && (
        <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 flex items-center gap-2">
          <AlertCircle size={16} /> {error}
        </div>
      )}
      {message && (
        <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-700 flex items-center gap-2">
          <CheckCircle2 size={16} /> {message}
        </div>
      )}

      {/* Thanh chọn Mẫu hóa đơn điện tử */}
      <section className="flex flex-wrap items-center gap-3 rounded border border-slate-300 bg-white px-3 py-2 shadow-sm">
        <div className="flex min-w-0 flex-1 items-center gap-2 text-xs">
          <span className="inline-flex shrink-0 items-center gap-1 text-[11px] font-semibold text-slate-500">
            <Receipt size={13} className="text-amber-600" /> Mẫu HĐĐT:
          </span>
          <select
            value={selectedConfigId ?? ""}
            onChange={(e) => setSelectedConfigId(Number(e.target.value))}
            className="w-full min-w-0 max-w-xl rounded border border-slate-300 bg-white px-2 py-1 text-xs font-bold text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
          >
            {invoiceConfigs.map((c) => (
              <option key={c.id} value={c.id}>
                [{c.provider}] {c.config_name} — Mẫu: {c.invoice_template_code} | Ký hiệu: {c.invoice_series}
              </option>
            ))}
          </select>
        </div>
      </section>

      {/* Stat Cards (chỉ hiển thị ở tab Chọn Đơn Hàng & Xem Trước Form) */}
      {activeTab === "issue" && (
        <div className="grid grid-cols-2 overflow-hidden border border-slate-300 bg-white shadow-sm lg:grid-cols-3">
          {[
            {
              label: "Đơn chờ xuất",
              value: candidateOrders.filter((o) => !o.invoice_info).length,
              sub: `${candidateOrders.length} đơn đã đồng bộ`,
              icon: Layers,
              tone: "text-sky-700",
            },
            {
              label: "Đơn đang chọn",
              value: selectedOrders.length,
              sub: `${previewDocs.length} tờ hóa đơn`,
              icon: Receipt,
              tone: "text-amber-700",
            },
            {
              label: "Đã phát hành",
              value: issuedList.length,
              sub: `Nhà mạng: ${currentConfig?.provider || "MISA"}`,
              icon: ShieldCheck,
              tone: "text-emerald-700",
            },
          ].map((stat) => {
            const StatIcon = stat.icon;
            return (
              <div key={stat.label} className="flex items-center gap-2 border-b border-r border-slate-200 px-3 py-2.5 last:border-r-0">
                <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded border border-slate-200 bg-slate-50">
                  <StatIcon size={15} className={stat.tone} />
                </div>
                <div className="min-w-0">
                  <p className="truncate text-[10px] font-semibold text-slate-500">{stat.label}</p>
                  <p className={`text-sm font-bold tabular-nums ${stat.tone}`}>{stat.value}</p>
                  <p className="truncate text-[9px] text-slate-400">{stat.sub}</p>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Tabs */}
      <div className="flex flex-wrap border-b border-slate-300">
        <button
          onClick={() => setActiveTab("consolidate")}
          className={`flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-semibold transition-colors ${
            activeTab === "consolidate"
              ? "border-sky-500 bg-sky-50/50 text-sky-700"
              : "border-transparent text-slate-500 hover:bg-slate-50 hover:text-slate-800"
          }`}
        >
          <FileSpreadsheet size={16} /> Tổng Hợp DMS Theo Ngày & Xuất File HĐĐT
        </button>
        <button
          onClick={() => setActiveTab("issue")}
          className={`flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-semibold transition-colors ${
            activeTab === "issue"
              ? "border-sky-500 bg-sky-50/50 text-sky-700"
              : "border-transparent text-slate-500 hover:bg-slate-50 hover:text-slate-800"
          }`}
        >
          <Receipt size={16} /> Chọn Đơn Hàng & Xem Trước Form Hóa Đơn Động
        </button>
        <button
          onClick={() => setActiveTab("history")}
          className={`flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-semibold transition-colors ${
            activeTab === "history"
              ? "border-sky-500 bg-sky-50/50 text-sky-700"
              : "border-transparent text-slate-500 hover:bg-slate-50 hover:text-slate-800"
          }`}
        >
          <FileCheck2 size={16} /> Lịch sử hóa đơn ({issuedList.length})
        </button>
        <button
          onClick={() => setActiveTab("tax_inventory")}
          className={`flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-semibold transition-colors ${
            activeTab === "tax_inventory"
              ? "border-sky-500 bg-sky-50/50 text-sky-700"
              : "border-transparent text-slate-500 hover:bg-slate-50 hover:text-slate-800"
          }`}
        >
          <ShieldCheck size={16} /> Tồn Kho Thuế Theo MST
        </button>
      </div>

      {activeTab === "tax_inventory" && (
        <TaxInventoryByMstPanel distributorId={selectedDistId} />
      )}

      {activeTab === "consolidate" && (
        <DmsInvoiceConsolidationPanel
          distributorId={selectedDistId}
          invoiceConfigId={selectedConfigId}
          onReviewDraftCreated={(createdMessage) => {
            setMessage(createdMessage);
            setActiveTab("history");
            void loadData(selectedDistId);
          }}
          distributorLabel={
            distributors.find((d) => d.id === selectedDistId)
              ? `[${distributors.find((d) => d.id === selectedDistId)!.code}] ${distributors.find((d) => d.id === selectedDistId)!.name}`
              : undefined
          }
        />
      )}

      {activeTab === "issue" && (
        <div className="grid grid-cols-1 items-start gap-3 xl:grid-cols-12">
          {/* Cột trái: Danh sách đơn hàng từ các NCC */}
          <div className="overflow-hidden border border-slate-400 bg-white shadow-lg xl:col-span-5">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2">
              <div>
                <h3 className="text-[11px] font-bold uppercase text-sky-800">
                  Danh sách đơn hàng
                </h3>
                <p className="mt-0.5 text-[9px] text-slate-500">
                  Chọn đơn để xem trước form hóa đơn
                </p>
              </div>
              <select
                value={supplierFilter}
                onChange={(e) => {
                  const val = e.target.value;
                  setSupplierFilter(val);
                  loadData(selectedDistId, val);
                }}
                className="rounded border border-slate-300 bg-white px-2 py-1 text-[10px] font-medium text-slate-700 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
              >
                <option value="">Tất cả Nhà cung cấp</option>
                <option value="VINAMILK">VINAMILK</option>
                <option value="MASAN">MASAN</option>
                <option value="UNILEVER">UNILEVER</option>
                <option value="NESTLE">NESTLE</option>
              </select>
            </div>

            {/* Quick Action Toolbar for Candidates */}
            {candidateOrders.length > 0 && (
              <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50 px-3 py-2 text-[10px]">
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={toggleSelectAllCandidateOrders}
                    className="font-semibold text-sky-700 hover:text-sky-900"
                  >
                    {selectedOrders.length === candidateOrders.length
                      ? "Bỏ chọn tất cả"
                      : `Chọn tất cả (${candidateOrders.length})`}
                  </button>
                  <span className="text-gray-400">|</span>
                  <span className="text-gray-600 font-medium">
                    Đã chọn: <strong className="text-sky-800">{selectedOrders.length}</strong>
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => setIsExportViettelModalOpen(true)}
                  disabled={selectedOrders.length === 0}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-emerald-700 hover:bg-emerald-800 text-white font-semibold text-xs transition-colors disabled:opacity-50 disabled:cursor-not-allowed shadow-sm"
                  title="Xuất các đơn đang chọn ra file Excel mẫu Viettel S-Invoice"
                >
                  <FileSpreadsheet size={13} /> Xuất Viettel ({selectedOrders.length})
                </button>
              </div>
            )}

            <div className="max-h-[620px] overflow-y-auto divide-y divide-gray-100">
              {candidateOrders.length === 0 ? (
                <div className="p-8 text-center text-sm text-gray-500 space-y-3">
                  <p>Chưa có đơn hàng nào trong danh sách.</p>
                  <button
                    onClick={quickSyncSampleMultiSupplierOrders}
                    className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-sky-500 text-white text-xs font-semibold"
                  >
                    <Sparkles size={14} /> Nạp ngay đơn hàng mẫu Masan & Unilever
                  </button>
                </div>
              ) : (
                candidateOrders.map((ord) => {
                  const checked = selectedOrders.includes(ord.order_number);
                  return (
                    <label
                      key={ord.order_number}
                      className={`flex cursor-pointer items-start gap-2.5 border-b border-slate-100 px-3 py-2 transition-colors ${
                        checked ? "bg-sky-50/70" : "hover:bg-gray-50"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleOrderSelection(ord.order_number)}
                        className="mt-0.5 h-4 w-4 rounded border-gray-300 text-sky-600 focus:ring-sky-500"
                      />
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-1.5">
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[9px] font-bold text-slate-700">
                              {ord.supplier_code}
                            </span>
                            <span className="font-mono text-[11px] font-bold text-slate-800">
                              {ord.order_number}
                            </span>
                          </div>
                          {ord.invoice_info ? (
                            <span className="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 text-[10px] font-bold">
                              Đã xuất #{ord.invoice_info.invoice_number}
                            </span>
                          ) : (
                            <span className="text-xs font-bold text-sky-700">
                              {formatVND(ord.net_amount)}
                            </span>
                          )}
                        </div>
                        <p className="text-xs font-medium text-gray-800 mt-1 truncate">
                          {ord.customer_name}{" "}
                          <span className="text-gray-400">({ord.customer_code})</span>
                        </p>
                        <div className="flex items-center gap-3 text-[11px] text-gray-500 mt-0.5">
                          <span>Ngày: {ord.order_date}</span>
                          <span>•</span>
                          <span>{ord.item_count} SP</span>
                          {ord.total_promo_quantity > 0 && (
                            <>
                              <span>•</span>
                              <span className="text-amber-600 font-medium">
                                +{ord.total_promo_quantity} KM
                              </span>
                            </>
                          )}
                        </div>
                      </div>
                    </label>
                  );
                })
              )}
            </div>
          </div>

          {/* Cột phải: Bản Xem Trước Form Hóa Đơn Động (Dynamic Form Preview) */}
          <div className="space-y-3 xl:col-span-7">
            {previewDocs.length === 0 ? (
              <div className="min-h-72 border border-dashed border-slate-300 bg-white px-6 py-12 text-center">
                <Receipt size={32} className="mx-auto text-slate-300" />
                <h3 className="mt-2 text-sm font-bold text-slate-800">
                  Xem trước hóa đơn điện tử
                </h3>
                <p className="mx-auto mt-1 max-w-md text-[11px] leading-relaxed text-slate-500">
                  Chọn ít nhất một đơn ở danh sách bên trái để áp dụng mẫu <strong>{currentConfig?.provider || "NPP"}</strong> và xem trước thông tin bán hàng, thuế và người mua.
                </p>
              </div>
            ) : (
              <>
                {/* Khung tùy biến nhanh thông tin người mua */}
                <div className="space-y-2 border border-slate-300 bg-white p-3 shadow-sm">
                  <div className="flex items-center justify-between border-b border-sky-100 pb-2">
                    <span className="text-[10px] font-bold uppercase text-sky-800">
                      Thông tin người mua
                    </span>
                    <div className="flex items-center gap-3">
                      {currentConfig?.provider === "INTRUST" && (
                        <button
                          type="button"
                          disabled={previewingIntrustPdf || selectedOrders.length === 0}
                          onClick={() => void handleIntrustPdfPreview()}
                          className="flex items-center gap-1 text-xs font-semibold text-emerald-700 hover:text-emerald-800 disabled:opacity-50"
                        >
                          <Eye size={14} />{" "}
                          {previewingIntrustPdf ? "Đang tải PDF..." : "Xem trước PDF Intrust"}
                        </button>
                      )}
                      <button
                        onClick={() => setShowPayloadJson(!showPayloadJson)}
                        className="flex items-center gap-1.5 text-xs font-semibold text-sky-600 hover:text-sky-700"
                      >
                        <FileCode2 size={14} />{" "}
                        {showPayloadJson ? "Ẩn Payload API" : `Xem Payload chuẩn ${currentConfig?.provider}`}
                      </button>
                    </div>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-4 gap-2.5">
                    <input
                      value={buyerOverride.buyer_name}
                      onChange={(e) =>
                        setBuyerOverride({ ...buyerOverride, buyer_name: e.target.value })
                      }
                      placeholder="Đổi tên người mua..."
                      className="rounded border border-slate-300 px-2 py-1 text-xs focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
                    />
                    <div className="flex items-center gap-1">
                      <input
                        value={buyerOverride.buyer_tax_code}
                        onChange={(e) =>
                          setBuyerOverride({ ...buyerOverride, buyer_tax_code: e.target.value })
                        }
                        placeholder="Đổi Mã số thuế..."
                        className="w-full min-w-0 rounded border border-slate-300 px-2 py-1 text-xs font-mono focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
                      />
                      {currentConfig?.provider === "INTRUST" && (
                        <button
                          type="button"
                          disabled={lookingUpMst || !buyerOverride.buyer_tax_code.trim()}
                          onClick={() => void handleLookupIntrustMst()}
                          className="shrink-0 inline-flex items-center gap-1 rounded bg-sky-600 hover:bg-sky-700 px-2 py-1 text-[11px] font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
                          title="Tra cứu tên công ty & địa chỉ theo MST từ IntrustDSS"
                        >
                          <Search size={12} /> {lookingUpMst ? "..." : "Tra MST"}
                        </button>
                      )}
                    </div>
                    <input
                      value={buyerOverride.buyer_address}
                      onChange={(e) =>
                        setBuyerOverride({ ...buyerOverride, buyer_address: e.target.value })
                      }
                      placeholder="Đổi địa chỉ xuất HĐ..."
                      className="rounded border border-slate-300 px-2 py-1 text-xs focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
                    />
                    <select
                      value={buyerOverride.payment_method}
                      onChange={(e) =>
                        setBuyerOverride({ ...buyerOverride, payment_method: e.target.value })
                      }
                      className="rounded border border-slate-300 px-2 py-1 text-xs bg-white focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
                    >
                      <option value="">HTTT theo cấu hình ({currentConfig?.default_payment_method})</option>
                      <option value="TM/CK">TM/CK</option>
                      <option value="CK">Chuyển khoản (CK)</option>
                      <option value="TM">Tiền mặt (TM)</option>
                    </select>
                  </div>
                </div>

                {/* Danh sách tờ Hóa Đơn Preview */}
                {previewDocs.map((doc, idx) => {
                  const themeColor = doc.form_layout_config?.theme_color || "#0284c7";
                  return (
                    <div
                      key={idx}
                      className="overflow-hidden border border-slate-400 bg-white shadow-md"
                      style={{ borderColor: themeColor }}
                    >
                      {/* Header Tờ Hóa Đơn */}
                      <div
                        className="flex flex-col justify-between gap-2 px-3 py-2.5 text-white sm:flex-row sm:items-center"
                        style={{ backgroundColor: themeColor }}
                      >
                        <div>
                          <span className="text-[11px] font-bold uppercase tracking-wider bg-white/20 px-2.5 py-0.5 rounded">
                            Cổng HĐĐT: {doc.provider} • Tờ #{idx + 1}/{previewDocs.length}
                          </span>
                          <h2 className="text-lg font-extrabold mt-1">
                            {doc.form_layout_config?.header_title || "HÓA ĐƠN GIÁ TRỊ GIA TĂNG"}
                          </h2>
                          <p className="text-xs opacity-90">
                            Đơn hàng gốc: {doc.source_order_numbers.join(", ")} (Nguồn NCC:{" "}
                            {doc.supplier_code})
                          </p>
                        </div>
                        <div className="text-left sm:text-right text-xs bg-black/15 px-3.5 py-2 rounded-xl font-mono">
                          <div>Mẫu số: {doc.invoice_template_code}</div>
                          <div>Ký hiệu: {doc.invoice_series}</div>
                          <div>Số HĐ: [Cấp khi ký số]</div>
                        </div>
                      </div>

                      {/* Thông tin Đơn vị bán (NPP) & Người mua */}
                      <div className="space-y-3 p-3 text-xs">
                        <div className="grid grid-cols-1 gap-3 border border-slate-200 bg-slate-50 p-3 md:grid-cols-2">
                          <div className="space-y-1">
                            <p className="text-[10px] font-bold uppercase text-slate-400">
                              Đơn vị bán hàng (Nhà Phân Phối)
                            </p>
                            <p className="font-bold text-gray-900 text-sm">{doc.distributor_name}</p>
                            <p>
                              <strong>Mã số thuế:</strong>{" "}
                              <span className="font-mono font-bold text-sky-700">
                                {doc.seller_tax_code}
                              </span>
                            </p>
                            <p>
                              <strong>Địa chỉ:</strong> {doc.seller_address}
                            </p>
                            {doc.seller_bank_account && (
                              <p>
                                <strong>Số TK:</strong> {doc.seller_bank_account} —{" "}
                                {doc.seller_bank_name}
                              </p>
                            )}
                          </div>

                          <div className="space-y-1 border-t md:border-t-0 md:border-l border-slate-200 pt-3 md:pt-0 md:pl-4">
                            <p className="text-[10px] font-bold uppercase text-slate-400">
                              Thông tin Người mua hàng
                            </p>
                            <p className="font-bold text-gray-900 text-sm">{doc.buyer_name}</p>
                            <p>
                              <strong>Mã KH:</strong> {doc.buyer_code} • <strong>MST:</strong>{" "}
                              <span className="font-mono font-semibold">
                                {doc.buyer_tax_code || "Khách lẻ không lấy MST"}
                              </span>
                            </p>
                            <p>
                              <strong>Địa chỉ:</strong> {doc.buyer_address}
                            </p>
                            <p>
                              <strong>Hình thức thanh toán:</strong> {doc.payment_method}
                            </p>
                          </div>
                        </div>

                        {/* Bảng chi tiết hàng hóa dịch vụ */}
                        <div className="overflow-x-auto border border-gray-200 rounded-xl">
                          <table className="w-full text-xs text-left">
                            <thead className="bg-gray-100 text-gray-700 font-bold border-b border-gray-200">
                              <tr>
                                <th className="px-3 py-2 text-center">STT</th>
                                <th className="px-3 py-2">Mã hàng</th>
                                <th className="px-3 py-2">Tên hàng hóa, dịch vụ</th>
                                <th className="px-3 py-2 text-center">ĐVT</th>
                                <th className="px-3 py-2 text-right">SL</th>
                                <th className="px-3 py-2 text-right">Đơn giá</th>
                                <th className="px-3 py-2 text-right">Chiết khấu</th>
                                <th className="px-3 py-2 text-right">Thành tiền</th>
                                <th className="px-3 py-2 text-center">% VAT</th>
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-gray-100">
                              {doc.items.map((it) => (
                                <tr
                                  key={it.line_number}
                                  className={
                                    it.item_type === "PROMOTION"
                                      ? "bg-amber-50/60 text-amber-900"
                                      : it.item_type === "DISCOUNT"
                                      ? "bg-rose-50/60 text-rose-900 font-medium"
                                      : ""
                                  }
                                >
                                  <td className="px-3 py-2 text-center">{it.line_number}</td>
                                  <td className="px-3 py-2 font-mono font-semibold">
                                    {it.product_code}
                                  </td>
                                  <td className="px-3 py-2">{it.product_name}</td>
                                  <td className="px-3 py-2 text-center">{it.unit_name}</td>
                                  <td className="px-3 py-2 text-right font-semibold">
                                    {it.quantity}
                                  </td>
                                  <td className="px-3 py-2 text-right">
                                    {formatVND(it.unit_price)}
                                  </td>
                                  <td className="px-3 py-2 text-right">
                                    {it.discount_amount > 0 ? formatVND(it.discount_amount) : "0"}
                                  </td>
                                  <td className="px-3 py-2 text-right font-semibold">
                                    {formatVND(it.amount_before_tax)}
                                  </td>
                                  <td className="px-3 py-2 text-center">{it.vat_rate}%</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>

                        {/* Tổng kết tiền & Đọc số thành chữ */}
                        <div className="grid grid-cols-1 md:grid-cols-12 gap-4 items-center bg-gray-50 p-4 rounded-xl border border-gray-200">
                          <div className="md:col-span-7 space-y-1">
                            <p className="text-gray-600">
                              <strong>Số tiền viết bằng chữ:</strong>{" "}
                              <span className="italic font-semibold text-gray-900">
                                {doc.amount_in_words}
                              </span>
                            </p>
                            <p className="text-[11px] text-gray-500">{doc.note}</p>
                          </div>
                          <div className="md:col-span-5 space-y-1 text-right">
                            <div className="flex justify-between">
                              <span className="text-gray-500">Cộng tiền hàng (trước thuế):</span>
                              <span className="font-semibold">
                                {formatVND(doc.subtotal_before_tax)}
                              </span>
                            </div>
                            <div className="flex justify-between">
                              <span className="text-gray-500">Tổng chiết khấu thương mại:</span>
                              <span className="font-semibold text-amber-700">
                                {formatVND(doc.discount_amount)}
                              </span>
                            </div>
                            <div className="flex justify-between">
                              <span className="text-gray-500">
                                Tiền thuế GTGT ({doc.vat_rate}%):
                              </span>
                              <span className="font-semibold">{formatVND(doc.vat_amount)}</span>
                            </div>
                            <div className="flex justify-between text-sm font-extrabold text-sky-700 pt-1 border-t border-gray-200">
                              <span>Tổng cộng tiền thanh toán:</span>
                              <span>{formatVND(doc.total_payment)}</span>
                            </div>
                          </div>
                        </div>

                        {/* Hiển thị JSON Payload chuẩn của từng nhà mạng (MISA/Viettel/VNPT) */}
                        {showPayloadJson && (
                          <div className="bg-slate-900 text-slate-100 rounded-xl p-4 font-mono text-[11px] overflow-x-auto max-h-64">
                            <p className="text-sky-400 font-bold mb-2">
                              // Payload chuẩn tích hợp API {doc.provider}:
                            </p>
                            <pre>{JSON.stringify(doc.provider_payload_preview, null, 2)}</pre>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}

                {/* Thanh nút hành động Phát hành Hóa Đơn */}
                <div className="bg-white rounded-xl border border-gray-200 p-4 shadow-sm flex flex-wrap items-center justify-between gap-3">
                  <div className="text-xs text-gray-600">
                    Sẵn sàng tạo <strong>{previewDocs.length}</strong> Hóa đơn qua cổng{" "}
                    <strong>{currentConfig?.provider}</strong> (Ký hiệu:{" "}
                    <strong>{currentConfig?.invoice_series}</strong>)
                  </div>
                  <div className="flex items-center gap-2.5">
                    <button
                      disabled={issuing}
                      onClick={() => handleIssueInvoices(false)}
                      className="px-4 py-2 rounded-lg border border-gray-300 bg-white hover:bg-gray-50 text-gray-700 text-sm font-semibold"
                    >
                      Lưu Hóa Đơn Nháp
                    </button>
                    <button
                      disabled={issuing}
                      onClick={() => handleIssueInvoices(true)}
                      className="flex items-center gap-2 px-5 py-2 rounded-lg bg-sky-600 hover:bg-sky-700 text-white text-sm font-bold shadow-sm"
                    >
                      <Send size={15} /> Ký Số & Phát Hành HĐĐT ({previewDocs.length})
                    </button>
                  </div>
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {/* TAB 2: LỊCH SỬ HÓA ĐƠN ĐÃ PHÁT HÀNH */}
      {activeTab === "history" && (
        <div className="bg-white rounded-xl border border-gray-200 overflow-hidden shadow-sm">
          {issuedList.some((inv) => inv.provider === "INTRUST") && (
            <div className="flex items-center justify-between px-4 py-2.5 bg-sky-50/70 border-b border-sky-100 text-xs">
              <span className="text-sky-900 font-medium">
                Có hóa đơn kết nối trực tiếp <strong>IntrustDSS E-Invoice</strong>
              </span>
              <button
                type="button"
                onClick={async () => {
                  try {
                    const res = await apiFetch(`${API_URL}/einvoice/issued/intrust/sync-status`, {
                      method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ distributor_id: selectedDistId ?? undefined }),
                    });
                    const data = await res.json().catch(() => ({}));
                    if (!res.ok) {
                      alert(data.detail || "Không thể đồng bộ trạng thái IntrustDSS.");
                      return;
                    }
                    alert(`Đã đồng bộ trạng thái ${data.synced_count ?? 0} hóa đơn từ IntrustDSS.`);
                    window.location.reload();
                  } catch (err) {
                    alert(err instanceof Error ? err.message : "Lỗi đồng bộ trạng thái IntrustDSS.");
                  }
                }}
                className="px-3 py-1 rounded bg-sky-600 hover:bg-sky-700 text-white font-semibold transition-colors"
              >
                Đồng bộ trạng thái CQT (Intrust)
              </button>
            </div>
          )}
          <div className="border-b border-slate-200 bg-slate-50 px-3 py-2.5 space-y-2">
            <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-5">
              <label className="relative sm:col-span-2 xl:col-span-2">
                <Search
                  size={14}
                  className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400"
                />
                <input
                  type="search"
                  value={historySearch}
                  onChange={(event) => setHistorySearch(event.target.value)}
                  placeholder="Tìm khách hàng, MST, mã đơn, số HĐ, mã CQT..."
                  aria-label="Tìm hóa đơn trong lịch sử"
                  className="w-full rounded border border-slate-300 bg-white py-1.5 pl-8 pr-2 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
                />
              </label>
              <select
                value={historyProviderFilter}
                onChange={(event) => setHistoryProviderFilter(event.target.value)}
                aria-label="Lọc theo nhà mạng"
                className="w-full rounded border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
              >
                <option value="ALL">Tất cả nhà mạng</option>
                {historyProviders.map((providerName) => (
                  <option key={providerName} value={providerName.toUpperCase()}>
                    {providerName}
                  </option>
                ))}
              </select>
              <select
                value={historyStatusFilter}
                onChange={(event) => setHistoryStatusFilter(event.target.value)}
                aria-label="Lọc theo trạng thái hóa đơn"
                className="w-full rounded border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
              >
                <option value="ALL">Tất cả trạng thái</option>
                <option value="DRAFT">Nháp</option>
                <option value="ISSUED">Đã phát hành</option>
                <option value="SIGNED">Đã cấp mã CQT</option>
                <option value="ERROR">Lỗi</option>
                <option value="CANCELLED">Đã hủy</option>
                <option value="ADJUSTED">Đã điều chỉnh</option>
                <option value="REPLACED">Đã thay thế</option>
              </select>
              <div className="flex items-center gap-2">
                <input
                  type="date"
                  value={historyFromDate}
                  onChange={(event) => setHistoryFromDate(event.target.value)}
                  aria-label="Từ ngày tạo hóa đơn"
                  title="Từ ngày tạo hóa đơn"
                  className="min-w-0 flex-1 rounded border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
                />
                <span className="text-[10px] text-slate-400">đến</span>
                <input
                  type="date"
                  value={historyToDate}
                  onChange={(event) => setHistoryToDate(event.target.value)}
                  aria-label="Đến ngày tạo hóa đơn"
                  title="Đến ngày tạo hóa đơn"
                  className="min-w-0 flex-1 rounded border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
                />
              </div>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
              <span>
                Hiển thị <strong className="text-slate-700">{filteredIssuedList.length}</strong> /{" "}
                {issuedList.length} hóa đơn
              </span>
              {hasHistoryFilters && (
                <button
                  type="button"
                  onClick={clearHistoryFilters}
                  className="inline-flex items-center gap-1 rounded px-2 py-1 font-semibold text-sky-700 hover:bg-sky-50"
                >
                  <X size={12} /> Xóa bộ lọc
                </button>
              )}
            </div>
          </div>
          <table className="w-full text-sm text-left">
            <thead className="bg-gray-50 text-gray-600 text-xs uppercase border-b border-gray-200">
              <tr>
                <th className="px-4 py-3">Nhà mạng</th>
                <th className="px-4 py-3">Ký hiệu / Số HĐ</th>
                <th className="px-4 py-3">Mã Cơ Quan Thuế</th>
                <th className="px-4 py-3">Đơn hàng gốc</th>
                <th className="px-4 py-3">Khách hàng</th>
                <th className="px-4 py-3 text-right">Tổng thanh toán</th>
                <th className="px-4 py-3 text-center">Trạng thái</th>
                <th className="px-4 py-3 text-right">Chi tiết</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {filteredIssuedList.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-gray-400">
                    {issuedList.length === 0
                      ? "Chưa có hóa đơn điện tử nào."
                      : "Không tìm thấy hóa đơn phù hợp với bộ lọc."}
                  </td>
                </tr>
              ) : (
                filteredIssuedList.map((inv) => (
                  <tr key={inv.id} className="hover:bg-gray-50">
                    <td className="px-4 py-3">
                      <span className="px-2.5 py-0.5 rounded bg-amber-100 text-amber-800 font-bold text-xs">
                        {inv.provider}
                      </span>
                    </td>
                    <td className="px-4 py-3 font-mono">
                      <span className="text-gray-500">{inv.invoice_series}</span> •{" "}
                      <strong className="text-sky-700">{inv.invoice_number}</strong>
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-emerald-700">
                      {inv.tax_authority_code || "Chưa cấp mã"}
                    </td>
                    <td className="px-4 py-3 text-xs font-mono">
                      {inv.source_order_numbers.join(", ")}
                    </td>
                    <td className="px-4 py-3">
                      <div className="font-medium text-gray-900">{inv.buyer_name}</div>
                      <div className="text-xs text-gray-400">MST: {inv.buyer_tax_code || "—"}</div>
                    </td>
                    <td className="px-4 py-3 text-right font-bold text-gray-900">
                      {formatVND(inv.total_payment)}
                    </td>
                    <td className="px-4 py-3 text-center">
                      <Badge
                        variant={
                          inv.status === "ISSUED" || inv.status === "SIGNED"
                            ? "success"
                            : inv.status === "REPLACED" || inv.status === "CANCELLED" || inv.status === "ERROR"
                            ? "danger"
                            : "warning"
                        }
                      >
                        {inv.status === "SIGNED"
                          ? "Đã cấp mã CQT"
                          : inv.status === "ISSUED"
                          ? "Đã phát hành"
                          : inv.status === "ADJUSTED"
                          ? "Đã điều chỉnh"
                          : inv.status === "REPLACED"
                          ? "Đã thay thế"
                          : inv.status === "CANCELLED"
                          ? "Đã hủy"
                          : inv.status === "ERROR"
                          ? "Lỗi CQT"
                          : "Nháp"}
                      </Badge>
                      {inv.provider_status && (
                        <div className="text-[10px] text-gray-500 mt-0.5">
                          {inv.provider_status === "DMS_REVIEW_PENDING"
                            ? "Nháp nội bộ · Chờ duyệt"
                            : inv.provider_status === "DMS_ISSUING"
                              ? "Đang gửi Intrust"
                              : inv.provider_status === "DMS_ISSUE_UNCERTAIN"
                                ? "Cần đối soát Intrust"
                                : inv.provider_status === "DMS_PUBLISH_REJECTED"
                                  ? "Intrust từ chối"
                                  : inv.provider_status}
                        </div>
                      )}
                      {inv.provider_error && (
                        <div className="text-[10px] text-red-600 mt-0.5 max-w-[160px] truncate" title={inv.provider_error}>
                          {inv.provider_error}
                        </div>
                      )}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex flex-wrap items-center justify-end gap-2.5">
                        {inv.provider === "INTRUST" &&
                          inv.status === "DRAFT" &&
                          (inv.provider_status === "DMS_REVIEW_PENDING" ||
                            inv.provider_status === "DMS_ISSUE_UNCERTAIN") && (
                            <button
                              type="button"
                              disabled={publishingReviewDraftId === inv.id}
                              onClick={() => void handlePublishReviewDraft(inv)}
                              className="text-sky-700 hover:underline text-xs font-bold disabled:opacity-50"
                              title={
                                inv.provider_status === "DMS_ISSUE_UNCERTAIN"
                                  ? "Đối soát theo mã hóa đơn; chỉ gửi lại sau khi xác nhận chưa tạo trên Intrust"
                                  : "Phát hành chính payload nháp đã duyệt"
                              }
                            >
                              {publishingReviewDraftId === inv.id
                                ? "Đang xử lý..."
                                : inv.provider_status === "DMS_ISSUE_UNCERTAIN"
                                  ? "Đối soát / gửi lại"
                                  : "Phát hành"}
                            </button>
                          )}
                        {inv.link_pdf_file && (
                          <a
                            href={inv.link_pdf_file}
                            target="_blank"
                            rel="noreferrer"
                            className="text-emerald-700 hover:underline text-xs font-semibold"
                            title={inv.verify_code ? `Mã tra cứu: ${inv.verify_code}` : "Tải file PDF hóa đơn"}
                          >
                            PDF
                          </a>
                        )}
                        {inv.provider === "INTRUST" &&
                          inv.status === "DRAFT" &&
                          !inv.link_pdf_file && (
                            <button
                              type="button"
                              onClick={() => void handlePreviewHistoryInvoice(inv)}
                              className="text-emerald-700 hover:underline text-xs font-semibold"
                              title="Xem PDF từ đúng payload nháp đã lưu"
                            >
                              PDF xem trước
                            </button>
                          )}
                        {(inv.status === "DRAFT" || inv.status === "ERROR") &&
                          inv.provider_status !== "DMS_ISSUING" &&
                          inv.provider_status !== "DMS_ISSUE_UNCERTAIN" && (
                          <button
                            type="button"
                            disabled={cancellingDraftId === inv.id}
                            onClick={() => void handleCancelDraftInvoice(inv)}
                            className="text-red-700 hover:underline text-xs font-semibold disabled:opacity-50"
                            title="Hủy bản hóa đơn nháp trên DMS và nhả khóa đơn hàng để xuất lại"
                          >
                            {cancellingDraftId === inv.id ? "Đang hủy..." : "Hủy nháp"}
                          </button>
                        )}
                        {inv.status !== "CANCELLED" && inv.status !== "REPLACED" && inv.status !== "DRAFT" && (
                          <button
                            type="button"
                            onClick={() => setAdjustingInvoice(inv)}
                            className="text-amber-700 hover:underline text-xs font-semibold"
                            title="Lập hóa đơn điều chỉnh giảm (trả hàng) hoặc thay thế theo NĐ 123"
                          >
                            ĐC / Thay thế
                          </button>
                        )}
                        <button
                          onClick={() => setSelectedHistoryInvoice(inv)}
                          className="inline-flex items-center gap-1 text-sky-600 hover:underline text-xs font-semibold"
                        >
                          <Eye size={14} /> Xem HĐ
                        </button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      {/* Modal Điều chỉnh giảm / Thay thế Hóa đơn (NĐ 123) */}
      {adjustingInvoice && (
        <AdjustInvoiceModal
          invoice={adjustingInvoice}
          onClose={() => setAdjustingInvoice(null)}
          onSuccess={(msg) => {
            setMessage(msg);
            void loadData(selectedDistId);
          }}
        />
      )}

      {/* Drawer xem chi tiết Hóa Đơn đã phát hành */}
      <Drawer
        open={Boolean(selectedHistoryInvoice)}
        onClose={() => setSelectedHistoryInvoice(null)}
        title={
          selectedHistoryInvoice
            ? `Chi tiết HĐĐT #${selectedHistoryInvoice.invoice_number} (${selectedHistoryInvoice.provider})`
            : ""
        }
        size="2xl"
      >
        {selectedHistoryInvoice && (
          <div className="p-5 space-y-4 text-xs">
            <div className="bg-emerald-50 border border-emerald-200 rounded-xl p-3.5 space-y-1">
              <div className="font-bold text-emerald-900 text-sm">
                Số hóa đơn: {selectedHistoryInvoice.invoice_series} -{" "}
                {selectedHistoryInvoice.invoice_number}
              </div>
              <div>
                <strong>Mã của Cơ quan Thuế:</strong>{" "}
                <span className="font-mono font-bold text-emerald-800">
                  {selectedHistoryInvoice.tax_authority_code || "Đang chờ cấp mã"}
                </span>
              </div>
              <div>
                <strong>Đơn hàng DMS gốc:</strong>{" "}
                {selectedHistoryInvoice.source_order_numbers.join(", ")}
              </div>
            </div>

            <div className="border border-gray-200 rounded-xl overflow-hidden">
              <table className="w-full text-left">
                <thead className="bg-gray-50 border-b border-gray-200">
                  <tr>
                    <th className="px-3 py-2">#</th>
                    <th className="px-3 py-2">Mã SP</th>
                    <th className="px-3 py-2">Tên hàng hóa</th>
                    <th className="px-3 py-2 text-right">SL</th>
                    <th className="px-3 py-2 text-right">Đơn giá</th>
                    <th className="px-3 py-2 text-right">Thành tiền</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-100">
                  {selectedHistoryInvoice.items.map((it) => (
                    <tr key={it.line_number}>
                      <td className="px-3 py-2">{it.line_number}</td>
                      <td className="px-3 py-2 font-mono">{it.product_code}</td>
                      <td className="px-3 py-2">{it.product_name}</td>
                      <td className="px-3 py-2 text-right">{it.quantity}</td>
                      <td className="px-3 py-2 text-right">{formatVND(it.unit_price)}</td>
                      <td className="px-3 py-2 text-right font-semibold">
                        {formatVND(it.amount_before_tax)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="bg-gray-50 p-3.5 rounded-xl border border-gray-200 space-y-1">
              <div className="flex justify-between">
                <span>Tiền trước thuế:</span>
                <strong>{formatVND(selectedHistoryInvoice.subtotal_before_tax)}</strong>
              </div>
              <div className="flex justify-between">
                <span>Tiền thuế GTGT ({selectedHistoryInvoice.vat_rate}%):</span>
                <strong>{formatVND(selectedHistoryInvoice.vat_amount)}</strong>
              </div>
              <div className="flex justify-between text-sm font-bold text-sky-700 pt-1 border-t border-gray-200">
                <span>Tổng thanh toán:</span>
                <span>{formatVND(selectedHistoryInvoice.total_payment)}</span>
              </div>
              <p className="italic text-gray-600 pt-1">
                Bằng chữ: {selectedHistoryInvoice.amount_in_words}
              </p>
            </div>

            <div className="bg-slate-900 text-slate-100 rounded-xl p-3 font-mono text-[11px] overflow-x-auto max-h-60">
              <p className="text-sky-400 font-bold mb-1">
                // Payload đã gửi sang {selectedHistoryInvoice.provider}:
              </p>
              <pre>{JSON.stringify(selectedHistoryInvoice.provider_payload, null, 2)}</pre>
            </div>
          </div>
        )}
      </Drawer>

      {/* Modal Xuất Excel Viettel S-Invoice */}
      <ExportViettelSinvoiceModal
        isOpen={isExportViettelModalOpen}
        onClose={() => setIsExportViettelModalOpen(false)}
        selectedOrderNumbers={selectedOrders}
        candidateOrders={candidateOrders}
        distributorId={selectedDistId}
        onSuccess={(msg) => setMessage(msg)}
      />
    </div>
  );
}

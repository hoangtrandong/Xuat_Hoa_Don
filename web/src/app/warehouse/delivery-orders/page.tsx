"use client";

import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Calendar,
  CheckCircle2,
  ChevronDown,
  ClipboardCheck,
  Clock3,
  Eye,
  Layers,
  Loader2,
  Merge,
  Plus,
  Printer,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  Truck,
  UserCheck,
  Wallet,
  X,
} from "lucide-react";
import PageHeader from "@/components/ui/PageHeader";
import StatCard from "@/components/ui/StatCard";
import Badge from "@/components/ui/Badge";
import CreateDeliveryOrdersModal from "@/components/delivery-orders/CreateDeliveryOrdersModal";
import BulkAssignDriverModal from "@/components/delivery-orders/BulkAssignDriverModal";
import DispatchDeliveryOrdersModal from "@/components/delivery-orders/DispatchDeliveryOrdersModal";
import BatchDOPrintModal from "@/components/delivery-orders/BatchDOPrintModal";
import DeliveryOrderDetailModal, {
  type DeliveryOrderRecord,
} from "@/components/delivery-orders/DeliveryOrderDetailModal";
import UnregisteredDmsProductsAlert from "@/components/delivery-orders/UnregisteredDmsProductsAlert";
import { API_URL, apiFetch } from "@/lib/api";
import { useAuthSession } from "@/lib/auth-session";
import { useDistributorContext } from "@/lib/distributor-context";
import { formatDateTime, formatNumber, formatVNDFull, splitCartons } from "@/lib/format";

interface MergeSuggestionGroup {
  group_key: string;
  merge_date: string | null;
  store_id: number | null;
  store_name: string | null;
  customer_code: string | null;
  customer_name: string | null;
  delivery_order_ids: number[];
  delivery_order_codes: string[];
  order_count: number;
  total_qty: number;
  total_amount: number;
  delivery_orders: Array<{
    id: number;
    code: string;
    status: string;
    order_count: number;
    total_qty: number;
    total_amount: number;
    planned_date?: string | null;
    created_at: string | null;
    orders: Array<{
      order_number: string;
      order_date: string | null;
      total_qty: number;
      amount: number;
    }>;
    items: Array<{
      source_order_number: string | null;
      sku: string;
      product_name: string;
      invoice_product_code: string | null;
      invoice_product_name: string | null;
      unit_name: string | null;
      sale_qty: number;
      promo_qty: number;
      quantity: number;
      unit_price: number;
      discount_amount: number;
      amount: number;
    }>;
  }>;
}

type StatusTab = "ALL" | "DRAFT" | "ASSIGNED" | "IN_TRANSIT" | "DELIVERED" | "ISSUES" | "MASTER";
type DatePreset = "TODAY" | "YESTERDAY" | "7D" | "THIS_MONTH" | "ALL" | "CUSTOM";
type DateFieldType = "order_date" | "planned_date" | "created_at";

function toLocalISODate(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function formatISODateVN(isoDate: string | null | undefined): string {
  if (!isoDate) return "—";
  const parts = isoDate.slice(0, 10).split("-");
  if (parts.length !== 3) return isoDate;
  return `${parts[2]}/${parts[1]}/${parts[0]}`;
}

function getDOMergeDate(
  o: {
    planned_date?: string | null;
    created_at?: string | null;
    orders?: Array<{ order_date?: string | null }>;
  },
  dateField: DateFieldType = "order_date"
): string {
  if (dateField === "order_date" && Array.isArray(o.orders)) {
    const firstOrderDate = o.orders.find((ord) => ord.order_date)?.order_date;
    if (firstOrderDate) return firstOrderDate.slice(0, 10);
  }
  if (dateField === "created_at" && o.created_at) {
    const raw =
      o.created_at.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(o.created_at)
        ? o.created_at
        : `${o.created_at}Z`;
    const dt = new Date(raw);
    if (!Number.isNaN(dt.getTime())) {
      const vn = new Date(dt.getTime() + 7 * 60 * 60 * 1000);
      return vn.toISOString().slice(0, 10);
    }
  }
  if (o.planned_date) return o.planned_date.slice(0, 10);
  if (o.created_at) {
    const raw =
      o.created_at.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(o.created_at)
        ? o.created_at
        : `${o.created_at}Z`;
    const dt = new Date(raw);
    if (!Number.isNaN(dt.getTime())) {
      const vn = new Date(dt.getTime() + 7 * 60 * 60 * 1000);
      return vn.toISOString().slice(0, 10);
    }
  }
  return "";
}

function formatSuggestionDateLabel(
  sg: MergeSuggestionGroup,
  dateField: DateFieldType
): string {
  const dates = Array.from(
    new Set(
      (sg.delivery_orders || [])
        .map((d) => getDOMergeDate(d, dateField))
        .filter(Boolean)
    )
  ).sort();
  if (dates.length === 0) return formatISODateVN(sg.merge_date);
  if (dates.length === 1) return formatISODateVN(dates[0]);
  const first = dates[0];
  const last = dates[dates.length - 1];
  const firstParts = first.split("-");
  const lastParts = last.split("-");
  if (firstParts[0] === lastParts[0]) {
    return `${firstParts[2]}/${firstParts[1]} – ${lastParts[2]}/${lastParts[1]}/${lastParts[0]}`;
  }
  return `${formatISODateVN(first)} – ${formatISODateVN(last)}`;
}

function getDatePresetRange(preset: Exclude<DatePreset, "CUSTOM">): { from: string; to: string } {
  const today = new Date();
  if (preset === "ALL") return { from: "", to: "" };
  if (preset === "TODAY") {
    const s = toLocalISODate(today);
    return { from: s, to: s };
  }
  if (preset === "YESTERDAY") {
    const y = new Date(today);
    y.setDate(y.getDate() - 1);
    const s = toLocalISODate(y);
    return { from: s, to: s };
  }
  if (preset === "7D") {
    const start = new Date(today);
    start.setDate(start.getDate() - 6);
    return { from: toLocalISODate(start), to: toLocalISODate(today) };
  }
  const monthStart = new Date(today.getFullYear(), today.getMonth(), 1);
  return { from: toLocalISODate(monthStart), to: toLocalISODate(today) };
}

interface DispatchPrintItem {
  sku: string;
  name: string;
  unit: string;
  boxesPerCarton: number | null;
  quantity: number;
  amount: number;
  sourceOrderNumbers: Set<string>;
}

function escapePrintHtml(value: string): string {
  return value.replace(/[&<>"']/g, (character) => {
    const entities: Record<string, string> = {
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    };
    return entities[character];
  });
}

function getPrintBoxesPerCarton(item: DeliveryOrderRecord["items"][number]): number | null {
  const boxesPerCarton = item.effective_boxes_per_carton ?? item.boxes_per_carton;
  return Number.isFinite(boxesPerCarton) && boxesPerCarton >= 1
    ? boxesPerCarton
    : null;
}

function collectDispatchPrintItems(deliveryOrders: DeliveryOrderRecord[]): DispatchPrintItem[] {
  const itemsByKey = new Map<string, DispatchPrintItem>();
  for (const deliveryOrder of deliveryOrders) {
    for (const item of deliveryOrder.items || []) {
      const sku = (item.invoice_product_code || item.sku || "").trim();
      const unit = item.unit_name?.trim() || "";
      const boxesPerCarton = getPrintBoxesPerCarton(item);
      const key = [
        item.product_id,
        sku.toUpperCase(),
        unit.toUpperCase(),
        boxesPerCarton ?? "unknown",
      ].join("|");
      const existing = itemsByKey.get(key);
      const printItem = existing || {
        sku: sku || "—",
        name: item.invoice_product_name?.trim() || item.product_name?.trim() || "—",
        unit: unit || "—",
        boxesPerCarton,
        quantity: 0,
        amount: 0,
        sourceOrderNumbers: new Set<string>(),
      };
      if (Number.isFinite(item.quantity)) printItem.quantity += item.quantity;
      if (Number.isFinite(item.amount)) printItem.amount += item.amount;
      if (item.source_order_number) {
        printItem.sourceOrderNumbers.add(item.source_order_number);
      }
      itemsByKey.set(key, printItem);
    }
  }
  return Array.from(itemsByKey.values()).sort((a, b) =>
    a.sku.localeCompare(b.sku, "vi"),
  );
}

function formatPrintPackaging(quantity: number, boxesPerCarton: number | null): string {
  if (boxesPerCarton === null) return "Chưa có quy cách";
  if (boxesPerCarton <= 1) return "Không áp dụng";
  const cartons = Math.floor(quantity / boxesPerCarton);
  const loose = quantity % boxesPerCarton;
  return `${cartons.toLocaleString("vi-VN")}T / ${loose.toLocaleString("vi-VN")}L`;
}

interface MultiSelectOption {
  value: string;
  label: string;
  count: number;
}

function MultiSelectDropdown({
  label,
  options,
  selected,
  onChange,
}: {
  label: string;
  options: MultiSelectOption[];
  selected: string[];
  onChange: (next: string[]) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function handleOutside(e: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    document.addEventListener("mousedown", handleOutside);
    return () => document.removeEventListener("mousedown", handleOutside);
  }, [open]);

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter((o) => o.label.toLowerCase().includes(q));
  }, [options, query]);

  function toggleValue(val: string) {
    onChange(selected.includes(val) ? selected.filter((x) => x !== val) : [...selected, val]);
  }

  return (
    <div ref={containerRef} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1.5 text-xs font-medium transition-colors ${
          selected.length > 0
            ? "border-sky-500 bg-sky-50 text-sky-800 font-semibold"
            : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
        }`}
      >
        <span>
          {label}
          {selected.length > 0 ? ` (${selected.length})` : ` (${options.length})`}
        </span>
        {selected.length > 0 && (
          <span
            role="button"
            tabIndex={0}
            onClick={(e) => {
              e.stopPropagation();
              onChange([]);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.stopPropagation();
                onChange([]);
              }
            }}
            className="rounded-full p-0.5 hover:bg-sky-200/70"
            title="Xóa lọc"
          >
            <X size={11} />
          </span>
        )}
        <ChevronDown size={13} className="text-slate-400" />
      </button>

      {open && (
        <div className="absolute left-0 z-30 mt-1 w-72 rounded border border-slate-300 bg-white shadow-lg">
          <div className="border-b border-slate-200 p-2">
            <div className="relative">
              <Search
                size={12}
                className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400"
              />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={`Tìm ${label.toLowerCase()}...`}
                className="w-full rounded border border-slate-300 py-1 pl-6 pr-2 text-xs text-slate-800 focus:border-sky-500 focus:outline-none"
              />
            </div>
            <div className="mt-1.5 flex items-center justify-between text-[10px]">
              <button
                type="button"
                onClick={() => onChange(visible.map((v) => v.value))}
                className="font-semibold text-sky-700 hover:underline"
              >
                Chọn tất cả ({visible.length})
              </button>
              <button
                type="button"
                onClick={() => onChange([])}
                className="font-semibold text-rose-600 hover:underline"
              >
                Bỏ chọn
              </button>
            </div>
          </div>
          <div className="max-h-56 overflow-y-auto py-1">
            {visible.length === 0 ? (
              <div className="px-3 py-3 text-center text-xs text-slate-400">
                Không có dữ liệu phù hợp.
              </div>
            ) : (
              visible.map((opt) => {
                const checked = selected.includes(opt.value);
                return (
                  <label
                    key={opt.value}
                    className={`flex cursor-pointer items-center justify-between gap-2 px-2.5 py-1.5 text-xs hover:bg-sky-50 ${
                      checked ? "bg-sky-50/70 font-semibold text-sky-900" : "text-slate-700"
                    }`}
                  >
                    <span className="flex min-w-0 items-center gap-2">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleValue(opt.value)}
                        className="h-3.5 w-3.5 shrink-0 rounded border-slate-300 text-sky-600 focus:ring-sky-500"
                      />
                      <span className="truncate">{opt.label}</span>
                    </span>
                    <span className="shrink-0 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-600">
                      {opt.count} DO
                    </span>
                  </label>
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export default function DeliveryOrdersPage() {
  const [orders, setOrders] = useState<DeliveryOrderRecord[]>([]);
  const [suggestions, setSuggestions] = useState<MergeSuggestionGroup[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");

  const [activeTab, setActiveTab] = useState<StatusTab>("ALL");
  const [datePreset, setDatePreset] = useState<DatePreset>("7D");
  const [dateField, setDateField] = useState<DateFieldType>("order_date");
  const [dateFrom, setDateFrom] = useState<string>(() => getDatePresetRange("7D").from);
  const [dateTo, setDateTo] = useState<string>(() => getDatePresetRange("7D").to);
  const [includeBacklog, setIncludeBacklog] = useState<boolean>(false);
  const [selectedEmployees, setSelectedEmployees] = useState<string[]>([]);
  const [selectedRoutes, setSelectedRoutes] = useState<string[]>([]);
  const [routeSort, setRouteSort] = useState<"none" | "asc" | "desc">("none");
  const [selectedStores, setSelectedStores] = useState<string[]>([]);
  const [selectedSuppliers, setSelectedSuppliers] = useState<string[]>([]);
  const [search, setSearch] = useState("");
  const [orderNumberSearch, setOrderNumberSearch] = useState("");
  const [debouncedOrderNumber, setDebouncedOrderNumber] = useState("");
  const [selectedIds, setSelectedIds] = useState<number[]>([]);

  const session = useAuthSession();
  const { effectiveDistributorId } = useDistributorContext();
  const [onlyMyOrders, setOnlyMyOrders] = useState(false);
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [showBulkAssignModal, setShowBulkAssignModal] = useState(false);
  const [showSuggestionsModal, setShowSuggestionsModal] = useState(false);
  const [suggestionSearch, setSuggestionSearch] = useState("");
  const [expandedSuggestionKey, setExpandedSuggestionKey] = useState<string | null>(null);
  const [selectedSuggestionDOs, setSelectedSuggestionDOs] = useState<Record<string, number[]>>({});
  const [mergingGroupKey, setMergingGroupKey] = useState<string | null>(null);
  const [dispatchDOs, setDispatchDOs] = useState<DeliveryOrderRecord[]>([]);
  const [batchPrintDOs, setBatchPrintDOs] = useState<DeliveryOrderRecord[] | null>(null);
  const [detailDO, setDetailDO] = useState<DeliveryOrderRecord | null>(null);
  const [merging, setMerging] = useState(false);

  useEffect(() => {
    const t = setTimeout(() => {
      setDebouncedOrderNumber(orderNumberSearch.trim());
    }, 350);
    return () => clearTimeout(t);
  }, [orderNumberSearch]);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams({ limit: "500" });
      if (effectiveDistributorId !== null) {
        params.set("distributor_id", String(effectiveDistributorId));
      }
      if (debouncedOrderNumber) {
        params.set("order_number", debouncedOrderNumber);
      } else {
        if (dateFrom) params.set("date_from", dateFrom);
        if (dateTo) params.set("date_to", dateTo);
        if (dateFrom || dateTo) {
          params.set("date_field", dateField);
          params.set("include_backlog", includeBacklog ? "true" : "false");
        }
      }
      const sugParams = new URLSearchParams();
      if (effectiveDistributorId !== null) {
        sugParams.set("distributor_id", String(effectiveDistributorId));
      }
      if (dateFrom) sugParams.set("date_from", dateFrom);
      if (dateTo) sugParams.set("date_to", dateTo);
      if (dateFrom || dateTo) sugParams.set("date_field", dateField);
      const sugQs = sugParams.toString();
      const [doRes, sugRes] = await Promise.all([
        apiFetch(`${API_URL}/delivery-orders?${params.toString()}`),
        apiFetch(`${API_URL}/delivery-orders/merge-suggestions${sugQs ? `?${sugQs}` : ""}`),
      ]);
      if (!doRes.ok) throw new Error("Không thể tải danh sách Lệnh Giao Hàng (DO).");
      const [doData, sugData] = await Promise.all([
        doRes.json() as Promise<DeliveryOrderRecord[]>,
        sugRes.ok ? (sugRes.json() as Promise<MergeSuggestionGroup[]>) : Promise.resolve([]),
      ]);
      setOrders(doData);
      setSuggestions(sugData);
      setSelectedIds([]);
      setSelectedSuggestionDOs({});
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi tải Lệnh Giao Hàng.");
    } finally {
      setLoading(false);
    }
  }, [dateFrom, dateTo, dateField, includeBacklog, debouncedOrderNumber, effectiveDistributorId]);

  useEffect(() => {
    const timer = window.setTimeout(() => void loadData(), 0);
    return () => window.clearTimeout(timer);
  }, [loadData]);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(""), 5000);
    return () => clearTimeout(t);
  }, [toast]);

  const activeOrders = useMemo(
    () => orders.filter((o) => o.status !== "CANCELLED"),
    [orders]
  );
  const deliveryOrdersById = useMemo(
    () => new Map(orders.map((order) => [order.id, order])),
    [orders]
  );

  const stats = useMemo(() => {
    const draft = activeOrders.filter((o) => o.status === "DRAFT").length;
    const inFlight = activeOrders.filter((o) =>
      ["ASSIGNED", "IN_TRANSIT"].includes(o.status)
    ).length;
    const delivered = activeOrders.filter((o) => o.status === "DELIVERED").length;
    const totalCod = activeOrders
      .filter((o) => ["DRAFT", "ASSIGNED", "IN_TRANSIT"].includes(o.status))
      .reduce((s, o) => s + Number(o.total_amount || 0), 0);
    return { total: activeOrders.length, draft, inFlight, delivered, totalCod };
  }, [activeOrders]);

  const employeeOptions = useMemo(() => {
    const map = new Map<string, { value: string; label: string; count: number }>();
    for (const o of activeOrders) {
      const hasEmp = Boolean(o.employee_id || (o.employee_name || "").trim() || (o.employee_code || "").trim());
      const value = hasEmp
        ? o.employee_id
          ? `EMP:${o.employee_id}`
          : `EMP_NAME:${(o.employee_name || o.employee_code || "").trim().toLowerCase()}`
        : "__UNASSIGNED__";
      const label = hasEmp
        ? `${(o.employee_name || o.employee_code || "").trim()}${
            o.employee_name && o.employee_code ? ` (${o.employee_code})` : ""
          }`
        : "Chưa phân công NVGH";
      const prev = map.get(value);
      if (prev) {
        prev.count += 1;
      } else {
        map.set(value, { value, label, count: 1 });
      }
    }
    return Array.from(map.values()).sort((a, b) => {
      if (a.value === "__UNASSIGNED__") return 1;
      if (b.value === "__UNASSIGNED__") return -1;
      return b.count - a.count || a.label.localeCompare(b.label, "vi");
    });
  }, [activeOrders]);

  const routeOptions = useMemo(() => {
    const map = new Map<string, { value: string; label: string; count: number }>();
    for (const o of activeOrders) {
      const rt = (o.store_route || "").trim();
      const value = rt || "__NONE__";
      const label = rt || "Chưa phân tuyến";
      const prev = map.get(value);
      if (prev) {
        prev.count += 1;
      } else {
        map.set(value, { value, label, count: 1 });
      }
    }
    return Array.from(map.values()).sort((a, b) => {
      if (a.value === "__NONE__") return 1;
      if (b.value === "__NONE__") return -1;
      return b.count - a.count || a.label.localeCompare(b.label, "vi");
    });
  }, [activeOrders]);

  const storeOptions = useMemo(() => {
    const map = new Map<string, { key: string; label: string; count: number }>();
    for (const o of activeOrders) {
      const key = o.store_id ? `STORE:${o.store_id}` : `CUST:${(o.customer_code || "").toUpperCase()}`;
      if (!key || key === "CUST:") continue;
      const label = o.store_name || o.customer_name || o.customer_code || "Chưa rõ";
      const prev = map.get(key);
      if (prev) {
        prev.count += 1;
      } else {
        map.set(key, { key, label, count: 1 });
      }
    }
    return Array.from(map.values()).sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  }, [activeOrders]);

  const supplierOptions = useMemo(() => {
    const map = new Map<string, number>();
    for (const o of activeOrders) {
      for (const sup of o.suppliers || []) {
        map.set(sup, (map.get(sup) || 0) + 1);
      }
    }
    return Array.from(map.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }, [activeOrders]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    const result = activeOrders.filter((o) => {
      if (activeTab === "DRAFT" && o.status !== "DRAFT") return false;
      if (activeTab === "ASSIGNED" && o.status !== "ASSIGNED") return false;
      if (activeTab === "IN_TRANSIT" && o.status !== "IN_TRANSIT") return false;
      if (activeTab === "DELIVERED" && o.status !== "DELIVERED") return false;
      if (activeTab === "ISSUES" && !["PARTIAL_DELIVERED", "FAILED"].includes(o.status)) return false;
      if (activeTab === "MASTER" && !o.is_master) return false;

      if (onlyMyOrders) {
        const meUser = (session.username || "").trim().toLowerCase();
        const meName = (session.fullName || "").trim().toLowerCase();
        const matchesMe =
          (meUser && (o.sales_employee_code || "").trim().toLowerCase() === meUser) ||
          (meUser && (o.employee_code || "").trim().toLowerCase() === meUser) ||
          (meUser && (o.created_by || "").trim().toLowerCase() === meUser) ||
          (meName && (o.sales_employee_name || "").trim().toLowerCase().includes(meName)) ||
          (meName && (o.employee_name || "").trim().toLowerCase().includes(meName));
        if (!matchesMe) return false;
      }

      if (selectedEmployees.length > 0) {
        const hasEmp = Boolean(o.employee_id || (o.employee_name || "").trim() || (o.employee_code || "").trim());
        const empKey = hasEmp
          ? o.employee_id
            ? `EMP:${o.employee_id}`
            : `EMP_NAME:${(o.employee_name || o.employee_code || "").trim().toLowerCase()}`
          : "__UNASSIGNED__";
        if (!selectedEmployees.includes(empKey)) return false;
      }

      if (selectedRoutes.length > 0) {
        const routeKey = (o.store_route || "").trim() || "__NONE__";
        if (!selectedRoutes.includes(routeKey)) return false;
      }

      if (selectedStores.length > 0) {
        const key = o.store_id ? `STORE:${o.store_id}` : `CUST:${(o.customer_code || "").toUpperCase()}`;
        if (!selectedStores.includes(key)) return false;
      }

      if (selectedSuppliers.length > 0) {
        const doSuppliers = o.suppliers || [];
        if (!selectedSuppliers.some((sup) => doSuppliers.includes(sup))) return false;
      }

      if (!q) return true;
      return (
        (o.code || "").toLowerCase().includes(q) ||
        (o.store_name || "").toLowerCase().includes(q) ||
        (o.store_route || "").toLowerCase().includes(q) ||
        (o.customer_code || "").toLowerCase().includes(q) ||
        (o.customer_name || "").toLowerCase().includes(q) ||
        (o.employee_code || "").toLowerCase().includes(q) ||
        (o.employee_name || "").toLowerCase().includes(q) ||
        (o.delivery_request_code || "").toLowerCase().includes(q) ||
        (o.suppliers || []).some((s) => s.toLowerCase().includes(q)) ||
        o.sources.some((s) => (s.order_number || "").toLowerCase().includes(q)) ||
        (o.items || []).some((it) => (it.source_order_number || "").toLowerCase().includes(q))
      );
    });

    if (routeSort === "none") return result;

    return [...result].sort((a, b) => {
      const ra = (a.store_route || "").trim();
      const rb = (b.store_route || "").trim();
      if (!ra && !rb) return 0;
      if (!ra) return routeSort === "asc" ? 1 : -1;
      if (!rb) return routeSort === "asc" ? -1 : 1;
      const cmp = ra.localeCompare(rb, "vi", { numeric: true, sensitivity: "base" });
      return routeSort === "asc" ? cmp : -cmp;
    });
  }, [activeOrders, activeTab, selectedEmployees, selectedRoutes, selectedStores, selectedSuppliers, search, routeSort]);

  const hasActiveFilters =
    activeTab !== "ALL" ||
    selectedEmployees.length > 0 ||
    selectedRoutes.length > 0 ||
    selectedStores.length > 0 ||
    selectedSuppliers.length > 0 ||
    search.trim() !== "" ||
    orderNumberSearch.trim() !== "" ||
    datePreset !== "7D" ||
    dateField !== "order_date" ||
    includeBacklog;

  function handleApplyPreset(preset: Exclude<DatePreset, "CUSTOM">) {
    const range = getDatePresetRange(preset);
    setDatePreset(preset);
    setDateFrom(range.from);
    setDateTo(range.to);
    setSelectedIds([]);
  }

  function handleResetFilters() {
    const def = getDatePresetRange("7D");
    setActiveTab("ALL");
    setDatePreset("7D");
    setDateField("order_date");
    setDateFrom(def.from);
    setDateTo(def.to);
    setIncludeBacklog(false);
    setSelectedEmployees([]);
    setSelectedRoutes([]);
    setSelectedStores([]);
    setSelectedSuppliers([]);
    setSearch("");
    setOrderNumberSearch("");
    setDebouncedOrderNumber("");
    setSelectedIds([]);
  }

  const selectedRecords = useMemo(
    () => activeOrders.filter((o) => selectedIds.includes(o.id)),
    [activeOrders, selectedIds]
  );

  const suggestionSummary = useMemo(() => {
    let totalDOs = 0;
    let totalOrders = 0;
    let totalAmount = 0;
    for (const sg of suggestions) {
      totalDOs += sg.delivery_order_ids.length;
      totalOrders += sg.order_count || 0;
      totalAmount += Number(sg.total_amount || 0);
    }
    return { totalDOs, totalOrders, totalAmount };
  }, [suggestions]);

  const filteredSuggestions = useMemo(() => {
    const q = suggestionSearch.trim().toLowerCase();
    if (!q) return suggestions;
    return suggestions.filter(
      (sg) =>
        (sg.store_name || "").toLowerCase().includes(q) ||
        (sg.customer_name || "").toLowerCase().includes(q) ||
        (sg.customer_code || "").toLowerCase().includes(q) ||
        (sg.merge_date || "").toLowerCase().includes(q) ||
        formatISODateVN(sg.merge_date).toLowerCase().includes(q) ||
        (sg.delivery_order_codes || []).some((c) => c.toLowerCase().includes(q)) ||
        (sg.delivery_orders || []).some((d) =>
          (d.orders || []).some((ord) => (ord.order_number || "").toLowerCase().includes(q))
        )
    );
  }, [suggestions, suggestionSearch]);

  const canDispatchSelected =
    selectedRecords.length > 0 && selectedRecords.every((o) => o.status === "DRAFT");

  const unassignedSelectedDOs = useMemo(
    () => selectedRecords.filter((o) => !o.employee_id),
    [selectedRecords]
  );

  const allSelectedHaveDriver =
    selectedRecords.length > 0 && unassignedSelectedDOs.length === 0;

  function getStoreMergeKey(o: DeliveryOrderRecord): string {
    if (o.store_id != null) return `STORE:${o.store_id}`;
    const cc = (o.customer_code || "").trim().toUpperCase();
    return cc ? `CUST:${cc}` : "";
  }

  function summarizeDOCartons(d: DeliveryOrderRecord): {
    cartons: number;
    loose: number;
    totalQty: number;
    hasUnconfigured: boolean;
  } {
    const items = d.items || [];
    if (items.length === 0) {
      const q = Number(d.total_qty || 0);
      return { cartons: 0, loose: q, totalQty: q, hasUnconfigured: false };
    }
    let cartons = 0;
    let loose = 0;
    let totalQty = 0;
    let hasUnconfigured = false;
    for (const it of items) {
      const qty = Number(it.quantity || 0);
      const bpc = Number(it.effective_boxes_per_carton ?? it.boxes_per_carton ?? 1);
      if (bpc <= 1) hasUnconfigured = true;
      const split = splitCartons(qty, bpc);
      cartons += split.cartons;
      loose += split.looseBoxes;
      totalQty += qty;
    }
    return {
      cartons,
      loose,
      totalQty: totalQty || Number(d.total_qty || 0),
      hasUnconfigured,
    };
  }

  const mergeableSelectedGroups = useMemo(() => {
    const map = new Map<string, { key: string; label: string; ids: number[] }>();
    for (const o of selectedRecords) {
      if (o.status !== "DRAFT") continue;
      const storeKey = getStoreMergeKey(o);
      if (!storeKey) continue;
      const drPart = o.delivery_request_id != null ? String(o.delivery_request_id) : "NONE";
      const gKey = `${storeKey}|DR:${drPart}`;
      const existing = map.get(gKey);
      if (existing) {
        existing.ids.push(o.id);
      } else {
        map.set(gKey, {
          key: gKey,
          label: o.store_name || o.customer_name || o.customer_code || "Cửa hàng",
          ids: [o.id],
        });
      }
    }
    return Array.from(map.values()).filter((g) => g.ids.length >= 2);
  }, [selectedRecords]);

  const mergeableSelectedDOCount = useMemo(
    () => mergeableSelectedGroups.reduce((s, g) => s + g.ids.length, 0),
    [mergeableSelectedGroups]
  );

  const canMergeSelected = mergeableSelectedGroups.length > 0;

  const selectedCartonSummary = useMemo(() => {
    let cartons = 0;
    let loose = 0;
    let totalQty = 0;
    for (const o of selectedRecords) {
      const s = summarizeDOCartons(o);
      cartons += s.cartons;
      loose += s.loose;
      totalQty += s.totalQty;
    }
    return { cartons, loose, totalQty };
  }, [selectedRecords]);

  const smartMergeButtonLabel =
    mergeableSelectedGroups.length === 0
      ? "Ghép DO Tổng (0 nhóm cùng KH)"
      : mergeableSelectedGroups.length === 1 && selectedRecords.length === mergeableSelectedDOCount
        ? `Ghép DO Tổng (${mergeableSelectedDOCount} DO)`
        : `Ghép DO Tổng (${mergeableSelectedGroups.length} KH · ${mergeableSelectedDOCount} DO)`;

  function toggleSelect(id: number) {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  }

  function toggleSuggestionDO(groupKey: string, id: number) {
    setSelectedSuggestionDOs((prev) => {
      const selectedForGroup = prev[groupKey] ?? [];
      const nextForGroup = selectedForGroup.includes(id)
        ? selectedForGroup.filter((selectedId) => selectedId !== id)
        : [...selectedForGroup, id];
      return { ...prev, [groupKey]: nextForGroup };
    });
  }

  async function handleMerge(ids: number[], label?: string, groupKey?: string) {
    setMerging(true);
    setMergingGroupKey(groupKey ?? null);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/merge`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ delivery_order_ids: ids }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể gộp Lệnh Giao Hàng.");
      setToast(
        `Đã gộp thành DO Tổng ${data.code} (${data.order_count} đơn)${label ? ` cho ${label}` : ""}!`
      );
      await loadData();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi khi gộp DO Tổng.");
    } finally {
      setMerging(false);
      setMergingGroupKey(null);
    }
  }

  async function handleMergeSelectedGroups() {
    if (mergeableSelectedGroups.length === 0) return;
    if (mergeableSelectedGroups.length === 1) {
      const g = mergeableSelectedGroups[0];
      await handleMerge(g.ids, g.label);
      return;
    }
    setMerging(true);
    setError("");
    let okGroups = 0;
    let okDOs = 0;
    const failedLabels: string[] = [];
    try {
      for (const g of mergeableSelectedGroups) {
        const res = await apiFetch(`${API_URL}/delivery-orders/merge`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ delivery_order_ids: g.ids }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          failedLabels.push(`${g.label}: ${data.detail ?? "Lỗi"}`);
        } else {
          okGroups += 1;
          okDOs += g.ids.length;
        }
      }
      if (okGroups > 0) {
        setToast(`Đã gộp thành công ${okGroups} DO Tổng (${okDOs} DO lẻ) theo từng Cửa hàng!`);
      }
      if (failedLabels.length > 0) {
        setError(`Một số nhóm không gộp được: ${failedLabels.join("; ")}`);
      }
      setSelectedIds([]);
      await loadData();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi khi gộp DO Tổng.");
    } finally {
      setMerging(false);
    }
  }

  async function handleMergeAllSuggestions() {
    setMerging(true);
    setError("");
    try {
      const sugParams = new URLSearchParams();
      if (dateFrom) sugParams.set("date_from", dateFrom);
      if (dateTo) sugParams.set("date_to", dateTo);
      if (dateFrom || dateTo) sugParams.set("date_field", dateField);
      const sugQs = sugParams.toString();
      const res = await apiFetch(
        `${API_URL}/delivery-orders/merge-all-suggestions${sugQs ? `?${sugQs}` : ""}`,
        {
          method: "POST",
        }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể gộp tất cả gợi ý.");
      const count = Array.isArray(data) ? data.length : 0;
      setToast(`Đã gộp tự động thành công ${count} DO Tổng theo từng ngày & Cửa hàng!`);
      setShowSuggestionsModal(false);
      await loadData();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi gộp tất cả gợi ý.");
    } finally {
      setMerging(false);
    }
  }

  function renderStatusBadge(d: Pick<DeliveryOrderRecord, "status" | "partial_settled" | "settled_order_numbers">) {
    switch (d.status) {
      case "DRAFT":
        return <Badge variant="default">Mới tạo (Chờ xếp xe)</Badge>;
      case "ASSIGNED":
        return <Badge variant="info">Đã xếp xe (Chờ xuất)</Badge>;
      case "IN_TRANSIT":
        return <Badge variant="warning">Đang đi giao</Badge>;
      case "DELIVERED":
        return <Badge variant="success">Giao thành công</Badge>;
      case "PARTIAL_DELIVERED":
        if (d.partial_settled) {
          return (
            <div className="flex flex-col items-start gap-0.5">
              <Badge variant="info">Đã chốt giao 1 phần</Badge>
              {(d.settled_order_numbers || []).length > 0 && (
                <span className="font-mono text-[10px] text-sky-700 dark:text-sky-400">
                  → {(d.settled_order_numbers || []).join(", ")}
                </span>
              )}
            </div>
          );
        }
        return <Badge variant="warning">Giao 1 phần (Chờ chốt SL)</Badge>;
      case "FAILED":
        return <Badge variant="danger">Giao thất bại</Badge>;
      default:
        return <Badge variant="default">{status}</Badge>;
    }
  }

  return (
    <div className={selectedRecords.length > 0 ? "space-y-5 pb-20" : "space-y-5"}>
      <PageHeader
        title="Lệnh Giao Hàng (DO & DO Tổng)"
        subtitle="Tạo DO từ đơn hàng, gộp nhiều đơn cùng Cửa hàng thành DO Tổng, tách DO và xếp DO lên xe xuất kho không cần Excel"
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => void loadData()}
              className="inline-flex items-center gap-1.5 rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              <RefreshCw size={13} className={loading ? "animate-spin" : ""} />
              Làm mới
            </button>
            {canMergeSelected && (
              <button
                type="button"
                disabled={merging}
                onClick={() => void handleMergeSelectedGroups()}
                title="Tự động gộp các DO cùng Cửa hàng & cùng Phiếu xuất kho trong khoảng ngày đang lọc"
                className="inline-flex items-center gap-1.5 rounded bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-700 disabled:opacity-50"
              >
                {merging ? <Loader2 size={13} className="animate-spin" /> : <Merge size={13} />}
                {smartMergeButtonLabel}
              </button>
            )}
            {canDispatchSelected && (
              <>
                <button
                  type="button"
                  onClick={() => setShowBulkAssignModal(true)}
                  className="inline-flex items-center gap-1.5 rounded bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700"
                >
                  <UserCheck size={13} />
                  Gán NVGH ({selectedRecords.length})
                  {unassignedSelectedDOs.length > 0 && (
                    <span className="rounded border border-amber-300/50 bg-slate-950/40 px-1.5 py-0.5 text-[10px] font-bold text-amber-200 whitespace-nowrap">
                      {unassignedSelectedDOs.length} chưa gán
                    </span>
                  )}
                </button>
                <button
                  type="button"
                  disabled={!allSelectedHaveDriver}
                  onClick={() => setDispatchDOs(selectedRecords)}
                  title={
                    allSelectedHaveDriver
                      ? "Kiểm tra tồn kho FEFO & gửi yêu cầu xuất kho tới Thủ kho"
                      : `Vui lòng gán nhân viên giao hàng cho ${unassignedSelectedDOs.length} DO chưa có NVGH trước khi yêu cầu xuất kho`
                  }
                  className="inline-flex items-center gap-1.5 rounded bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:cursor-not-allowed disabled:bg-slate-300 disabled:text-slate-500"
                >
                  <Truck size={13} />
                  Check FEFO &amp; Xuất Tổng ({selectedRecords.length})
                </button>
                <button
                  type="button"
                  onClick={() => {
                    const win = window.open("", "_blank", "width=1024,height=760");
                    if (!win) return;
                    // Phần 1: Gom tổng theo Mã SP
                    const skuMap = new Map<string, { sku: string; name: string; unit: string; bpc: number | null; qty: number; amount: number }>();
                    for (const d of selectedRecords) {
                      for (const it of d.items || []) {
                        const sku = (it.invoice_product_code || it.sku || "").trim();
                        const unit = it.unit_name?.trim() || "";
                        const bpc = getPrintBoxesPerCarton(it);
                        const skuKey = sku.toUpperCase() || `MISSING:${it.product_id}`;
                        const key = `${skuKey}|${unit.toUpperCase()}|${bpc ?? "unknown"}`;
                        const prev = skuMap.get(key) || {
                          sku: sku || "—",
                          name: it.invoice_product_name || it.product_name || "—",
                          unit: unit || "—",
                          bpc,
                          qty: 0,
                          amount: 0,
                        };
                        prev.qty += Number(it.quantity || 0);
                        prev.amount += Number(it.amount || 0);
                        skuMap.set(key, prev);
                      }
                    }
                    const totalRowsHtml = Array.from(skuMap.values())
                      .map((r, idx) => {
                        return `<tr>
                          <td style="text-align:center">${idx + 1}</td>
                          <td style="font-family:monospace;font-weight:700">${escapePrintHtml(r.sku)}</td>
                          <td>${escapePrintHtml(r.name)}</td>
                          <td style="text-align:center">${escapePrintHtml(r.unit)}</td>
                          <td style="text-align:center;font-weight:700">${escapePrintHtml(formatPrintPackaging(r.qty, r.bpc))}</td>
                          <td style="text-align:right;font-weight:700">${r.qty.toLocaleString("vi-VN")}</td>
                        </tr>`;
                      })
                      .join("");

                    // Phần 2: Gom theo từng NVGH
                    const byDriver = new Map<string, DeliveryOrderRecord[]>();
                    for (const d of selectedRecords) {
                      const dKey = d.employee_code ? `${d.employee_code} - ${d.employee_name || ""}` : "Chưa gán NVGH";
                      const list = byDriver.get(dKey) || [];
                      list.push(d);
                      byDriver.set(dKey, list);
                    }
                    const driverSectionsHtml = Array.from(byDriver.entries())
                      .map(([driverLabel, dos]) => {
                        const rows = dos
                          .map((d, idx) => {
                            const itemDetailsHtml = collectDispatchPrintItems([d])
                              .map((item) => {
                                const sourceOrders = Array.from(item.sourceOrderNumbers)
                                  .map(escapePrintHtml)
                                  .join(", ");
                                return `<div class="item-line">
                                  <div><strong class="item-sku">${escapePrintHtml(item.sku)}</strong> · ${escapePrintHtml(item.name)}</div>
                                  <div class="item-meta">${escapePrintHtml(item.unit)} · ${escapePrintHtml(formatPrintPackaging(item.quantity, item.boxesPerCarton))} · <strong>SL ${item.quantity.toLocaleString("vi-VN")}</strong></div>
                                  ${sourceOrders ? `<div class="item-source">Đơn: ${sourceOrders}</div>` : ""}
                                </div>`;
                              })
                              .join("");
                            return `<tr>
                              <td style="text-align:center">${idx + 1}</td>
                              <td style="font-family:monospace;font-weight:700">${escapePrintHtml(d.code)}</td>
                              <td><strong>${escapePrintHtml(d.store_name || d.customer_name || "—")}</strong><br/><span style="font-size:10px;color:#555">${escapePrintHtml(d.customer_address || "—")}</span></td>
                              <td class="items-cell">${itemDetailsHtml || "—"}</td>
                              <td style="text-align:right;font-weight:700">${Number(d.total_qty || 0).toLocaleString("vi-VN")}</td>
                              <td style="text-align:right;font-weight:700">${Number(d.total_amount || 0).toLocaleString("vi-VN")}</td>
                            </tr>`;
                          })
                          .join("");
                        const sumQty = dos.reduce((s, d) => s + Number(d.total_qty || 0), 0);
                        const sumAmt = dos.reduce((s, d) => s + Number(d.total_amount || 0), 0);
                        const driverItems = collectDispatchPrintItems(dos);
                        const driverItemRows = driverItems
                          .map((item, idx) => `<tr>
                            <td style="text-align:center">${idx + 1}</td>
                            <td style="font-family:monospace;font-weight:700">${escapePrintHtml(item.sku)}</td>
                            <td>${escapePrintHtml(item.name)}</td>
                            <td style="text-align:center">${escapePrintHtml(item.unit)}</td>
                            <td style="text-align:center">${escapePrintHtml(formatPrintPackaging(item.quantity, item.boxesPerCarton))}</td>
                            <td style="text-align:right;font-weight:700">${item.quantity.toLocaleString("vi-VN")}</td>
                            <td style="text-align:right">${item.amount.toLocaleString("vi-VN")}</td>
                          </tr>`)
                          .join("");
                        return `<div style="page-break-before:always;margin-top:20px">
                          <h3 style="margin:0 0 6px;font-size:15px;text-transform:uppercase">BẢNG PHÂN CHIA HÀNG — NVGH: ${escapePrintHtml(driverLabel)} (${dos.length} DO)</h3>
                          <table>
                            <thead><tr><th>TT</th><th>Mã DO</th><th>Cửa hàng / Địa chỉ</th><th>Chi tiết hàng</th><th>Tổng SL</th><th>Thành tiền</th></tr></thead>
                            <tbody>${rows}</tbody>
                            <tfoot><tr><td colspan="4" style="text-align:right;font-weight:700">TỔNG CỘNG NVGH</td><td style="text-align:right;font-weight:700">${sumQty.toLocaleString("vi-VN")}</td><td style="text-align:right;font-weight:700">${sumAmt.toLocaleString("vi-VN")}</td></tr></tfoot>
                          </table>
                          <h4 style="margin:14px 0 4px;font-size:12px;text-transform:uppercase">Tổng hợp mặt hàng NVGH nhận</h4>
                          <table class="driver-summary">
                            <thead><tr><th>TT</th><th>Mã SP</th><th>Tên sản phẩm</th><th>ĐVT</th><th>Quy cách (T/L)</th><th>Tổng SL</th><th>Thành tiền</th></tr></thead>
                            <tbody>${driverItemRows || '<tr><td colspan="7" style="text-align:center">Không có chi tiết hàng</td></tr>'}</tbody>
                            <tfoot><tr><td colspan="5" style="text-align:right;font-weight:700">TỔNG MẶT HÀNG NVGH</td><td style="text-align:right;font-weight:700">${driverItems.reduce((sum, item) => sum + item.quantity, 0).toLocaleString("vi-VN")}</td><td style="text-align:right;font-weight:700">${driverItems.reduce((sum, item) => sum + item.amount, 0).toLocaleString("vi-VN")}</td></tr></tfoot>
                          </table>
                          <div style="display:flex;justify-content:space-between;margin-top:24px;font-size:12px">
                            <div><strong>Thủ kho giao hàng</strong><br/>(Ký, ghi rõ họ tên)</div>
                            <div><strong>NVGH nhận hàng: ${escapePrintHtml(driverLabel)}</strong><br/>(Ký, ghi rõ họ tên)</div>
                          </div>
                        </div>`;
                      })
                      .join("");

                    win.document.write(`<html><head><title>Phiếu Xuất Kho Tổng & Phân Chia NVGH</title>
                      <style>
                        body{font-family:Arial,sans-serif;font-size:12px;color:#111;padding:16px}
                        table{width:100%;border-collapse:collapse;margin-top:8px}
                        th,td{border:1px solid #444;padding:5px 7px}
                        th{background:#eef2f7;font-size:11px}
                        td.items-cell{font-size:10px;vertical-align:top}
                        .item-line{border-bottom:1px dotted #bbb;padding:3px 0;break-inside:avoid}
                        .item-line:last-child{border-bottom:0}
                        .item-sku{font-family:monospace}
                        .item-meta,.item-source{font-size:9px;color:#444;margin-top:2px}
                        .driver-summary{page-break-inside:auto}
                        .driver-summary tr{break-inside:avoid}
                        @page{size:auto;margin:12mm}
                        @media print{.no-print{display:none}}
                      </style></head><body>
                      <div class="no-print" style="margin-bottom:12px;text-align:right">
                        <button onclick="window.print()" style="padding:6px 14px;background:#0284c7;color:#fff;border:none;border-radius:4px;font-weight:700;cursor:pointer">In ngay (Phiếu Tổng + Chia NVGH)</button>
                      </div>
                      <h2 style="margin:0 0 4px;text-align:center">PHIẾU XUẤT KHO TỔNG (SOẠN HÀNG)</h2>
                      <p style="margin:0 0 10px;text-align:center;font-size:11px">Ngày in: ${new Date().toLocaleString("vi-VN")} · Tổng số DO: ${selectedRecords.length} · Số NVGH: ${byDriver.size}</p>
                      <table>
                        <thead><tr><th>TT</th><th>Mã SP</th><th>Tên sản phẩm</th><th>ĐVT</th><th>Quy cách (T/L)</th><th>Tổng SL</th></tr></thead>
                        <tbody>${totalRowsHtml}</tbody>
                      </table>
                      ${driverSectionsHtml}
                    </body></html>`);
                    win.document.close();
                  }}
                  className="inline-flex items-center gap-1.5 rounded border border-sky-300 bg-sky-50 px-3 py-1.5 text-xs font-semibold text-sky-800 hover:bg-sky-100"
                >
                  In Phiếu Tổng + Chia NVGH
                </button>
                <button
                  type="button"
                  onClick={async () => {
                    if (!window.confirm(`Xác nhận hủy ${selectedIds.length} Lệnh Giao Hàng (DRAFT) đã chọn?`)) return;
                    try {
                      const res = await apiFetch(`${API_URL}/delivery-orders/bulk-cancel-draft`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                          delivery_order_ids: selectedIds,
                          reason: "Hủy hàng loạt DO nháp",
                        }),
                      });
                      const data = await res.json().catch(() => ({}));
                      if (!res.ok) throw new Error(data.detail ?? "Không thể hủy hàng loạt DO.");
                      setSelectedIds([]);
                      setToast(`Đã hủy thành công ${data.cancelled_count ?? 0} Lệnh Giao Hàng nháp.`);
                      void loadData();
                    } catch (e) {
                      window.alert(e instanceof Error ? e.message : "Lỗi hủy hàng loạt DO.");
                    }
                  }}
                  className="inline-flex items-center gap-1.5 rounded bg-rose-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-rose-700"
                >
                  Hủy DO đã chọn ({selectedIds.length})
                </button>
              </>
            )}
            <button
              type="button"
              onClick={async () => {
                const defaultDate = toLocalISODate(new Date());
                const cutoff = window.prompt(
                  "Nhập ngày chốt Go-Live (YYYY-MM-DD).\nToàn bộ DO đang ở trạng thái Mới tạo (DRAFT) TRƯỚC ngày này sẽ được hủy sạch:",
                  defaultDate
                );
                if (!cutoff || !/^\d{4}-\d{2}-\d{2}$/.test(cutoff.trim())) return;
                if (!window.confirm(`Xác nhận HỦY toàn bộ DO nháp (DRAFT) trước ngày ${cutoff.trim()}?`)) return;
                try {
                  const res = await apiFetch(`${API_URL}/delivery-orders/bulk-cancel-draft`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                      before_date: cutoff.trim(),
                      reason: `Dọn DO test trước ngày ${cutoff.trim()}`,
                    }),
                  });
                  const data = await res.json().catch(() => ({}));
                  if (!res.ok) throw new Error(data.detail ?? "Không thể dọn DO cũ.");
                  setSelectedIds([]);
                  setToast(`Đã dọn sạch ${data.cancelled_count ?? 0} Lệnh Giao Hàng nháp trước ngày ${cutoff.trim()}.`);
                  void loadData();
                } catch (e) {
                  window.alert(e instanceof Error ? e.message : "Lỗi dọn DO cũ.");
                }
              }}
              className="inline-flex items-center gap-1.5 rounded border border-rose-300 bg-rose-50 px-3 py-1.5 text-xs font-semibold text-rose-700 hover:bg-rose-100"
              title="Hủy toàn bộ DO nháp (DRAFT) trước ngày Go-Live"
            >
              Dọn DO cũ
            </button>
            <button
              type="button"
              onClick={() => setOnlyMyOrders((v) => !v)}
              className={`inline-flex items-center gap-1.5 rounded border px-3 py-1.5 text-xs font-semibold transition-colors ${
                onlyMyOrders
                  ? "border-indigo-600 bg-indigo-600 text-white"
                  : "border-indigo-200 bg-indigo-50 text-indigo-800 hover:bg-indigo-100"
              }`}
              title="Chỉ hiện các Lệnh Giao Hàng của riêng tôi"
            >
              Đơn của tôi
            </button>
            <button
              type="button"
              onClick={() => setShowCreateModal(true)}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white shadow-sm hover:bg-sky-700"
            >
              <Plus size={14} />
              Tạo DO từ Đơn hàng
            </button>
          </div>
        }
      />

      {toast && (
        <div className="flex items-center gap-2 rounded border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs font-medium text-emerald-800">
          <CheckCircle2 size={15} className="shrink-0 text-emerald-600" />
          <span>{toast}</span>
        </div>
      )}

      {error && (
        <div className="rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
          {error}
        </div>
      )}

      {/* Smart Merge Suggestions Banner (Compact 1-line bar) */}
      {suggestions.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            <span className="inline-flex items-center gap-1.5 font-bold text-amber-900">
              <Sparkles size={14} className="shrink-0 text-amber-600" />
              Gợi ý gộp DO Tổng (
              {dateFrom && dateTo
                ? dateFrom === dateTo
                  ? formatISODateVN(dateFrom)
                  : `${formatISODateVN(dateFrom)} – ${formatISODateVN(dateTo)}`
                : dateFrom
                  ? `từ ${formatISODateVN(dateFrom)}`
                  : dateTo
                    ? `đến ${formatISODateVN(dateTo)}`
                    : "theo từng ngày"}
              ): {suggestions.length} nhóm
            </span>
            <span className="text-[11px] font-medium text-amber-900 dark:text-amber-200">
              ({formatNumber(suggestionSummary.totalDOs)} DO lẻ ·{" "}
              {formatNumber(suggestionSummary.totalOrders)} đơn ·{" "}
              {formatVNDFull(suggestionSummary.totalAmount)})
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                setSuggestionSearch("");
                setShowSuggestionsModal(true);
              }}
              className="inline-flex items-center gap-1 rounded border border-amber-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-amber-900 shadow-sm hover:bg-amber-100/60"
            >
              <Layers size={12} />
              Xem &amp; chọn gộp ({suggestions.length})
            </button>
            <button
              type="button"
              disabled={merging}
              onClick={() => void handleMergeAllSuggestions()}
              className="inline-flex items-center gap-1 rounded bg-amber-700 px-2.5 py-1 text-[11px] font-semibold text-white shadow-sm hover:bg-amber-800 disabled:opacity-50"
            >
              {merging && !mergingGroupKey ? (
                <Loader2 size={12} className="animate-spin" />
              ) : (
                <Merge size={12} />
              )}
              Gộp tất cả ({suggestions.length})
            </button>
          </div>
        </div>
      )}

      {/* Cảnh báo mã SP DMS mới chưa đăng ký (đang giữ đơn chưa tạo được DO) */}
      <UnregisteredDmsProductsAlert onChanged={() => void loadData()} />

      {/* KPI Cards (Clickable quick filters) */}
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <button
          type="button"
          onClick={() => setActiveTab(activeTab === "DRAFT" ? "ALL" : "DRAFT")}
          className={`text-left rounded-xl transition-all ${
            activeTab === "DRAFT" ? "ring-2 ring-sky-500 ring-offset-1" : "hover:opacity-95"
          }`}
          title="Bấm để lọc nhanh DO Chờ xếp xe"
        >
          <StatCard
            label="Chờ xếp xe (Mới tạo)"
            value={stats.draft}
            icon={<Clock3 size={20} />}
            color="bg-slate-100 text-slate-700"
          />
        </button>
        <button
          type="button"
          onClick={() => {
            const hasInTransit = activeOrders.some((o) => o.status === "IN_TRANSIT");
            const nextTab: StatusTab = hasInTransit ? "IN_TRANSIT" : "ASSIGNED";
            setActiveTab(activeTab === nextTab ? "ALL" : nextTab);
          }}
          className={`text-left rounded-xl transition-all ${
            activeTab === "ASSIGNED" || activeTab === "IN_TRANSIT"
              ? "ring-2 ring-sky-500 ring-offset-1"
              : "hover:opacity-95"
          }`}
          title="Bấm để lọc nhanh DO Đã xếp xe / Đang giao"
        >
          <StatCard
            label="Đã xếp xe / Đang giao"
            value={stats.inFlight}
            icon={<Truck size={20} />}
            color="bg-sky-50 text-sky-600"
          />
        </button>
        <button
          type="button"
          onClick={() => setActiveTab(activeTab === "DELIVERED" ? "ALL" : "DELIVERED")}
          className={`text-left rounded-xl transition-all ${
            activeTab === "DELIVERED" ? "ring-2 ring-emerald-500 ring-offset-1" : "hover:opacity-95"
          }`}
          title="Bấm để lọc nhanh DO Giao thành công"
        >
          <StatCard
            label="Giao thành công"
            value={stats.delivered}
            icon={<ClipboardCheck size={20} />}
            color="bg-emerald-50 text-emerald-600"
          />
        </button>
        <button
          type="button"
          onClick={() => setActiveTab("ALL")}
          className="text-left rounded-xl transition-all hover:opacity-95"
          title="Xem tất cả DO"
        >
          <StatCard
            label="Tổng COD đang giao"
            value={formatVNDFull(stats.totalCod)}
            icon={<Wallet size={20} />}
            color="bg-rose-50 text-rose-600"
          />
        </button>
      </div>

      {/* Filter & Search bar (Enterprise 3-tier layout) */}
      <div className="overflow-visible rounded-lg border border-slate-300 bg-white shadow-sm">
        {/* Tier 1: Status Tabs & Reset */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-3 py-2">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { key: "ALL", label: `Tất cả (${activeOrders.length})` },
                { key: "DRAFT", label: `Chờ xếp xe (${stats.draft})` },
                {
                  key: "ASSIGNED",
                  label: `Đã xếp xe (${activeOrders.filter((o) => o.status === "ASSIGNED").length})`,
                },
                {
                  key: "IN_TRANSIT",
                  label: `Đang giao (${activeOrders.filter((o) => o.status === "IN_TRANSIT").length})`,
                },
                { key: "DELIVERED", label: `Thành công (${stats.delivered})` },
                {
                  key: "MASTER",
                  label: `DO Tổng (${activeOrders.filter((o) => o.is_master).length})`,
                },
                { key: "ISSUES", label: "Giao 1 phần / Thất bại" },
              ] as { key: StatusTab; label: string }[]
            ).map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => setActiveTab(tab.key)}
                className={`rounded px-2.5 py-1 text-xs font-semibold transition-colors ${
                  activeTab === tab.key
                    ? "bg-[#14263d] text-white shadow-xs"
                    : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-2 text-xs">
            <span className="text-[11px] font-medium text-slate-500">
              Hiển thị <strong className="text-slate-800">{filtered.length}</strong> / {activeOrders.length} DO
            </span>
            {hasActiveFilters && (
              <button
                type="button"
                onClick={handleResetFilters}
                className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-semibold text-slate-600 transition-colors hover:border-red-300 hover:bg-red-50 hover:text-red-700"
                title="Đặt lại bộ lọc mặc định"
              >
                <RotateCcw size={12} />
                Đặt lại
              </button>
            )}
          </div>
        </div>

        {/* Tier 2: Date Range, Presets & Backlog Toggle */}
        <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-slate-200 bg-slate-50/70 px-3 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex items-center gap-1.5">
              <Calendar size={13} className="text-slate-500" />
              <select
                value={dateField}
                onChange={(e) => setDateField(e.target.value as DateFieldType)}
                className="rounded border border-slate-300 bg-white px-2 py-1 text-xs font-medium text-slate-700 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
              >
                <option value="order_date">Ngày tạo đơn hàng</option>
                <option value="created_at">Ngày tạo DO</option>
                <option value="planned_date">Ngày giao hàng</option>
              </select>
            </div>

            <div className="inline-flex overflow-hidden rounded border border-slate-300 bg-white">
              {(
                [
                  { key: "TODAY", label: "Hôm nay" },
                  { key: "YESTERDAY", label: "Hôm qua" },
                  { key: "7D", label: "7 ngày" },
                  { key: "THIS_MONTH", label: "Tháng này" },
                  { key: "ALL", label: "Tất cả" },
                ] as { key: Exclude<DatePreset, "CUSTOM">; label: string }[]
              ).map((p, idx) => (
                <button
                  key={p.key}
                  type="button"
                  onClick={() => handleApplyPreset(p.key)}
                  className={`px-2 py-1 text-[11px] font-semibold transition-colors ${
                    idx > 0 ? "border-l border-slate-200" : ""
                  } ${
                    datePreset === p.key
                      ? "bg-sky-600 text-white"
                      : "text-slate-600 hover:bg-slate-100"
                  }`}
                >
                  {p.label}
                </button>
              ))}
            </div>

            <div className="inline-flex items-center gap-1.5">
              <input
                type="date"
                value={dateFrom}
                onChange={(e) => {
                  setDateFrom(e.target.value);
                  setDatePreset("CUSTOM");
                }}
                aria-label="Từ ngày"
                className="rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
              />
              <span className="text-[11px] font-medium text-slate-400">→</span>
              <input
                type="date"
                value={dateTo}
                onChange={(e) => {
                  setDateTo(e.target.value);
                  setDatePreset("CUSTOM");
                }}
                aria-label="Đến ngày"
                className="rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
              />
            </div>
          </div>

          {(dateFrom || dateTo) && (
            <label className="inline-flex cursor-pointer select-none items-center gap-1.5 text-xs font-medium text-slate-700">
              <input
                type="checkbox"
                checked={includeBacklog}
                onChange={(e) => setIncludeBacklog(e.target.checked)}
                className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600 focus:ring-sky-500"
              />
              <span>Kèm DO tồn đọng chưa giao xong</span>
            </label>
          )}
        </div>

        {/* Tier 3: Dimension Filters (NVGH, Tuyến, Cửa hàng, NCC) & Search */}
        <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <MultiSelectDropdown
              label="NV giao hàng"
              options={employeeOptions}
              selected={selectedEmployees}
              onChange={(next) => {
                setSelectedEmployees(next);
                setSelectedIds([]);
              }}
            />

            <MultiSelectDropdown
              label="Tuyến"
              options={routeOptions}
              selected={selectedRoutes}
              onChange={(next) => {
                setSelectedRoutes(next);
                setSelectedIds([]);
              }}
            />

            <MultiSelectDropdown
              label="Cửa hàng"
              options={storeOptions.map((st) => ({
                value: st.key,
                label: st.label,
                count: st.count,
              }))}
              selected={selectedStores}
              onChange={(next) => {
                setSelectedStores(next);
                setSelectedIds([]);
              }}
            />

            <MultiSelectDropdown
              label="Nhà cung cấp"
              options={supplierOptions.map(([sup, count]) => ({
                value: sup,
                label: sup,
                count,
              }))}
              selected={selectedSuppliers}
              onChange={(next) => {
                setSelectedSuppliers(next);
                setSelectedIds([]);
              }}
            />
          </div>

          <div className="flex flex-wrap items-center gap-2 w-full sm:w-auto">
            <div className="relative w-full sm:w-64">
              <Search
                size={14}
                className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-sky-500"
              />
              <input
                type="text"
                value={orderNumberSearch}
                onChange={(e) => setOrderNumberSearch(e.target.value)}
                placeholder="Tìm theo số đơn hàng (xuyên ngày)..."
                title="Nhập 1 hoặc nhiều số đơn hàng (cách nhau bởi dấu phẩy hoặc khoảng trắng) để tìm DO trên toàn bộ lịch sử"
                className={`w-full rounded border py-1.5 pl-8 pr-7 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 ${
                  orderNumberSearch.trim()
                    ? "border-sky-400 bg-sky-50/50 font-medium"
                    : "border-slate-300 bg-white"
                }`}
              />
              {orderNumberSearch && (
                <button
                  type="button"
                  onClick={() => {
                    setOrderNumberSearch("");
                    setDebouncedOrderNumber("");
                  }}
                  className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
                  title="Xóa số đơn hàng"
                >
                  <X size={12} />
                </button>
              )}
            </div>

            <div className="relative w-full sm:w-64">
              <Search
                size={14}
                className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400"
              />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Lọc nhanh mã DO, cửa hàng, NVGH..."
                className="w-full rounded border border-slate-300 bg-white py-1.5 pl-8 pr-7 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
              />
              {search && (
                <button
                  type="button"
                  onClick={() => setSearch("")}
                  className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
                  title="Xóa từ khóa"
                >
                  <X size={12} />
                </button>
              )}
            </div>
          </div>
        </div>

        {debouncedOrderNumber && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-sky-200 bg-sky-50 px-3 py-1.5 text-[11px] text-sky-900">
            <span>
              Đang tìm Lệnh Giao Hàng chứa đơn hàng{" "}
              <strong className="font-mono">{debouncedOrderNumber}</strong> trên{" "}
              <strong>toàn bộ lịch sử</strong> (bỏ qua bộ lọc khoảng ngày).
            </span>
            <button
              type="button"
              onClick={() => {
                setOrderNumberSearch("");
                setDebouncedOrderNumber("");
              }}
              className="font-semibold text-sky-700 hover:underline"
            >
              Quay lại lọc theo ngày
            </button>
          </div>
        )}

        {/* Active Filter Chips */}
        {(selectedEmployees.length > 0 ||
          selectedRoutes.length > 0 ||
          selectedStores.length > 0 ||
          selectedSuppliers.length > 0) && (
          <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-200 bg-sky-50/40 px-3 py-1.5 text-[11px]">
            <span className="font-semibold text-slate-500">Đang lọc:</span>
            {selectedEmployees.map((val) => {
              const label = employeeOptions.find((o) => o.value === val)?.label ?? val;
              return (
                <span
                  key={`chip-emp-${val}`}
                  className="inline-flex items-center gap-1 rounded border border-sky-200 bg-white px-2 py-0.5 font-medium text-sky-900"
                >
                  <span className="text-slate-400">NVGH:</span> {label}
                  <button
                    type="button"
                    onClick={() => setSelectedEmployees((prev) => prev.filter((x) => x !== val))}
                    className="rounded-full p-0.5 text-slate-400 hover:bg-sky-100 hover:text-sky-700"
                  >
                    <X size={10} />
                  </button>
                </span>
              );
            })}
            {selectedRoutes.map((val) => {
              const label = routeOptions.find((o) => o.value === val)?.label ?? val;
              return (
                <span
                  key={`chip-route-${val}`}
                  className="inline-flex items-center gap-1 rounded border border-sky-200 bg-white px-2 py-0.5 font-medium text-sky-900"
                >
                  <span className="text-slate-400">Tuyến:</span> {label}
                  <button
                    type="button"
                    onClick={() => setSelectedRoutes((prev) => prev.filter((x) => x !== val))}
                    className="rounded-full p-0.5 text-slate-400 hover:bg-sky-100 hover:text-sky-700"
                  >
                    <X size={10} />
                  </button>
                </span>
              );
            })}
            {selectedStores.map((val) => {
              const label = storeOptions.find((o) => o.key === val)?.label ?? val;
              return (
                <span
                  key={`chip-store-${val}`}
                  className="inline-flex items-center gap-1 rounded border border-sky-200 bg-white px-2 py-0.5 font-medium text-sky-900"
                >
                  <span className="text-slate-400">CH:</span> {label}
                  <button
                    type="button"
                    onClick={() => setSelectedStores((prev) => prev.filter((x) => x !== val))}
                    className="rounded-full p-0.5 text-slate-400 hover:bg-sky-100 hover:text-sky-700"
                  >
                    <X size={10} />
                  </button>
                </span>
              );
            })}
            {selectedSuppliers.map((val) => (
              <span
                key={`chip-sup-${val}`}
                className="inline-flex items-center gap-1 rounded border border-amber-200 bg-amber-50 px-2 py-0.5 font-medium text-amber-900"
              >
                <span className="text-amber-600/80">NCC:</span> {val}
                <button
                  type="button"
                  onClick={() => setSelectedSuppliers((prev) => prev.filter((x) => x !== val))}
                  className="rounded-full p-0.5 text-amber-600 hover:bg-amber-200/70"
                >
                  <X size={10} />
                </button>
              </span>
            ))}
          </div>
        )}
      </div>

      {/* Table */}
      <div className="overflow-hidden rounded-lg border border-slate-200 bg-white shadow-sm">
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left">
            <thead className="bg-slate-100 text-[10px] font-semibold uppercase text-slate-600">
              <tr>
                <th className="w-8 px-3 py-2 text-center">
                  <input
                    type="checkbox"
                    checked={filtered.length > 0 && selectedIds.length === filtered.length}
                    onChange={() =>
                      setSelectedIds(
                        selectedIds.length === filtered.length ? [] : filtered.map((o) => o.id)
                      )
                    }
                    className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600"
                  />
                </th>
                <th className="px-3 py-2 whitespace-nowrap">Mã Lệnh (DO)</th>
                <th className="px-3 py-2 whitespace-nowrap">Ngày tạo đơn</th>
                <th className="px-3 py-2 whitespace-nowrap">Ngày tạo DO</th>
                <th className="px-3 py-2 min-w-[200px] whitespace-nowrap">Cửa hàng / Khách hàng</th>
                <th className="px-3 py-2 whitespace-nowrap">
                  <button
                    type="button"
                    onClick={() =>
                      setRouteSort((prev) =>
                        prev === "none" ? "asc" : prev === "asc" ? "desc" : "none"
                      )
                    }
                    className={`inline-flex items-center gap-1 uppercase transition-colors hover:text-sky-700 ${
                      routeSort !== "none" ? "text-sky-700" : ""
                    }`}
                    title="Sắp xếp theo Tuyến"
                  >
                    Tuyến
                    {routeSort === "asc" ? (
                      <ArrowUp size={11} />
                    ) : routeSort === "desc" ? (
                      <ArrowDown size={11} />
                    ) : (
                      <ArrowUpDown size={11} className="text-slate-400" />
                    )}
                  </button>
                </th>
                <th className="px-3 py-2 whitespace-nowrap">Đơn hàng (SO)</th>
                <th className="px-3 py-2 whitespace-nowrap">NVGH / PXK</th>
                <th className="px-3 py-2 text-center whitespace-nowrap">Thùng / Lẻ</th>
                <th className="px-3 py-2 text-right whitespace-nowrap">Tiền COD</th>
                <th className="px-3 py-2 whitespace-nowrap">Trạng thái</th>
                <th className="px-3 py-2 text-right whitespace-nowrap">Thao tác</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={12} className="py-10 text-center text-xs text-slate-500">
                    <Loader2 size={16} className="mr-1.5 inline animate-spin text-sky-600" />
                    Đang tải danh sách Lệnh Giao Hàng...
                  </td>
                </tr>
              ) : filtered.length === 0 ? (
                <tr>
                  <td colSpan={12} className="py-10 text-center text-xs text-slate-400">
                    Chưa có Lệnh Giao Hàng nào. Bấm <strong>&quot;+ Tạo DO từ Đơn hàng&quot;</strong> để bắt đầu.
                  </td>
                </tr>
              ) : (
                filtered.map((d) => {
                  const checked = selectedIds.includes(d.id);
                  return (
                    <tr
                      key={d.id}
                      className={`border-b border-slate-100 text-[11px] ${
                        checked
                          ? "bg-sky-50"
                          : "even:bg-amber-50/40 hover:bg-sky-50/50"
                      }`}
                    >
                      <td className="px-3 py-2 text-center">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleSelect(d.id)}
                          className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600"
                        />
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap">
                        <div className="flex items-center gap-1.5 whitespace-nowrap">
                          <span className="font-mono font-bold text-slate-800">{d.code}</span>
                          {d.is_master && (
                            <span className="inline-flex items-center gap-0.5 rounded bg-sky-100 px-1.5 py-0.5 text-[9px] font-bold uppercase text-sky-800">
                              <Layers size={9} />
                              DO Tổng · {d.order_count}
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap">
                        {(() => {
                          const orderDates = Array.from(
                            new Set(
                              (d.sources || [])
                                .map((s) => s.order_date?.slice(0, 10))
                                .filter((v): v is string => Boolean(v)),
                            ),
                          ).sort();
                          if (orderDates.length === 0) {
                            return <span className="text-slate-400">—</span>;
                          }
                          const label =
                            orderDates.length === 1
                              ? formatISODateVN(orderDates[0])
                              : `${formatISODateVN(orderDates[0])} – ${formatISODateVN(orderDates[orderDates.length - 1])}`;
                          return <span className="font-medium text-slate-700">{label}</span>;
                        })()}
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap">
                        <div className="text-slate-600">{formatDateTime(d.created_at)}</div>
                        {d.planned_date &&
                          (dateField === "planned_date" ||
                            d.planned_date.slice(0, 10) !== getDOMergeDate(d, "created_at")) && (
                            <div className="text-[10px] font-medium text-sky-700">
                              Giao: {formatISODateVN(d.planned_date)}
                            </div>
                          )}
                      </td>
                      <td className="px-3 py-2">
                        <div className="font-semibold text-slate-800">
                          {d.store_name || d.customer_name || "—"}
                        </div>
                        <div className="max-w-[220px] truncate text-[10px] text-slate-500">
                          {d.customer_code ? `[${d.customer_code}] ` : ""}
                          {d.customer_address || ""}
                        </div>
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap">
                        {d.store_route ? (
                          <button
                            type="button"
                            onClick={() => {
                              const rt = (d.store_route || "").trim();
                              setSelectedRoutes((prev) =>
                                prev.length === 1 && prev[0] === rt ? [] : [rt]
                              );
                              setSelectedIds([]);
                            }}
                            title="Bấm để lọc nhanh theo tuyến này"
                            className="inline-block max-w-[130px] truncate rounded border border-sky-200 bg-sky-50 px-1.5 py-0.5 text-[10px] font-bold text-sky-700 transition-colors hover:bg-sky-100"
                          >
                            {d.store_route}
                          </button>
                        ) : (
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedRoutes((prev) =>
                                prev.length === 1 && prev[0] === "__NONE__" ? [] : ["__NONE__"]
                              );
                              setSelectedIds([]);
                            }}
                            title="Bấm để lọc các DO chưa phân tuyến"
                            className="inline-block rounded border border-dashed border-amber-300 bg-amber-50/70 px-1.5 py-0.5 text-[10px] font-medium text-amber-700 transition-colors hover:bg-amber-100"
                          >
                            Chưa phân tuyến
                          </button>
                        )}
                      </td>
                      <td className="px-3 py-2">
                        <div className="max-w-[200px] truncate font-mono text-[10px] text-slate-700">
                          {d.sources.map((s) => s.order_number).join(", ")}
                        </div>
                        <div className="mt-0.5 flex flex-wrap gap-1">
                          {d.code.startsWith("DO-TT-") && (
                            <span className="rounded border border-emerald-200 bg-emerald-50 px-1 py-0.2 text-[9px] font-semibold text-emerald-700">
                              Thực giao 1 phần
                            </span>
                          )}
                          {(d.suppliers || []).map((sup) => (
                            <span
                              key={sup}
                              className="rounded border border-amber-200 bg-amber-50 px-1 py-0.2 text-[9px] font-semibold text-amber-800"
                            >
                              {sup}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap">
                        <div className="font-medium text-slate-800 whitespace-nowrap">
                          {d.employee_code
                            ? `${d.employee_code} - ${d.employee_name || ""}`
                            : "Chưa xếp xe"}
                        </div>
                        {d.delivery_request_code ? (
                          <div className="text-[10px] text-sky-700 whitespace-nowrap">
                            PXK: {d.delivery_request_code}
                          </div>
                        ) : d.employee_code && d.status === "DRAFT" ? (
                          <div className="text-[10px] text-slate-400 whitespace-nowrap">
                            NVGH dự kiến (chưa tạo PXK)
                          </div>
                        ) : null}
                      </td>
                      <td className="px-3 py-2 text-center">
                        {(() => {
                          const cs = summarizeDOCartons(d);
                          const mainText =
                            cs.cartons > 0 && cs.loose > 0
                              ? `${formatNumber(cs.cartons)}T · ${formatNumber(cs.loose)} lẻ`
                              : cs.cartons > 0
                                ? `${formatNumber(cs.cartons)}T`
                                : `${formatNumber(cs.loose)} lẻ`;
                          return (
                            <div
                              title={
                                cs.hasUnconfigured
                                  ? "Có sản phẩm chưa ĐK quy cách thùng (boxes_per_carton ≤ 1)"
                                  : `Thùng nguyên: ${cs.cartons} · SL lẻ: ${cs.loose} · Tổng SL: ${cs.totalQty}`
                              }
                            >
                              <div className="font-bold text-slate-700 whitespace-nowrap">
                                {mainText}
                                {cs.hasUnconfigured && (
                                  <span className="ml-1 text-[10px] text-amber-600">⚠</span>
                                )}
                              </div>
                              <div className="text-[10px] text-slate-400">
                                Tổng: {formatNumber(cs.totalQty)}
                              </div>
                            </div>
                          );
                        })()}
                      </td>
                      <td className="px-3 py-2 text-right font-bold text-slate-800 whitespace-nowrap tabular-nums">
                        {formatVNDFull(d.total_amount)}
                      </td>
                      <td className="px-3 py-2 whitespace-nowrap">{renderStatusBadge(d)}</td>
                      <td className="px-3 py-2 text-right whitespace-nowrap">
                        <button
                          type="button"
                          onClick={() => setDetailDO(d)}
                          className="inline-flex items-center gap-1 whitespace-nowrap shrink-0 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-semibold text-slate-700 hover:bg-slate-50"
                        >
                          <Eye size={12} />
                          Chi tiết / In
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Modal Tạo DO từ Đơn hàng */}
      <CreateDeliveryOrdersModal
        open={showCreateModal}
        onClose={() => setShowCreateModal(false)}
        onCreated={(count) => {
          setToast(`Đã tạo thành công ${count} Lệnh Giao Hàng (DO).`);
          void loadData();
        }}
      />

      {/* Modal Xếp DO lên Xe & Tạo Phiếu Xuất Kho */}
      <DispatchDeliveryOrdersModal
        key={dispatchDOs.map((deliveryOrder) => deliveryOrder.id).join(",") || "closed"}
        selectedDOs={dispatchDOs}
        onClose={() => setDispatchDOs([])}
        onOrdersChanged={() => void loadData()}
        onDispatched={(drCode, count, submittedToWarehouse) => {
          setToast(
            submittedToWarehouse
              ? `Đã kiểm tra FEFO, bố trí NVGH cho ${count} DO & gửi thẳng yêu cầu ${drCode} tới Thủ kho!`
              : `Đã lưu nháp Phiếu Xuất Kho ${drCode} cho ${count} DO.`
          );
          void loadData();
        }}
      />

      {batchPrintDOs && (
        <BatchDOPrintModal
          deliveryOrders={batchPrintDOs}
          onClose={() => setBatchPrintDOs(null)}
        />
      )}

      {/* Modal Chi tiết DO / Tách / Hủy gộp / In / Cập nhật giao */}
      <DeliveryOrderDetailModal
        record={detailDO}
        onClose={() => setDetailDO(null)}
        onUpdated={(msg) => {
          setToast(msg);
          void loadData();
        }}
      />

      {/* Modal Gán NVGH hàng loạt */}
      <BulkAssignDriverModal
        open={showBulkAssignModal}
        deliveryOrderIds={selectedIds}
        onClose={() => setShowBulkAssignModal(false)}
        onAssigned={(msg) => {
          setToast(msg);
          void loadData();
        }}
      />

      {/* Modal Danh sách Gợi ý gộp DO Tổng */}
      {showSuggestionsModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4"
          onClick={() => setShowSuggestionsModal(false)}
        >
          <div
            className="flex max-h-[85vh] w-full max-w-4xl flex-col overflow-hidden border border-slate-400 bg-white shadow-lg"
            onClick={(e) => e.stopPropagation()}
          >
            {/* Header Modal chuẩn CreateOrderForm */}
            <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <Merge size={17} className="text-red-500" />
                <h2 className="text-xs font-bold uppercase tracking-wide text-white">
                  Gợi ý gộp Lệnh Giao Hàng thành DO Tổng ({suggestions.length} cửa hàng)
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setShowSuggestionsModal(false)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>

            {/* Thanh tìm kiếm & thống kê nhanh */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-3 py-2.5">
              <div className="relative w-full max-w-sm">
                <Search
                  size={13}
                  className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-slate-400"
                />
                <input
                  type="text"
                  value={suggestionSearch}
                  onChange={(e) => setSuggestionSearch(e.target.value)}
                  placeholder="Tìm theo tên cửa hàng, mã KH, mã DO..."
                  className="w-full min-w-0 rounded border border-slate-300 bg-white py-1 pl-7 pr-2 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100"
                />
              </div>
              <div className="text-[11px] text-slate-600">
                Hiển thị <span className="font-bold text-slate-800">{filteredSuggestions.length}</span> /{" "}
                {suggestions.length} cửa hàng ·{" "}
                <span className="font-semibold text-slate-800">
                  {formatNumber(suggestionSummary.totalDOs)} DO lẻ
                </span>
              </div>
            </div>

            {/* Bảng dữ liệu gợi ý */}
            <div className="flex-1 overflow-y-auto overflow-x-auto">
              <table className="w-full border-collapse text-left">
                  <thead className="sticky top-0 z-10 bg-slate-100 text-[10px] font-semibold uppercase text-slate-600">
                  <tr>
                    <th className="w-10 px-2.5 py-2 text-center">#</th>
                    <th className="w-24 px-2.5 py-2 text-center">Ngày</th>
                    <th className="px-2.5 py-2">Cửa hàng / Khách hàng</th>
                    <th className="px-2.5 py-2">Mã DO lẻ</th>
                    <th className="w-16 px-2.5 py-2 text-center">Số DO</th>
                    <th className="w-16 px-2.5 py-2 text-center">Số đơn</th>
                    <th className="w-32 px-2.5 py-2 text-right">Tổng tiền COD</th>
                    <th className="w-28 px-2.5 py-2 text-right">Thao tác</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredSuggestions.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="px-3 py-8 text-center text-xs text-slate-500">
                        {suggestions.length === 0
                          ? "Không còn gợi ý gộp nào."
                          : "Không tìm thấy cửa hàng phù hợp từ khóa."}
                      </td>
                    </tr>
                  ) : (
                    filteredSuggestions.map((sg, idx) => {
                      const storeLabel =
                        sg.store_name || sg.customer_name || sg.customer_code || "Chưa rõ";
                      const isRowMerging = merging && mergingGroupKey === sg.group_key;
                      const isExpanded = expandedSuggestionKey === sg.group_key;
                      const selectedSuggestionIds = selectedSuggestionDOs[sg.group_key] ?? [];
                      const suggestedDeliveryOrders =
                        Array.isArray(sg.delivery_orders) && sg.delivery_orders.length > 0
                          ? sg.delivery_orders
                          : sg.delivery_order_ids.flatMap((id) => {
                              const order = deliveryOrdersById.get(id);
                              if (!order) return [];
                              return [{
                                id: order.id,
                                code: order.code,
                                status: order.status,
                                order_count: order.order_count,
                                total_qty: order.total_qty,
                                total_amount: order.total_amount,
                                created_at: order.created_at,
                                orders: order.sources.map((source) => ({
                                  order_number: source.order_number,
                                  order_date: source.order_date,
                                  total_qty: source.total_qty,
                                  amount: source.amount,
                                })),
                                items: order.items.map((item) => ({
                                  source_order_number: item.source_order_number,
                                  sku: item.sku,
                                  product_name: item.product_name,
                                  invoice_product_code: item.invoice_product_code ?? null,
                                  invoice_product_name: item.invoice_product_name ?? null,
                                  unit_name: item.unit_name ?? null,
                                  sale_qty: item.sale_qty ?? 0,
                                  promo_qty: item.promo_qty ?? 0,
                                  quantity: item.quantity,
                                  unit_price: item.unit_price,
                                  discount_amount: item.discount_amount ?? 0,
                                  amount: item.amount,
                                })),
                              }];
                            });
                      return (
                        <Fragment key={sg.group_key}>
                          <tr className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50">
                            <td className="px-2.5 py-1.5 text-center text-slate-500">{idx + 1}</td>
                            <td className="whitespace-nowrap px-2.5 py-1.5 text-center">
                              <span className="inline-block rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-slate-700">
                                {formatSuggestionDateLabel(sg, dateField)}
                              </span>
                            </td>
                            <td className="px-2.5 py-1.5">
                              <button
                                type="button"
                                aria-expanded={isExpanded}
                                onClick={() =>
                                  setExpandedSuggestionKey(isExpanded ? null : sg.group_key)
                                }
                                className="inline-flex items-center gap-1 text-left font-semibold text-slate-800 hover:text-sky-700"
                              >
                                <ChevronDown
                                  size={13}
                                  className={`shrink-0 transition-transform ${isExpanded ? "rotate-180" : ""}`}
                                />
                                {storeLabel}
                              </button>
                              {sg.customer_code && (
                                <div className="pl-4 font-mono text-[10px] text-slate-500">
                                  {sg.customer_code}
                                </div>
                              )}
                            </td>
                            <td className="px-2.5 py-1.5">
                              <div
                                className="max-w-[220px] truncate font-mono text-[10px] text-slate-600"
                                title={(sg.delivery_order_codes || []).join(", ")}
                              >
                                {(sg.delivery_order_codes || []).join(", ")}
                              </div>
                            </td>
                            <td className="px-2.5 py-1.5 text-center font-semibold text-amber-700">
                              {sg.delivery_order_ids.length}
                            </td>
                            <td className="px-2.5 py-1.5 text-center font-semibold text-slate-700">
                              {sg.order_count}
                            </td>
                            <td className="px-2.5 py-1.5 text-right font-medium text-slate-700">
                              {formatVNDFull(sg.total_amount)}
                            </td>
                            <td className="px-2.5 py-1.5 text-right">
                              <button
                                type="button"
                                disabled={merging}
                                onClick={() =>
                                  void handleMerge(
                                    sg.delivery_order_ids,
                                    storeLabel,
                                    sg.group_key
                                  )
                                }
                                className="inline-flex items-center gap-1 rounded bg-sky-600 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
                              >
                                {isRowMerging ? (
                                  <Loader2 size={11} className="animate-spin" />
                                ) : (
                                  <Merge size={11} />
                                )}
                                Gộp tất cả
                              </button>
                            </td>
                          </tr>
                          {isExpanded && (
                            <tr className="border-b border-slate-200 bg-sky-50/40">
                              <td colSpan={8} className="px-3 py-2.5">
                                <div className="space-y-2">
                                  {suggestedDeliveryOrders.length === 0 ? (
                                    <p className="rounded border border-amber-200 bg-amber-50 px-2.5 py-3 text-center text-[10px] text-amber-800">
                                      Máy chủ chưa trả chi tiết DO. Hãy tải lại trang; nếu vẫn gặp lỗi,
                                      cần cập nhật API backend.
                                    </p>
                                  ) : suggestedDeliveryOrders.map((deliveryOrder) => {
                                      const sourceOrders = Array.isArray(deliveryOrder.orders)
                                        ? deliveryOrder.orders
                                        : [];
                                      const deliveryItems = Array.isArray(deliveryOrder.items)
                                        ? deliveryOrder.items
                                        : [];
                                      return (
                                        <section
                                          key={deliveryOrder.id}
                                          className="overflow-hidden rounded border border-slate-200 bg-white"
                                        >
                                          <div className="flex flex-wrap items-center justify-between gap-1 border-b border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[10px]">
                                            <div className="font-semibold text-slate-800">
                                              {deliveryOrder.code}
                                              <span className="ml-2 font-normal text-slate-500">
                                                {sourceOrders.map((order) => order.order_number).join(", ") ||
                                                  "Chưa có mã đơn"}
                                              </span>
                                            </div>
                                            <div className="flex items-center gap-3">
                                              <div className="text-slate-600">
                                                {formatNumber(deliveryOrder.total_qty)} sản phẩm ·{" "}
                                                <span className="font-semibold">
                                                  {formatVNDFull(deliveryOrder.total_amount)}
                                                </span>
                                              </div>
                                              <label className="inline-flex cursor-pointer items-center gap-1.5 whitespace-nowrap font-semibold text-sky-700">
                                                <input
                                                  type="checkbox"
                                                  checked={selectedSuggestionIds.includes(deliveryOrder.id)}
                                                  disabled={merging}
                                                  onChange={() =>
                                                    toggleSuggestionDO(sg.group_key, deliveryOrder.id)
                                                  }
                                                  className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600 focus:ring-sky-500 disabled:cursor-not-allowed"
                                                />
                                                Chọn gộp
                                              </label>
                                            </div>
                                          </div>
                                          {deliveryItems.length === 0 ? (
                                            <p className="px-2.5 py-3 text-center text-[10px] text-slate-500">
                                              DO này chưa có chi tiết sản phẩm.
                                            </p>
                                          ) : (
                                            <div className="overflow-x-auto">
                                              <table className="w-full border-collapse text-left text-[10px]">
                                                <thead className="bg-white text-slate-500">
                                                  <tr>
                                                    <th className="px-2 py-1.5">Đơn hàng</th>
                                                    <th className="px-2 py-1.5">Sản phẩm</th>
                                                    <th className="px-2 py-1.5">ĐVT</th>
                                                    <th className="px-2 py-1.5 text-center">SL bán</th>
                                                    <th className="px-2 py-1.5 text-center">SL KM</th>
                                                    <th className="px-2 py-1.5 text-right">Đơn giá</th>
                                                    <th className="px-2 py-1.5 text-right">Chiết khấu</th>
                                                    <th className="px-2 py-1.5 text-right">Thành tiền</th>
                                                  </tr>
                                                </thead>
                                                <tbody>
                                                  {deliveryItems.map((item, itemIndex) => (
                                                    <tr
                                                      key={`${item.sku}-${item.source_order_number || ""}-${itemIndex}`}
                                                      className="border-t border-slate-100 even:bg-amber-50/30"
                                                    >
                                                      <td className="whitespace-nowrap px-2 py-1.5 font-mono text-slate-600">
                                                        {item.source_order_number || "—"}
                                                      </td>
                                                      <td className="px-2 py-1.5">
                                                        <div className="font-medium text-slate-800">
                                                          {item.invoice_product_name || item.product_name}
                                                        </div>
                                                        <div className="font-mono text-[9px] text-slate-500">
                                                          {item.invoice_product_code
                                                            ? `${item.invoice_product_code} · `
                                                            : ""}
                                                          {item.sku}
                                                        </div>
                                                      </td>
                                                      <td className="whitespace-nowrap px-2 py-1.5 text-slate-600">
                                                        {item.unit_name || "—"}
                                                      </td>
                                                      <td className="px-2 py-1.5 text-center font-semibold">
                                                        {formatNumber(item.sale_qty)}
                                                      </td>
                                                      <td className="px-2 py-1.5 text-center font-semibold text-emerald-700">
                                                        {formatNumber(item.promo_qty)}
                                                      </td>
                                                      <td className="whitespace-nowrap px-2 py-1.5 text-right text-slate-700">
                                                        {formatVNDFull(item.unit_price)}
                                                      </td>
                                                      <td className="whitespace-nowrap px-2 py-1.5 text-right text-slate-700">
                                                        {formatVNDFull(item.discount_amount)}
                                                      </td>
                                                      <td className="whitespace-nowrap px-2 py-1.5 text-right font-semibold text-slate-800">
                                                        {formatVNDFull(item.amount)}
                                                      </td>
                                                    </tr>
                                                  ))}
                                                </tbody>
                                              </table>
                                            </div>
                                          )}
                                        </section>
                                      );
                                    })}
                                  {suggestedDeliveryOrders.length > 0 && (
                                    <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-sky-200 bg-white px-2.5 py-2">
                                      <span className="text-[10px] text-slate-600">
                                        Đã chọn{" "}
                                        <strong className="text-slate-800">
                                          {selectedSuggestionIds.length}
                                        </strong>{" "}
                                        / {suggestedDeliveryOrders.length} DO · Chọn ít nhất 2 DO để gộp riêng.
                                      </span>
                                      <button
                                        type="button"
                                        disabled={merging || selectedSuggestionIds.length < 2}
                                        onClick={() =>
                                          void handleMerge(
                                            selectedSuggestionIds,
                                            `${storeLabel} (${selectedSuggestionIds.length} DO đã chọn)`,
                                            sg.group_key
                                          )
                                        }
                                        className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-2.5 py-1.5 text-[11px] font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
                                      >
                                        {isRowMerging ? (
                                          <Loader2 size={12} className="animate-spin" />
                                        ) : (
                                          <Merge size={12} />
                                        )}
                                        Gộp {selectedSuggestionIds.length} DO đã chọn
                                      </button>
                                    </div>
                                  )}
                                </div>
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      );
                    })
                  )}
                </tbody>
                {filteredSuggestions.length > 0 && (
                  <tfoot className="sticky bottom-0 border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <td colSpan={4} className="px-2.5 py-2 text-right uppercase">
                        Tổng cộng ({filteredSuggestions.length} nhóm):
                      </td>
                      <td className="px-2.5 py-2 text-center text-amber-700">
                        {formatNumber(
                          filteredSuggestions.reduce((s, g) => s + g.delivery_order_ids.length, 0)
                        )}
                      </td>
                      <td className="px-2.5 py-2 text-center text-slate-800">
                        {formatNumber(
                          filteredSuggestions.reduce((s, g) => s + (g.order_count || 0), 0)
                        )}
                      </td>
                      <td className="px-2.5 py-2 text-right text-slate-800">
                        {formatVNDFull(
                          filteredSuggestions.reduce((s, g) => s + Number(g.total_amount || 0), 0)
                        )}
                      </td>
                      <td />
                    </tr>
                  </tfoot>
                )}
              </table>
            </div>

            {/* Footer Action Bar chuẩn CreateOrderForm */}
            <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
              <span className="text-[10px] text-slate-500">
                Gộp các DO lẻ cùng Cửa hàng trong khoảng ngày đang lọc (hoặc tách theo từng ngày khi chọn Tất cả) thành 1 DO Tổng.
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setShowSuggestionsModal(false)}
                  className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
                >
                  Đóng
                </button>
                <button
                  type="button"
                  disabled={merging || suggestions.length === 0}
                  onClick={() => void handleMergeAllSuggestions()}
                  className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
                >
                  {merging && !mergingGroupKey ? (
                    <Loader2 size={13} className="animate-spin" />
                  ) : (
                    <CheckCircle2 size={13} />
                  )}
                  Gộp tất cả ({suggestions.length})
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
      {/* Sticky Bulk Action Bar */}
      {selectedRecords.length > 0 && (
        <div className="fixed bottom-4 left-1/2 z-40 flex w-max max-w-[96vw] -translate-x-1/2 items-center gap-3 overflow-x-auto rounded-lg border border-slate-600/80 bg-[#14263d] px-3.5 py-2 text-xs text-white shadow-2xl">
          <div className="flex shrink-0 items-center gap-2.5 whitespace-nowrap">
            <span className="rounded bg-sky-500/20 px-2 py-0.5 font-bold text-sky-300">
              Đã chọn {selectedRecords.length} DO
            </span>
            <span className="text-slate-300">
              SL:{" "}
              <strong className="tabular-nums text-amber-300">
                {selectedCartonSummary.cartons > 0
                  ? `${formatNumber(selectedCartonSummary.cartons)}T`
                  : ""}
                {selectedCartonSummary.cartons > 0 && selectedCartonSummary.loose > 0 ? " · " : ""}
                {selectedCartonSummary.loose > 0 || selectedCartonSummary.cartons === 0
                  ? `${formatNumber(selectedCartonSummary.loose)} lẻ`
                  : ""}
              </strong>{" "}
              <span className="text-[10px] text-slate-400">
                ({formatNumber(selectedCartonSummary.totalQty)})
              </span>
            </span>
            <span className="text-slate-300">
              Tổng tiền:{" "}
              <strong className="tabular-nums text-white">
                {formatVNDFull(
                  selectedRecords.reduce((s, o) => s + Number(o.total_amount || 0), 0)
                )}
              </strong>
            </span>
          </div>
          <div className="h-4 w-px shrink-0 bg-slate-600" />
          <div className="flex shrink-0 items-center gap-2 whitespace-nowrap">
            <button
              type="button"
              onClick={() => setBatchPrintDOs(selectedRecords)}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700"
              title="Xem danh sách và in phiếu chi tiết, mỗi DO một trang; nhóm theo cửa hàng/khách hàng"
            >
              <Printer size={13} />
              In chi tiết ({selectedRecords.length})
            </button>
            {selectedRecords.length >= 2 && (
              <button
                type="button"
                disabled={merging || !canMergeSelected}
                onClick={() => void handleMergeSelectedGroups()}
                title={
                  canMergeSelected
                    ? `Ghép ${mergeableSelectedDOCount} DO hợp lệ thuộc ${mergeableSelectedGroups.length} cửa hàng thành DO Tổng`
                    : "Chỉ ghép được từ 2 DO trở lên của CÙNG 1 Cửa hàng / Khách hàng (và cùng Phiếu xuất kho)"
                }
                className="inline-flex items-center gap-1.5 rounded bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-amber-700 disabled:cursor-not-allowed disabled:bg-slate-600 disabled:text-slate-300"
              >
                {merging ? <Loader2 size={13} className="animate-spin" /> : <Merge size={13} />}
                {smartMergeButtonLabel}
              </button>
            )}
            {canDispatchSelected && (
              <>
                <button
                  type="button"
                  onClick={() => setShowBulkAssignModal(true)}
                  className="inline-flex items-center gap-1.5 rounded bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-indigo-700"
                >
                  <UserCheck size={13} />
                  Gán NVGH ({selectedRecords.length})
                  {unassignedSelectedDOs.length > 0 && (
                    <span className="rounded border border-amber-300/50 bg-slate-950/40 px-1.5 py-0.5 text-[10px] font-bold text-amber-200 whitespace-nowrap">
                      {unassignedSelectedDOs.length} chưa gán
                    </span>
                  )}
                </button>
                <button
                  type="button"
                  disabled={!allSelectedHaveDriver}
                  onClick={() => setDispatchDOs(selectedRecords)}
                  title={
                    allSelectedHaveDriver
                      ? "Kiểm tra tồn kho FEFO & gửi yêu cầu xuất kho tới Thủ kho"
                      : `Vui lòng gán nhân viên giao hàng cho ${unassignedSelectedDOs.length} DO chưa có NVGH trước khi yêu cầu xuất kho`
                  }
                  className="inline-flex items-center gap-1.5 rounded bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-emerald-700 disabled:cursor-not-allowed disabled:bg-slate-600 disabled:text-slate-300"
                >
                  <Truck size={13} />
                  Yêu cầu xuất kho &amp; Check FEFO ({selectedRecords.length})
                </button>
              </>
            )}
            <button
              type="button"
              onClick={() => setSelectedIds([])}
              className="inline-flex items-center gap-1 rounded bg-white/10 px-2.5 py-1.5 text-xs font-semibold text-slate-200 transition-colors hover:bg-white/20"
            >
              <X size={13} />
              Bỏ chọn
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

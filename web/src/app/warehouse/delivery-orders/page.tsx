"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ClipboardCheck,
  Clock3,
  Eye,
  Layers,
  Loader2,
  Merge,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Truck,
  Wallet,
  X,
} from "lucide-react";
import PageHeader from "@/components/ui/PageHeader";
import StatCard from "@/components/ui/StatCard";
import Badge from "@/components/ui/Badge";
import CreateDeliveryOrdersModal from "@/components/delivery-orders/CreateDeliveryOrdersModal";
import DispatchDeliveryOrdersModal from "@/components/delivery-orders/DispatchDeliveryOrdersModal";
import DeliveryOrderDetailModal, {
  type DeliveryOrderRecord,
} from "@/components/delivery-orders/DeliveryOrderDetailModal";
import { API_URL, apiFetch } from "@/lib/api";
import { formatDateTime, formatNumber, formatVNDFull } from "@/lib/format";

interface MergeSuggestionGroup {
  group_key: string;
  store_id: number | null;
  store_name: string | null;
  customer_code: string | null;
  customer_name: string | null;
  delivery_order_ids: number[];
  delivery_order_codes: string[];
  order_count: number;
  total_qty: number;
  total_amount: number;
}

type StatusTab = "ALL" | "DRAFT" | "ASSIGNED" | "IN_TRANSIT" | "DELIVERED" | "ISSUES" | "MASTER";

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
        <div className="absolute right-0 z-30 mt-1 w-72 rounded border border-slate-300 bg-white shadow-lg">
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
  const [selectedRoutes, setSelectedRoutes] = useState<string[]>([]);
  const [selectedStores, setSelectedStores] = useState<string[]>([]);
  const [selectedSuppliers, setSelectedSuppliers] = useState<string[]>([]);
  const [search, setSearch] = useState("");
  const [selectedIds, setSelectedIds] = useState<number[]>([]);

  const [showCreateModal, setShowCreateModal] = useState(false);
  const [dispatchDOs, setDispatchDOs] = useState<DeliveryOrderRecord[]>([]);
  const [detailDO, setDetailDO] = useState<DeliveryOrderRecord | null>(null);
  const [merging, setMerging] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [doRes, sugRes] = await Promise.all([
        apiFetch(`${API_URL}/delivery-orders?limit=200`),
        apiFetch(`${API_URL}/delivery-orders/merge-suggestions`),
      ]);
      if (!doRes.ok) throw new Error("Không thể tải danh sách Lệnh Giao Hàng (DO).");
      const [doData, sugData] = await Promise.all([
        doRes.json() as Promise<DeliveryOrderRecord[]>,
        sugRes.ok ? (sugRes.json() as Promise<MergeSuggestionGroup[]>) : Promise.resolve([]),
      ]);
      setOrders(doData);
      setSuggestions(sugData);
      setSelectedIds([]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi tải Lệnh Giao Hàng.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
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
    return activeOrders.filter((o) => {
      if (activeTab === "DRAFT" && o.status !== "DRAFT") return false;
      if (activeTab === "ASSIGNED" && o.status !== "ASSIGNED") return false;
      if (activeTab === "IN_TRANSIT" && o.status !== "IN_TRANSIT") return false;
      if (activeTab === "DELIVERED" && o.status !== "DELIVERED") return false;
      if (activeTab === "ISSUES" && !["PARTIAL_DELIVERED", "FAILED"].includes(o.status)) return false;
      if (activeTab === "MASTER" && !o.is_master) return false;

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
        o.sources.some((s) => (s.order_number || "").toLowerCase().includes(q))
      );
    });
  }, [activeOrders, activeTab, selectedRoutes, selectedStores, selectedSuppliers, search]);

  const selectedRecords = useMemo(
    () => activeOrders.filter((o) => selectedIds.includes(o.id)),
    [activeOrders, selectedIds]
  );

  const canDispatchSelected =
    selectedRecords.length > 0 && selectedRecords.every((o) => o.status === "DRAFT");

  const canMergeSelected =
    selectedRecords.length >= 2 &&
    selectedRecords.every((o) => ["DRAFT", "ASSIGNED", "IN_TRANSIT"].includes(o.status));

  function toggleSelect(id: number) {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  }

  async function handleMerge(ids: number[], label?: string) {
    setMerging(true);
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
    }
  }

  async function handleMergeAllSuggestions() {
    setMerging(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/merge-all-suggestions`, {
        method: "POST",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể gộp tất cả gợi ý.");
      const count = Array.isArray(data) ? data.length : 0;
      setToast(`Đã gộp tự động thành công ${count} DO Tổng cho các Cửa hàng có nhiều đơn!`);
      await loadData();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi gộp tất cả gợi ý.");
    } finally {
      setMerging(false);
    }
  }

  function renderStatusBadge(status: string) {
    switch (status) {
      case "DRAFT":
        return <Badge variant="default">Mới tạo (Chờ xếp xe)</Badge>;
      case "ASSIGNED":
        return <Badge variant="info">Đã xếp xe (Chờ xuất)</Badge>;
      case "IN_TRANSIT":
        return <Badge variant="warning">Đang đi giao</Badge>;
      case "DELIVERED":
        return <Badge variant="success">Giao thành công</Badge>;
      case "PARTIAL_DELIVERED":
        return <Badge variant="warning">Giao 1 phần</Badge>;
      case "FAILED":
        return <Badge variant="danger">Giao thất bại</Badge>;
      default:
        return <Badge variant="default">{status}</Badge>;
    }
  }

  return (
    <div className="space-y-5">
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
                onClick={() => void handleMerge(selectedIds)}
                className="inline-flex items-center gap-1.5 rounded bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-700 disabled:opacity-50"
              >
                {merging ? <Loader2 size={13} className="animate-spin" /> : <Merge size={13} />}
                Ghép DO Tổng ({selectedIds.length})
              </button>
            )}
            {canDispatchSelected && (
              <button
                type="button"
                onClick={() => setDispatchDOs(selectedRecords)}
                className="inline-flex items-center gap-1.5 rounded bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700"
              >
                <Truck size={13} />
                Bố trí NVGH &amp; Check FEFO ({selectedRecords.length})
              </button>
            )}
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

      {/* Smart Merge Suggestions Banner */}
      {suggestions.length > 0 && (
        <div className="rounded-lg border border-amber-200 bg-amber-50/70 p-3">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-bold text-amber-900">
              <Sparkles size={14} className="text-amber-600" />
              Gợi ý gộp nhanh: Phát hiện {suggestions.length} Cửa hàng đang có nhiều Lệnh Giao Hàng lẻ có thể gộp thành DO Tổng
            </div>
            <button
              type="button"
              disabled={merging}
              onClick={() => void handleMergeAllSuggestions()}
              className="inline-flex items-center gap-1 rounded bg-amber-700 px-2.5 py-1 text-[11px] font-semibold text-white shadow-sm hover:bg-amber-800 disabled:opacity-50"
            >
              {merging ? <Loader2 size={12} className="animate-spin" /> : <Merge size={12} />}
              Gộp tất cả gợi ý ({suggestions.length} cửa hàng)
            </button>
          </div>
          <div className="flex flex-wrap gap-2">
            {suggestions.map((sg) => (
              <div
                key={sg.group_key}
                className="flex items-center gap-2 rounded border border-amber-300 bg-white px-2.5 py-1.5 text-xs shadow-sm"
              >
                <div>
                  <span className="font-bold text-slate-800">
                    {sg.store_name || sg.customer_name || sg.customer_code}
                  </span>
                  <span className="ml-1.5 text-[11px] text-slate-500">
                    ({sg.delivery_order_ids.length} DO · {sg.order_count} đơn ·{" "}
                    {formatVNDFull(sg.total_amount)})
                  </span>
                </div>
                <button
                  type="button"
                  disabled={merging}
                  onClick={() =>
                    void handleMerge(
                      sg.delivery_order_ids,
                      sg.store_name || sg.customer_name || sg.customer_code || undefined
                    )
                  }
                  className="inline-flex items-center gap-1 rounded bg-amber-600 px-2 py-0.5 text-[11px] font-semibold text-white hover:bg-amber-700 disabled:opacity-50"
                >
                  <Merge size={11} />
                  Gộp thành DO Tổng
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* KPI Cards */}
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <StatCard
          label="Chờ xếp xe (Mới tạo)"
          value={stats.draft}
          icon={<Clock3 size={20} />}
          color="bg-slate-100 text-slate-700"
        />
        <StatCard
          label="Đã xếp xe / Đang giao"
          value={stats.inFlight}
          icon={<Truck size={20} />}
          color="bg-sky-50 text-sky-600"
        />
        <StatCard
          label="Giao thành công"
          value={stats.delivered}
          icon={<ClipboardCheck size={20} />}
          color="bg-emerald-50 text-emerald-600"
        />
        <StatCard
          label="Tổng COD đang giao"
          value={formatVNDFull(stats.totalCod)}
          icon={<Wallet size={20} />}
          color="bg-rose-50 text-rose-600"
        />
      </div>

      {/* Filter & Search bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white p-3 shadow-sm">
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
                  ? "bg-[#14263d] text-white"
                  : "bg-slate-100 text-slate-600 hover:bg-slate-200"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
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

          <div className="relative w-full sm:w-64">
            <Search
              size={14}
              className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400"
            />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Tìm mã DO, số đơn SO, cửa hàng, NVGH..."
              className="w-full rounded border border-slate-300 bg-white py-1.5 pl-8 pr-3 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
            />
          </div>
        </div>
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
                <th className="px-3 py-2">Mã Lệnh (DO)</th>
                <th className="px-3 py-2">Cửa hàng / Khách hàng</th>
                <th className="px-3 py-2">Đơn hàng con (SO)</th>
                <th className="px-3 py-2">NVGH / Phiếu xuất kho</th>
                <th className="px-3 py-2 text-center">Tổng SL</th>
                <th className="px-3 py-2 text-right">Tiền COD</th>
                <th className="px-3 py-2">Trạng thái</th>
                <th className="px-3 py-2 text-right">Thao tác</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={9} className="py-10 text-center text-xs text-slate-500">
                    <Loader2 size={16} className="mr-1.5 inline animate-spin text-sky-600" />
                    Đang tải danh sách Lệnh Giao Hàng...
                  </td>
                </tr>
              ) : filtered.length === 0 ? (
                <tr>
                  <td colSpan={9} className="py-10 text-center text-xs text-slate-400">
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
                      <td className="px-3 py-2">
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono font-bold text-slate-800">{d.code}</span>
                          {d.is_master && (
                            <span className="inline-flex items-center gap-0.5 rounded bg-sky-100 px-1.5 py-0.5 text-[9px] font-bold uppercase text-sky-800">
                              <Layers size={9} />
                              DO Tổng · {d.order_count}
                            </span>
                          )}
                        </div>
                        <div className="text-[10px] text-slate-400">
                          {formatDateTime(d.created_at)}
                        </div>
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-semibold text-slate-800">
                            {d.store_name || d.customer_name || "—"}
                          </span>
                          {d.store_route && (
                            <span className="rounded border border-sky-200 bg-sky-50 px-1.5 py-0.2 text-[9px] font-bold text-sky-700">
                              {d.store_route}
                            </span>
                          )}
                        </div>
                        <div className="max-w-[220px] truncate text-[10px] text-slate-500">
                          {d.customer_code ? `[${d.customer_code}] ` : ""}
                          {d.customer_address || ""}
                        </div>
                      </td>
                      <td className="px-3 py-2">
                        <div className="max-w-[200px] truncate font-mono text-[10px] text-slate-700">
                          {d.sources.map((s) => s.order_number).join(", ")}
                        </div>
                        {(d.suppliers || []).length > 0 && (
                          <div className="mt-0.5 flex flex-wrap gap-1">
                            {(d.suppliers || []).map((sup) => (
                              <span
                                key={sup}
                                className="rounded border border-amber-200 bg-amber-50 px-1 py-0.2 text-[9px] font-semibold text-amber-800"
                              >
                                {sup}
                              </span>
                            ))}
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-2">
                        <div className="font-medium text-slate-800">
                          {d.employee_code
                            ? `${d.employee_code} - ${d.employee_name || ""}`
                            : "Chưa xếp xe"}
                        </div>
                        {d.delivery_request_code && (
                          <div className="text-[10px] text-sky-700">
                            PXK: {d.delivery_request_code}
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-2 text-center font-bold text-slate-700">
                        {formatNumber(d.total_qty)}
                      </td>
                      <td className="px-3 py-2 text-right font-bold text-slate-800">
                        {formatVNDFull(d.total_amount)}
                      </td>
                      <td className="px-3 py-2">{renderStatusBadge(d.status)}</td>
                      <td className="px-3 py-2 text-right">
                        <button
                          type="button"
                          onClick={() => setDetailDO(d)}
                          className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-semibold text-slate-700 hover:bg-slate-50"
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
        selectedDOs={dispatchDOs}
        onClose={() => setDispatchDOs([])}
        onDispatched={(drCode, count, submittedToWarehouse) => {
          setToast(
            submittedToWarehouse
              ? `Đã kiểm tra FEFO, bố trí NVGH cho ${count} DO & gửi thẳng yêu cầu ${drCode} tới Thủ kho!`
              : `Đã lưu nháp Phiếu Xuất Kho ${drCode} cho ${count} DO.`
          );
          void loadData();
        }}
      />

      {/* Modal Chi tiết DO / Tách / Hủy gộp / In / Cập nhật giao */}
      <DeliveryOrderDetailModal
        record={detailDO}
        onClose={() => setDetailDO(null)}
        onUpdated={(msg) => {
          setToast(msg);
          void loadData();
        }}
      />
    </div>
  );
}

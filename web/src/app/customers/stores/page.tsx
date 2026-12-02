"use client";
// src/app/customers/stores/page.tsx
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import {
  Store as StoreIcon,
  CheckCircle2,
  Users,
  Plus,
  Download,
  Upload,
  Phone,
  MapPin,
  User,
  Route,
  Trash2,
  Loader2,
  X,
  FileSpreadsheet,
  Pencil,
  ExternalLink,
} from "lucide-react";
import PageHeader from "@/components/ui/PageHeader";
import AuthenticatedDownloadLink from "@/components/ui/AuthenticatedDownloadLink";
import StatCard from "@/components/ui/StatCard";
import DataTable, { Column } from "@/components/ui/DataTable";
import Badge from "@/components/ui/Badge";
import Drawer from "@/components/ui/Drawer";
import { API_URL, apiFetch } from "@/lib/api";
import { getInitials } from "@/lib/format";
import { downloadExcel } from "@/lib/excel";
import { useDistributorContext } from "@/lib/distributor-context";

interface StoreRow {
  id: string;
  distributorId: number | null;
  distributorCode: string;
  distributorName: string;
  code: string;
  name: string;
  phone: string;
  owner_name: string;
  address: string;
  district: string;
  city: string;
  route: string;
  status: "active" | "inactive";
  customerCount: number;
  created_at: string;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

const emptyForm = {
  distributor_id: "",
  code: "",
  name: "",
  phone: "",
  owner_name: "",
  address: "",
  district: "",
  city: "",
  route: "",
  status: "active",
};

function mapApiStore(row: Record<string, unknown>): StoreRow {
  return {
    id: String(row.id),
    distributorId: row.distributor_id != null ? Number(row.distributor_id) : null,
    distributorCode: String(row.distributor_code ?? ""),
    distributorName: String(row.distributor_name ?? ""),
    code: String(row.code ?? ""),
    name: String(row.name ?? ""),
    phone: String(row.phone ?? ""),
    owner_name: String(row.owner_name ?? ""),
    address: String(row.address ?? ""),
    district: String(row.district ?? ""),
    city: String(row.city ?? ""),
    route: String(row.route ?? ""),
    status: row.status === "inactive" ? "inactive" : "active",
    customerCount: Number(row.customer_count ?? 0),
    created_at: String(row.created_at ?? ""),
  };
}

export default function StoresPage() {
  const router = useRouter();
  const {
    distributors,
    effectiveDistributorId,
    effectiveDistributor,
    isSuperAdmin,
    isAllDistributorsMode,
  } = useDistributorContext();

  const [rows, setRows] = useState<StoreRow[]>([]);
  const [detail, setDetail] = useState<StoreRow | null>(null);
  const [statusFilter, setStatusFilter] = useState("Tất cả");
  const [routeFilter, setRouteFilter] = useState("Tất cả");
  const [selectedRowKeys, setSelectedRowKeys] = useState<Set<string>>(new Set());
  const [bulkDeleting, setBulkDeleting] = useState(false);

  // Đăng ký tuyến nhanh (inline trên cột + hàng loạt trên toolbar)
  const [inlineRouteId, setInlineRouteId] = useState<string | null>(null);
  const [inlineRouteValue, setInlineRouteValue] = useState("");
  const [savingInlineRoute, setSavingInlineRoute] = useState(false);
  const [bulkRouteValue, setBulkRouteValue] = useState("");
  const [bulkAssigningRoute, setBulkAssigningRoute] = useState(false);

  // Create / Edit Modal
  const [createOpen, setCreateOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState(emptyForm);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState("");

  // Upload Excel Modal
  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadDistId, setUploadDistId] = useState("");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);

  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  const loadStores = useCallback(() => {
    const params = new URLSearchParams({ limit: "5000" });
    if (effectiveDistributorId !== null) {
      params.set("distributor_id", String(effectiveDistributorId));
    }
    apiFetch(`${API_URL}/stores/?${params.toString()}`)
      .then(async (r) => {
        if (!r.ok) throw new Error("Không thể tải danh sách cửa hàng.");
        return r.json() as Promise<Array<Record<string, unknown>>>;
      })
      .then((list) => setRows(list.map(mapApiStore)))
      .catch((e: unknown) =>
        setError(e instanceof Error ? e.message : "Không thể tải danh sách cửa hàng."),
      );
  }, [effectiveDistributorId]);

  useEffect(() => {
    loadStores();
    setSelectedRowKeys(new Set());
  }, [loadStores]);

  const routeOptions = useMemo(() => {
    const set = new Set<string>();
    for (const r of rows) {
      if (r.route.trim()) set.add(r.route.trim());
    }
    return Array.from(set).sort((a, b) => a.localeCompare(b, "vi"));
  }, [rows]);

  const filtered = useMemo(() => {
    return rows.filter((r) => {
      if (statusFilter !== "Tất cả" && r.status !== statusFilter) return false;
      if (routeFilter === "__NONE__" && r.route.trim() !== "") return false;
      if (routeFilter !== "Tất cả" && routeFilter !== "__NONE__" && r.route.trim() !== routeFilter) {
        return false;
      }
      return true;
    });
  }, [rows, statusFilter, routeFilter]);

  function openCreate() {
    setEditingId(null);
    setForm({
      ...emptyForm,
      distributor_id:
        effectiveDistributorId !== null
          ? String(effectiveDistributorId)
          : distributors[0]
          ? String(distributors[0].id)
          : "",
    });
    setFormError("");
    setCreateOpen(true);
  }

  function openEdit(store: StoreRow) {
    setEditingId(store.id);
    setForm({
      distributor_id: store.distributorId != null ? String(store.distributorId) : "",
      code: store.code,
      name: store.name,
      phone: store.phone,
      owner_name: store.owner_name,
      address: store.address,
      district: store.district,
      city: store.city,
      route: store.route ?? "",
      status: store.status,
    });
    setFormError("");
    setDetail(null);
    setCreateOpen(true);
  }

  function openUploadModal() {
    setUploadError("");
    setUploadFile(null);
    setUploadDistId(
      effectiveDistributorId !== null
        ? String(effectiveDistributorId)
        : distributors[0]
        ? String(distributors[0].id)
        : "",
    );
    setUploadOpen(true);
  }

  async function openDetail(store: StoreRow) {
    try {
      const response = await apiFetch(`${API_URL}/stores/${store.id}`);
      if (!response.ok) throw new Error("Không thể tải chi tiết cửa hàng.");
      const data = (await response.json()) as Record<string, unknown>;
      setDetail(mapApiStore(data));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không thể tải chi tiết cửa hàng.");
    }
  }

  async function saveStore(e: React.FormEvent) {
    e.preventDefault();
    setFormError("");
    setError("");
    setMessage("");
    if (!form.code.trim() || !form.name.trim()) {
      setFormError("Mã cửa hàng và Tên cửa hàng là bắt buộc.");
      return;
    }
    const targetDistId =
      effectiveDistributorId !== null
        ? effectiveDistributorId
        : form.distributor_id
        ? Number(form.distributor_id)
        : null;
    if (isSuperAdmin && targetDistId === null) {
      setFormError("Vui lòng chọn Nhà phân phối.");
      return;
    }

    setSaving(true);
    try {
      const payload = {
        distributor_id: targetDistId,
        code: form.code.trim(),
        name: form.name.trim(),
        phone: form.phone.trim() || null,
        owner_name: form.owner_name.trim() || null,
        address: form.address.trim() || null,
        district: form.district.trim() || null,
        city: form.city.trim() || null,
        route: form.route.trim() || null,
        status: form.status || "active",
      };
      const response = await apiFetch(`${API_URL}/stores/${editingId ? editingId : ""}`, {
        method: editingId ? "PATCH" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const result = (await response.json().catch(() => ({}))) as { detail?: string; code?: string };
      if (!response.ok) throw new Error(result.detail ?? "Không thể lưu cửa hàng.");
      setMessage(editingId ? "Đã cập nhật cửa hàng." : `Đã tạo cửa hàng ${result.code ?? form.code}.`);
      setCreateOpen(false);
      setEditingId(null);
      loadStores();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Không thể lưu cửa hàng.");
    } finally {
      setSaving(false);
    }
  }

  async function submitUpload(e: React.FormEvent) {
    e.preventDefault();
    if (!uploadFile) {
      setUploadError("Vui lòng chọn file Excel (.xlsx hoặc .xlsm).");
      return;
    }
    const targetDistId =
      effectiveDistributorId !== null
        ? effectiveDistributorId
        : uploadDistId
        ? Number(uploadDistId)
        : null;
    setUploading(true);
    setUploadError("");
    setError("");
    setMessage("");
    try {
      const body = new FormData();
      body.append("file", uploadFile);
      const qs = targetDistId !== null ? `?distributor_id=${targetDistId}` : "";
      const response = await apiFetch(`${API_URL}/stores/upload${qs}`, {
        method: "POST",
        body,
      });
      const result = (await response.json().catch(() => ({}))) as {
        imported?: number;
        created?: number;
        updated?: number;
        detail?: string;
      };
      if (!response.ok) throw new Error(result.detail ?? "Không thể nhập file cửa hàng.");
      setMessage(
        `Đã nhập ${result.imported ?? 0} cửa hàng (Thêm mới: ${result.created ?? 0}, Cập nhật: ${result.updated ?? 0}).`,
      );
      setUploadOpen(false);
      setUploadFile(null);
      loadStores();
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : "Không thể tải file Excel.");
    } finally {
      setUploading(false);
    }
  }

  async function deleteStore(store: StoreRow) {
    if (
      !window.confirm(
        `Xóa cửa hàng "${store.name}" (${store.code})? Các mã khách hàng đang ghép sẽ được gỡ liên kết cửa hàng (không bị xóa mã KH).`,
      )
    ) {
      return;
    }
    setError("");
    setMessage("");
    const response = await apiFetch(`${API_URL}/stores/${store.id}`, { method: "DELETE" });
    const result = (await response.json().catch(() => ({}))) as { detail?: string };
    if (!response.ok) throw new Error(result.detail ?? "Không thể xóa cửa hàng.");
    setRows((current) => current.filter((item) => item.id !== store.id));
    setSelectedRowKeys((prev) => {
      const next = new Set(prev);
      next.delete(store.id);
      return next;
    });
    setDetail(null);
    setMessage(`Đã xóa cửa hàng ${store.code}.`);
  }

  async function saveInlineRoute(store: StoreRow, nextRouteRaw: string) {
    const nextRoute = nextRouteRaw.trim();
    if (nextRoute === (store.route || "").trim()) {
      setInlineRouteId(null);
      return;
    }
    setSavingInlineRoute(true);
    setError("");
    setMessage("");
    try {
      const response = await apiFetch(`${API_URL}/stores/${store.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ route: nextRoute || null }),
      });
      const result = (await response.json().catch(() => ({}))) as { detail?: string };
      if (!response.ok) throw new Error(result.detail ?? "Không thể cập nhật tuyến cho cửa hàng.");
      setRows((current) =>
        current.map((item) => (item.id === store.id ? { ...item, route: nextRoute } : item)),
      );
      if (detail && detail.id === store.id) {
        setDetail({ ...detail, route: nextRoute });
      }
      setInlineRouteId(null);
      setMessage(
        nextRoute
          ? `Đã đăng ký tuyến "${nextRoute}" cho cửa hàng ${store.code}.`
          : `Đã gỡ tuyến của cửa hàng ${store.code}.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi cập nhật tuyến cửa hàng.");
    } finally {
      setSavingInlineRoute(false);
    }
  }

  async function bulkAssignRoute(clearRoute = false) {
    const ids = Array.from(selectedRowKeys);
    if (ids.length === 0) return;
    const cleanRoute = clearRoute ? "" : bulkRouteValue.trim();
    if (!clearRoute && !cleanRoute) {
      setError("Vui lòng nhập hoặc chọn tên Tuyến để đăng ký hàng loạt.");
      return;
    }
    setBulkAssigningRoute(true);
    setError("");
    setMessage("");
    try {
      const response = await apiFetch(`${API_URL}/stores/bulk-assign-route`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          store_ids: ids.map(Number),
          route: cleanRoute || null,
        }),
      });
      const result = (await response.json().catch(() => ({}))) as {
        updated?: number;
        updated_ids?: number[];
        detail?: string;
      };
      if (!response.ok) throw new Error(result.detail ?? "Không thể đăng ký tuyến hàng loạt.");
      const updatedSet = new Set((result.updated_ids ?? ids).map(String));
      setRows((current) =>
        current.map((item) => (updatedSet.has(item.id) ? { ...item, route: cleanRoute } : item)),
      );
      setSelectedRowKeys(new Set());
      if (!clearRoute) setBulkRouteValue("");
      setMessage(
        cleanRoute
          ? `Đã đăng ký tuyến "${cleanRoute}" cho ${result.updated ?? updatedSet.size} cửa hàng.`
          : `Đã gỡ tuyến cho ${result.updated ?? updatedSet.size} cửa hàng.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi đăng ký tuyến hàng loạt.");
    } finally {
      setBulkAssigningRoute(false);
    }
  }

  async function bulkDeleteStores() {
    const ids = Array.from(selectedRowKeys);
    if (ids.length === 0) return;
    if (
      !window.confirm(
        `Xóa ${ids.length} cửa hàng đã chọn? Các mã khách hàng đang ghép với các cửa hàng này sẽ chỉ bị gỡ liên kết (không xóa mã KH).`,
      )
    ) {
      return;
    }
    setBulkDeleting(true);
    setError("");
    setMessage("");
    try {
      const response = await apiFetch(`${API_URL}/stores/bulk-delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ store_ids: ids.map(Number) }),
      });
      const result = (await response.json().catch(() => ({}))) as {
        deleted?: number;
        deleted_ids?: number[];
        skipped?: Array<{ code: string; reason: string }>;
        detail?: string;
      };
      if (!response.ok) throw new Error(result.detail ?? "Không thể xóa hàng loạt cửa hàng.");
      const deletedSet = new Set((result.deleted_ids ?? []).map(String));
      if (deletedSet.size > 0) {
        setRows((current) => current.filter((item) => !deletedSet.has(item.id)));
        if (detail && deletedSet.has(detail.id)) setDetail(null);
      }
      setSelectedRowKeys(new Set());
      const skipped = result.skipped ?? [];
      if (skipped.length > 0) {
        setMessage(`Đã xóa ${result.deleted ?? deletedSet.size} cửa hàng.`);
        setError(
          `Bỏ qua ${skipped.length} cửa hàng: ${skipped.map((s) => `${s.code} (${s.reason})`).join(", ")}.`,
        );
      } else {
        setMessage(`Đã xóa thành công ${result.deleted ?? deletedSet.size} cửa hàng.`);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi khi xóa hàng loạt cửa hàng.");
    } finally {
      setBulkDeleting(false);
    }
  }

  function exportStores() {
    downloadExcel(
      filtered.map((store) => ({
        ...(isAllDistributorsMode
          ? { "Nhà phân phối": store.distributorName || store.distributorCode || "" }
          : {}),
        "Mã cửa hàng": store.code,
        "Tên cửa hàng": store.name,
        "Tuyến": store.route ?? "",
        "Số mã KH ghép": store.customerCount,
        "Điện thoại": store.phone,
        "Chủ hộ": store.owner_name,
        "Địa chỉ": [store.address, store.district, store.city].filter(Boolean).join(", "),
        "Trạng thái": store.status === "active" ? "Hoạt động" : "Ngưng giao",
      })),
      `cua-hang-${new Date().toISOString().slice(0, 10)}`,
      "Cửa hàng",
    );
  }

  const activeCount = filtered.filter((s) => s.status === "active").length;
  const totalLinkedCustomers = filtered.reduce((acc, s) => acc + s.customerCount, 0);

  const columns = useMemo<Column<StoreRow>[]>(() => {
    const cols: Column<StoreRow>[] = [
      {
        key: "code",
        title: "Mã cửa hàng",
        sortable: true,
        render: (val) => <span className="font-mono font-semibold text-slate-800">{String(val)}</span>,
      },
      {
        key: "name",
        title: "Tên cửa hàng",
        sortable: true,
        render: (_, row) => (
          <div>
            <p className="font-medium text-gray-900">{row.name}</p>
            <p className="text-xs text-gray-400">
              {[row.address, row.district, row.city].filter(Boolean).join(", ") || "—"}
            </p>
          </div>
        ),
      },
    ];
    if (isAllDistributorsMode) {
      cols.push({
        key: "distributorName",
        title: "Nhà phân phối",
        sortable: true,
        render: (_, row) =>
          row.distributorCode ? (
            <span className="inline-flex items-center rounded bg-slate-100 px-1.5 py-0.5 text-[11px] font-medium text-slate-700">
              {row.distributorCode}
            </span>
          ) : (
            <span className="text-gray-400">—</span>
          ),
      });
    }
    cols.push(
      {
        key: "route",
        title: "Đăng ký tuyến",
        sortable: true,
        render: (_, row) => {
          const isEditing = inlineRouteId === row.id;
          if (isEditing) {
            return (
              <div
                className="flex items-center gap-1"
                onClick={(e) => e.stopPropagation()}
              >
                <input
                  type="text"
                  autoFocus
                  list="store-route-suggestions"
                  value={inlineRouteValue}
                  disabled={savingInlineRoute}
                  onChange={(e) => setInlineRouteValue(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      void saveInlineRoute(row, inlineRouteValue);
                    } else if (e.key === "Escape") {
                      setInlineRouteId(null);
                    }
                  }}
                  placeholder="VD: Tuyến 1..."
                  className="w-28 rounded border border-sky-400 bg-white px-1.5 py-0.5 text-xs text-slate-800 focus:outline-none focus:ring-1 focus:ring-sky-500"
                />
                <button
                  type="button"
                  disabled={savingInlineRoute}
                  onClick={() => void saveInlineRoute(row, inlineRouteValue)}
                  className="rounded bg-sky-600 p-1 text-white hover:bg-sky-700 disabled:bg-slate-300"
                  title="Lưu tuyến"
                >
                  {savingInlineRoute ? (
                    <Loader2 size={11} className="animate-spin" />
                  ) : (
                    <CheckCircle2 size={11} />
                  )}
                </button>
                <button
                  type="button"
                  disabled={savingInlineRoute}
                  onClick={() => setInlineRouteId(null)}
                  className="rounded bg-slate-200 p-1 text-slate-600 hover:bg-slate-300"
                  title="Hủy"
                >
                  <X size={11} />
                </button>
              </div>
            );
          }
          return (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                setInlineRouteId(row.id);
                setInlineRouteValue(row.route || "");
              }}
              className="group inline-flex items-center gap-1 rounded transition-colors hover:bg-sky-50 px-1 py-0.5"
              title="Bấm để đăng ký hoặc đổi tuyến giao hàng cho cửa hàng này"
            >
              {row.route ? (
                <>
                  <Badge variant="info">{row.route}</Badge>
                  <Pencil size={11} className="text-slate-400 opacity-0 group-hover:opacity-100 transition-opacity" />
                </>
              ) : (
                <span className="inline-flex items-center gap-1 rounded border border-dashed border-sky-300 bg-sky-50/60 px-2 py-0.5 text-[11px] font-medium text-sky-700 hover:bg-sky-100">
                  <Route size={11} />
                  + Đăng ký tuyến
                </span>
              )}
            </button>
          );
        },
      },
      {
        key: "owner_name",
        title: "Chủ hộ / ĐT",
        render: (_, row) => (
          <div className="text-xs">
            <p className="text-gray-800">{row.owner_name || "—"}</p>
            {row.phone && <p className="text-gray-400">{row.phone}</p>}
          </div>
        ),
      },
      {
        key: "customerCount",
        title: "Mã KH ghép",
        sortable: true,
        align: "center",
        render: (_, row) => (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              router.push(`/customers?store_id=${row.id}`);
            }}
            className="inline-flex items-center gap-1 rounded-full bg-sky-50 hover:bg-sky-100 border border-sky-200 px-2 py-0.5 text-xs font-semibold text-sky-700 transition-colors"
            title="Xem các mã khách hàng thuộc cửa hàng này"
          >
            {row.customerCount} KH
            <ExternalLink size={11} />
          </button>
        ),
      },
      {
        key: "status",
        title: "Trạng thái",
        sortable: true,
        render: (val) =>
          val === "active" ? (
            <Badge variant="success">Hoạt động</Badge>
          ) : (
            <Badge variant="danger">Ngưng giao</Badge>
          ),
      },
    );
    return cols;
  }, [isAllDistributorsMode, router, inlineRouteId, inlineRouteValue, savingInlineRoute]);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Cửa hàng & Điểm bán thực tế"
        subtitle={
          effectiveDistributor
            ? `Danh sách cửa hàng thực tế thuộc NPP [${effectiveDistributor.code}] ${effectiveDistributor.name}`
            : "Đăng ký danh sách cửa hàng thực tế để ghép nhiều mã khách hàng về cùng điểm bán"
        }
        actions={
          <div className="flex flex-wrap gap-2">
            <AuthenticatedDownloadLink
              href={`${API_URL}/stores/template`}
              className="flex items-center gap-2 border border-gray-200 bg-white text-gray-700 px-3 py-2 rounded-lg text-sm font-medium hover:bg-gray-50"
            >
              <Download size={16} />
              Tải mẫu Excel
            </AuthenticatedDownloadLink>
            <button
              onClick={openUploadModal}
              className="flex items-center gap-2 border border-gray-200 bg-white text-gray-700 px-3 py-2 rounded-lg text-sm font-medium hover:bg-gray-50"
            >
              <Upload size={16} />
              Upload Excel
            </button>
            <button
              onClick={exportStores}
              disabled={filtered.length === 0}
              className="flex items-center gap-2 border border-gray-200 bg-white text-gray-700 px-3 py-2 rounded-lg text-sm font-medium hover:bg-gray-50 disabled:opacity-50"
            >
              <Download size={16} />
              Tải Excel
            </button>
            <button
              onClick={openCreate}
              className="flex items-center gap-2 bg-sky-600 hover:bg-sky-700 text-white px-4 py-2 rounded-lg text-sm font-medium transition-colors"
            >
              <Plus size={16} />
              Thêm cửa hàng
            </button>
          </div>
        }
      />

      {error && (
        <div className="bg-red-50 border border-red-200 text-red-700 rounded-lg px-4 py-3 text-sm">
          {error}
        </div>
      )}
      {message && (
        <div className="bg-emerald-50 border border-emerald-200 text-emerald-700 rounded-lg px-4 py-3 text-sm">
          {message}
        </div>
      )}

      <div className="grid grid-cols-2 lg:grid-cols-3 gap-4">
        <StatCard
          label="Tổng cửa hàng"
          value={filtered.length}
          icon={<StoreIcon size={20} />}
          color="bg-sky-50 text-sky-600"
        />
        <StatCard
          label="Đang hoạt động"
          value={activeCount}
          icon={<CheckCircle2 size={20} />}
          color="bg-emerald-50 text-emerald-600"
        />
        <StatCard
          label="Tổng mã KH đã ghép"
          value={totalLinkedCustomers}
          icon={<Users size={20} />}
          color="bg-amber-50 text-amber-600"
        />
      </div>

      <DataTable
        data={filtered}
        columns={columns}
        selectable
        selectAllAcrossPages
        selectedKeys={selectedRowKeys}
        onSelectedKeysChange={setSelectedRowKeys}
        getRowKey={(row) => row.id}
        searchKeys={["code", "name", "route", "phone", "owner_name", "address", "district", "city"]}
        searchPlaceholder="Tìm mã, tên cửa hàng, chủ hộ, SĐT, tuyến, địa chỉ..."
        onRowClick={(row) => void openDetail(row)}
        emptyMessage="Chưa có cửa hàng nào trong phạm vi Nhà phân phối này"
        toolbar={
          <>
            <datalist id="store-route-suggestions">
              {routeOptions.map((rt) => (
                <option key={rt} value={rt} />
              ))}
            </datalist>
            {filtered.length > 0 && selectedRowKeys.size < filtered.length && (
              <button
                type="button"
                onClick={() => setSelectedRowKeys(new Set(filtered.map((s) => s.id)))}
                className="rounded-lg border border-sky-200 bg-sky-50 px-2.5 py-1.5 text-xs font-semibold text-sky-700 hover:bg-sky-100 whitespace-nowrap transition-colors"
              >
                Chọn tất cả ({filtered.length} CH)
              </button>
            )}
            {selectedRowKeys.size > 0 && (
              <>
                <div className="flex items-center gap-1.5 rounded-lg border border-sky-200 bg-sky-50 px-2 py-1">
                  <Route size={13} className="text-sky-700 shrink-0" />
                  <input
                    type="text"
                    list="store-route-suggestions"
                    value={bulkRouteValue}
                    onChange={(e) => setBulkRouteValue(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        void bulkAssignRoute(false);
                      }
                    }}
                    placeholder="Nhập / chọn tuyến..."
                    className="w-36 rounded border border-sky-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
                  />
                  <button
                    type="button"
                    disabled={bulkAssigningRoute || !bulkRouteValue.trim()}
                    onClick={() => void bulkAssignRoute(false)}
                    className="inline-flex items-center gap-1 rounded bg-sky-600 hover:bg-sky-700 disabled:bg-slate-300 px-2.5 py-1 text-xs font-semibold text-white whitespace-nowrap transition-colors"
                  >
                    {bulkAssigningRoute ? <Loader2 size={12} className="animate-spin" /> : <CheckCircle2 size={12} />}
                    Đăng ký tuyến ({selectedRowKeys.size})
                  </button>
                  <button
                    type="button"
                    disabled={bulkAssigningRoute}
                    onClick={() => void bulkAssignRoute(true)}
                    className="rounded px-1.5 py-1 text-[11px] font-medium text-sky-700 hover:bg-sky-100 whitespace-nowrap"
                    title="Gỡ tuyến của các cửa hàng đã chọn"
                  >
                    Gỡ tuyến
                  </button>
                </div>
                <div className="flex items-center gap-1.5 rounded-lg border border-red-200 bg-red-50 px-2 py-1">
                  <button
                    type="button"
                    disabled={bulkDeleting}
                    onClick={() => void bulkDeleteStores()}
                    className="inline-flex items-center gap-1.5 rounded bg-red-600 hover:bg-red-700 disabled:bg-slate-300 px-2.5 py-1 text-xs font-semibold text-white whitespace-nowrap transition-colors"
                  >
                    {bulkDeleting ? <Loader2 size={13} className="animate-spin" /> : <Trash2 size={13} />}
                    {bulkDeleting ? "Đang xóa..." : `Xóa đã chọn (${selectedRowKeys.size} CH)`}
                  </button>
                  <button
                    type="button"
                    disabled={bulkDeleting}
                    onClick={() => setSelectedRowKeys(new Set())}
                    className="rounded px-1.5 py-1 text-[11px] font-medium text-red-700 hover:bg-red-100 whitespace-nowrap"
                  >
                    Bỏ chọn
                  </button>
                </div>
              </>
            )}
            <select
              value={routeFilter}
              onChange={(e) => setRouteFilter(e.target.value)}
              className="px-3 py-2 bg-white border border-gray-200 rounded-lg text-xs font-medium focus:outline-none focus:ring-2 focus:ring-sky-500"
            >
              <option value="Tất cả">Tất cả tuyến ({routeOptions.length})</option>
              <option value="__NONE__">Chưa phân tuyến</option>
              {routeOptions.map((rt) => (
                <option key={rt} value={rt}>
                  {rt}
                </option>
              ))}
            </select>
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              className="px-3 py-2 bg-white border border-gray-200 rounded-lg text-xs font-medium focus:outline-none focus:ring-2 focus:ring-sky-500"
            >
              <option value="Tất cả">Tất cả trạng thái</option>
              <option value="active">Hoạt động</option>
              <option value="inactive">Ngưng giao</option>
            </select>
          </>
        }
      />

      {/* Modal Thêm / Sửa Cửa hàng (Chuẩn CreateOrderForm) */}
      {createOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <form
            onSubmit={saveStore}
            className="w-full max-w-2xl border border-slate-400 bg-white shadow-lg"
          >
            <div className="bg-[#14263d] px-3 py-2 text-white flex items-center justify-between">
              <div className="flex items-center gap-2">
                <StoreIcon size={17} className="text-red-500" />
                <span className="text-xs font-bold uppercase tracking-wide text-white">
                  {editingId ? "Cập nhật thông tin cửa hàng" : "Thêm mới cửa hàng thực tế"}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setCreateOpen(false)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>

            <div className="border-b border-slate-200 px-3 py-2.5 space-y-2.5">
              {formError && (
                <div className="rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
                  {formError}
                </div>
              )}

              <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2">
                <div>
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Nhà phân phối (Tenant) <span className="text-red-600">*</span>
                  </label>
                  {isSuperAdmin ? (
                    <select
                      required
                      disabled={Boolean(editingId)}
                      value={form.distributor_id}
                      onChange={(e) => setForm({ ...form, distributor_id: e.target.value })}
                      className={inputCls}
                    >
                      <option value="">— Chọn Nhà phân phối —</option>
                      {distributors.map((d) => (
                        <option key={d.id} value={String(d.id)}>
                          [{d.code}] {d.name}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      disabled
                      value={
                        effectiveDistributor
                          ? `[${effectiveDistributor.code}] ${effectiveDistributor.name}`
                          : "Nhà phân phối hiện tại"
                      }
                      className={inputCls}
                    />
                  )}
                </div>

                <div>
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Mã cửa hàng <span className="text-red-600">*</span>
                  </label>
                  <input
                    required
                    disabled={Boolean(editingId)}
                    placeholder="VD: CH-0001"
                    value={form.code}
                    onChange={(e) => setForm({ ...form, code: e.target.value })}
                    className={inputCls}
                  />
                </div>

                <div className="sm:col-span-2">
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Tên cửa hàng thực tế <span className="text-red-600">*</span>
                  </label>
                  <input
                    required
                    placeholder="VD: Tạp Hóa Mai Linh"
                    value={form.name}
                    onChange={(e) => setForm({ ...form, name: e.target.value })}
                    className={inputCls}
                  />
                </div>

                <div>
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Tuyến bán hàng / Giao hàng
                  </label>
                  <input
                    list="store-route-suggestions"
                    placeholder="VD: Tuyến 1, Thứ 2..."
                    value={form.route}
                    onChange={(e) => setForm({ ...form, route: e.target.value })}
                    className={inputCls}
                  />
                </div>

                <div>
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Trạng thái
                  </label>
                  <select
                    value={form.status}
                    onChange={(e) => setForm({ ...form, status: e.target.value })}
                    className={inputCls}
                  >
                    <option value="active">Hoạt động</option>
                    <option value="inactive">Ngưng giao</option>
                  </select>
                </div>

                <div>
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Chủ hộ / Người đại diện
                  </label>
                  <input
                    placeholder="Họ tên chủ cửa hàng"
                    value={form.owner_name}
                    onChange={(e) => setForm({ ...form, owner_name: e.target.value })}
                    className={inputCls}
                  />
                </div>

                <div>
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Số điện thoại
                  </label>
                  <input
                    placeholder="VD: 0912345678"
                    value={form.phone}
                    onChange={(e) => setForm({ ...form, phone: e.target.value })}
                    className={inputCls}
                  />
                </div>

                <div className="sm:col-span-2">
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Địa chỉ điểm bán
                  </label>
                  <input
                    placeholder="Số nhà, đường, phường/xã..."
                    value={form.address}
                    onChange={(e) => setForm({ ...form, address: e.target.value })}
                    className={inputCls}
                  />
                </div>

                <div>
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Quận / Huyện
                  </label>
                  <input
                    placeholder="Quận / Huyện"
                    value={form.district}
                    onChange={(e) => setForm({ ...form, district: e.target.value })}
                    className={inputCls}
                  />
                </div>

                <div>
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Tỉnh / Thành phố
                  </label>
                  <input
                    placeholder="Tỉnh / Thành phố"
                    value={form.city}
                    onChange={(e) => setForm({ ...form, city: e.target.value })}
                    className={inputCls}
                  />
                </div>
              </div>
            </div>

            <div className="border-t border-slate-300 bg-slate-100 px-3 py-2 flex items-center justify-between gap-3">
              <span className="text-[10px] text-slate-500">
                1 Cửa hàng thực tế có thể ghép với nhiều mã Khách hàng (nhiều MST) khác nhau.
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setCreateOpen(false)}
                  className="rounded bg-red-700 hover:bg-red-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
                >
                  Đóng
                </button>
                <button
                  type="submit"
                  disabled={saving}
                  className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
                >
                  {saving ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
                  {editingId ? "Lưu cập nhật" : "Lưu cửa hàng"}
                </button>
              </div>
            </div>
          </form>
        </div>
      )}

      {/* Modal Upload Excel Cửa hàng (Chuẩn CreateOrderForm) */}
      {uploadOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4">
          <form
            onSubmit={submitUpload}
            className="w-full max-w-lg border border-slate-400 bg-white shadow-lg"
          >
            <div className="bg-[#14263d] px-3 py-2 text-white flex items-center justify-between">
              <div className="flex items-center gap-2">
                <FileSpreadsheet size={17} className="text-red-500" />
                <span className="text-xs font-bold uppercase tracking-wide text-white">
                  Upload danh sách cửa hàng từ Excel
                </span>
              </div>
              <button
                type="button"
                onClick={() => setUploadOpen(false)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>

            <div className="border-b border-slate-200 px-3 py-2.5 space-y-2.5">
              {uploadError && (
                <div className="rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
                  {uploadError}
                </div>
              )}

              <div>
                <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                  Nhà phân phối mặc định (dùng khi cột &ldquo;Nhà phân phối&rdquo; trong Excel để trống)
                </label>
                {isSuperAdmin && effectiveDistributorId === null ? (
                  <select
                    value={uploadDistId}
                    onChange={(e) => setUploadDistId(e.target.value)}
                    className={inputCls}
                  >
                    <option value="">— Lấy theo cột Nhà phân phối trong Excel —</option>
                    {distributors.map((d) => (
                      <option key={d.id} value={String(d.id)}>
                        [{d.code}] {d.name}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    disabled
                    value={
                      effectiveDistributor
                        ? `[${effectiveDistributor.code}] ${effectiveDistributor.name}`
                        : "Nhà phân phối hiện tại"
                    }
                    className={inputCls}
                  />
                )}
              </div>

              <div>
                <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                  Chọn file Excel (.xlsx, .xlsm) <span className="text-red-600">*</span>
                </label>
                <input
                  ref={fileInput}
                  type="file"
                  accept=".xlsx,.xlsm"
                  onChange={(e) => setUploadFile(e.target.files?.[0] ?? null)}
                  className={inputCls}
                />
                <p className="mt-1 text-[10px] text-slate-500">
                  Nếu Mã cửa hàng đã tồn tại trong NPP, hệ thống tự động cập nhật thông tin mới.
                </p>
              </div>
            </div>

            <div className="border-t border-slate-300 bg-slate-100 px-3 py-2 flex items-center justify-between gap-3">
              <AuthenticatedDownloadLink
                href={`${API_URL}/stores/template`}
                className="text-[11px] font-semibold text-sky-700 hover:underline"
              >
                Tải file mẫu Excel
              </AuthenticatedDownloadLink>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setUploadOpen(false)}
                  className="rounded bg-red-700 hover:bg-red-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
                >
                  Đóng
                </button>
                <button
                  type="submit"
                  disabled={uploading || !uploadFile}
                  className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
                >
                  {uploading ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
                  Tải lên
                </button>
              </div>
            </div>
          </form>
        </div>
      )}

      {/* Drawer chi tiết cửa hàng */}
      <Drawer
        open={detail !== null}
        onClose={() => setDetail(null)}
        title="Chi tiết cửa hàng"
        subtitle={detail?.name}
      >
        {detail && (
          <div className="p-5 space-y-5">
            <div className="flex items-center gap-3">
              <div className="w-12 h-12 rounded-full bg-sky-500 flex items-center justify-center flex-shrink-0">
                <span className="text-white font-bold text-sm">{getInitials(detail.name)}</span>
              </div>
              <div className="flex-1 min-w-0">
                <p className="font-bold text-gray-900 text-sm truncate">{detail.name}</p>
                <p className="text-xs text-gray-400">
                  {detail.code} · {detail.district || detail.city || "—"}
                </p>
              </div>
              <Badge variant={detail.status === "active" ? "success" : "danger"}>
                {detail.status === "active" ? "Hoạt động" : "Ngưng giao"}
              </Badge>
            </div>

            <div className="rounded-xl border border-gray-100 divide-y divide-gray-50">
              <InfoRow icon={<Route size={14} />} label="Tuyến" value={detail.route || "—"} />
              <InfoRow icon={<Phone size={14} />} label="Điện thoại" value={detail.phone || "—"} />
              <InfoRow icon={<User size={14} />} label="Chủ hộ" value={detail.owner_name || "—"} />
              <InfoRow
                icon={<MapPin size={14} />}
                label="Địa chỉ"
                value={[detail.address, detail.district, detail.city].filter(Boolean).join(", ") || "—"}
              />
              <InfoRow
                icon={<Users size={14} />}
                label="Mã KH đã ghép"
                value={`${detail.customerCount} khách hàng`}
              />
            </div>

            <button
              type="button"
              onClick={() => router.push(`/customers?store_id=${detail.id}`)}
              className="w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-sky-200 bg-sky-50 py-2 text-xs font-semibold text-sky-700 hover:bg-sky-100"
            >
              <ExternalLink size={14} />
              Xem danh sách mã KH thuộc cửa hàng này
            </button>

            <div className="grid grid-cols-2 gap-2">
              <button
                onClick={() => openEdit(detail)}
                className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-sky-200 py-2 text-sm font-medium text-sky-600 hover:bg-sky-50"
              >
                <Pencil size={14} />
                Sửa cửa hàng
              </button>
              <button
                onClick={() =>
                  deleteStore(detail).catch((e: unknown) =>
                    setError(e instanceof Error ? e.message : "Không thể xóa cửa hàng."),
                  )
                }
                className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-red-200 py-2 text-sm font-medium text-red-600 hover:bg-red-50"
              >
                <Trash2 size={14} />
                Xóa cửa hàng
              </button>
            </div>
          </div>
        )}
      </Drawer>
    </div>
  );
}

function InfoRow({ icon, label, value }: { icon: React.ReactNode; label: string; value: string }) {
  return (
    <div className="flex items-start gap-3 px-3 py-2.5">
      <span className="text-gray-400 flex-shrink-0 mt-0.5">{icon}</span>
      <span className="text-xs text-gray-400 w-28 flex-shrink-0 leading-5">{label}</span>
      <span className="text-xs text-gray-800 font-medium leading-5 break-words">{value}</span>
    </div>
  );
}

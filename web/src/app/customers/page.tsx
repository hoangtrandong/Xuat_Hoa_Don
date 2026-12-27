"use client";
// src/app/customers/page.tsx
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import {
  Users, CheckCircle2, Wallet, AlertTriangle, Plus, Download, Upload,
  X, FileSpreadsheet, Loader2, Trash2, UserX, Store as StoreIcon,
} from "lucide-react";
import PageHeader from "@/components/ui/PageHeader";
import AuthenticatedDownloadLink from "@/components/ui/AuthenticatedDownloadLink";
import StatCard from "@/components/ui/StatCard";
import DataTable, { Column } from "@/components/ui/DataTable";
import Badge from "@/components/ui/Badge";
import Drawer from "@/components/ui/Drawer";
import CustomerDetail from "@/components/customers/CustomerDetail";
import type { Customer, CustomerCompanyInfo } from "@/lib/mock-customers";
import { formatCustomerCode, formatVND } from "@/lib/format";
import { cn } from "@/lib/utils";
import { API_URL, apiFetch } from "@/lib/api";
import { downloadExcel } from "@/lib/excel";
import { useDistributorContext } from "@/lib/distributor-context";
import { usePermission } from "@/lib/permissions";

const customerTypes = ["Đại lý", "Cửa hàng", "Nhà phân phối", "HORECA"];

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

interface CompanyOption {
  id: string;
  distributorId: number | null;
  code: string;
  name: string;
}

type CustomerTableRow = Customer & {
  rowKey: string;
  rowCompanyId: string;
  rowCompanyCode: string;
  rowCompanyName: string;
};

const emptyForm = {
  distributor_id: "",
  code: "",
  name: "",
  address: "",
  type: "RETAIL",
  tier: "B",
  email: "",
  citizen_id: "",
  tax_code: "",
  status: "active",
  store_id: "",
  store_route: "",
  company_id: "",
  company_ids: [] as string[],
  manager_code: "",
};

function mapApiCustomer(row: Record<string, unknown>): Customer {
  const rawCompanies = Array.isArray(row.companies)
    ? (row.companies as Array<Record<string, unknown>>)
    : [];
  const companies: CustomerCompanyInfo[] = rawCompanies.map((c) => ({
    id: String(c.id),
    code: String(c.code ?? ""),
    name: String(c.name ?? ""),
    taxCode: c.tax_code ? String(c.tax_code) : undefined,
    isPrimary: Boolean(c.is_primary),
  }));
  if (companies.length === 0 && row.company_id != null) {
    companies.push({
      id: String(row.company_id),
      code: String(row.company_code ?? ""),
      name: String(row.company_name ?? ""),
      isPrimary: true,
    });
  }
  const companyIds = companies.map((c) => c.id);
  const companyCodeJoined = companies.map((c) => c.code).filter(Boolean).join(", ");
  const companyNameJoined = companies.map((c) => c.name).filter(Boolean).join(", ");

  return {
    id: String(row.id),
    distributorId: row.distributor_id != null ? String(row.distributor_id) : "",
    distributorCode: String(row.distributor_code ?? ""),
    distributorName: String(row.distributor_name ?? ""),
    code: String(row.code ?? ""),
    name: String(row.name ?? ""),
    type:
      row.type === "DISTRIBUTOR"
        ? "Nhà phân phối"
        : row.type === "WHOLESALE"
          ? "Đại lý"
          : row.type === "HORECA"
            ? "HORECA"
            : "Cửa hàng",
    tier: String(row.tier ?? "B") as Customer["tier"],
    contactName: "",
    email: String(row.email ?? ""),
    citizenId: String(row.citizen_id ?? ""),
    taxCode: String(row.tax_code ?? ""),
    address: String(row.address ?? ""),
    district: "",
    status: row.status === "inactive" ? "inactive" : "active",
    debitBalance: Number(row.current_debt ?? 0),
    totalSpend: 0,
    createdAt: String(row.created_at ?? ""),
    staffCode: String(row.staff_code ?? ""),
    staffName: String(row.staff_name ?? ""),
    managerCode: String(row.manager_code ?? ""),
    managerName: String(row.manager_name ?? ""),
    storeId: row.store_id != null ? String(row.store_id) : "",
    companyId: companyIds[0] ?? (row.company_id != null ? String(row.company_id) : ""),
    companyIds,
    companies,
    storeCode: String(row.store_code ?? ""),
    storeName: String(row.store_name ?? ""),
    storeRoute: String(row.store_route ?? ""),
    companyCode: companyCodeJoined || String(row.company_code ?? ""),
    companyName: companyNameJoined || String(row.company_name ?? ""),
  };
}

export default function CustomersPage() {
  const { can } = usePermission();
  const canCreateCustomer = can("customers.list", "create");
  const router = useRouter();
  const {
    distributors,
    effectiveDistributorId,
    effectiveDistributor,
    isSuperAdmin,
    isAllDistributorsMode,
  } = useDistributorContext();

  const [typeFilter, setTypeFilter] = useState("Tất cả");
  const [statusFilter, setStatusFilter] = useState("Tất cả");
  const [companyFilter, setCompanyFilter] = useState("ALL");
  const [storeFilter, setStoreFilter] = useState("ALL");
  const [managerFilter, setManagerFilter] = useState("ALL");
  const [bulkCompanyId, setBulkCompanyId] = useState("");
  const [bulkAssigning, setBulkAssigning] = useState(false);
  const [bulkStoreId, setBulkStoreId] = useState("");
  const [bulkAssigningStore, setBulkAssigningStore] = useState(false);
  const [bulkManagerCode, setBulkManagerCode] = useState("");
  const [bulkAssigningManager, setBulkAssigningManager] = useState(false);
  const [selectedRowKeys, setSelectedRowKeys] = useState<Set<string>>(new Set());
  const [bulkDeleting, setBulkDeleting] = useState(false);
  const [selected, setSelected] = useState<CustomerTableRow | null>(null);
  const [customerRows, setCustomerRows] = useState<Customer[]>([]);
  const [createOpen, setCreateOpen] = useState(false);
  const [form, setForm] = useState(emptyForm);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingRowCompanyId, setEditingRowCompanyId] = useState<string>("");
  const [editingOriginalCompanyIds, setEditingOriginalCompanyIds] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [createError, setCreateError] = useState("");
  const [createMessage, setCreateMessage] = useState("");

  // Upload Excel Modal state
  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadDistId, setUploadDistId] = useState<string>("");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);

  const [storeOptions, setStoreOptions] = useState<
    Array<{ id: string; distributorId: number | null; code: string; name: string; route: string }>
  >([]);
  const [companyOptions, setCompanyOptions] = useState<CompanyOption[]>([]);
  const [managerOptions, setManagerOptions] = useState<Array<{ code: string; name: string }>>([]);

  // Đọc ?company_id= hoặc ?store_id= nếu người dùng bấm từ trang Công ty / Cửa hàng sang
  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const cid = params.get("company_id");
    if (cid) setCompanyFilter(cid);
    const sid = params.get("store_id");
    if (sid) setStoreFilter(sid);
  }, []);

  const loadCustomersAndCompanies = useCallback(() => {
    const params = new URLSearchParams({ limit: "5000" });
    if (effectiveDistributorId !== null) {
      params.set("distributor_id", String(effectiveDistributorId));
    }
    const qs = params.toString();

    apiFetch(`${API_URL}/customers/?${qs}`)
      .then(async (response) => {
        if (!response.ok) throw new Error("Không thể tải danh sách khách hàng.");
        return response.json() as Promise<Array<Record<string, unknown>>>;
      })
      .then((rows) => setCustomerRows(rows.map(mapApiCustomer)))
      .catch((error: unknown) =>
        setCreateError(error instanceof Error ? error.message : "Không thể tải khách hàng."),
      );

    apiFetch(`${API_URL}/companies/?${qs}`)
      .then((r) => (r.ok ? r.json() : []))
      .then((rows: Array<Record<string, unknown>>) => {
        const mapped: CompanyOption[] = rows.map((row) => ({
          id: String(row.id),
          distributorId: row.distributor_id != null ? Number(row.distributor_id) : null,
          code: String(row.code ?? ""),
          name: String(row.name ?? ""),
        }));
        setCompanyOptions(mapped);
        // Nếu companyFilter hiện tại không còn thuộc NPP đang chọn thì reset
        setCompanyFilter((prev) =>
          prev === "ALL" || prev === "UNASSIGNED" || mapped.some((c) => c.id === prev) ? prev : "ALL",
        );
      });

    apiFetch(`${API_URL}/stores/?${qs}`)
      .then((r) => (r.ok ? r.json() : []))
      .then((rows: Array<Record<string, unknown>>) => {
        const mapped = rows.map((row) => ({
          id: String(row.id),
          distributorId: row.distributor_id != null ? Number(row.distributor_id) : null,
          code: String(row.code ?? ""),
          name: String(row.name ?? ""),
          route: String(row.route ?? ""),
        }));
        setStoreOptions(mapped);
        setStoreFilter((prev) =>
          prev === "ALL" || prev === "UNASSIGNED" || mapped.some((s) => s.id === prev) ? prev : "ALL",
        );
      });
  }, [effectiveDistributorId]);

  useEffect(() => {
    loadCustomersAndCompanies();
  }, [loadCustomersAndCompanies]);

  useEffect(() => {
    const params = new URLSearchParams({ limit: "5000" });
    if (effectiveDistributorId !== null) {
      params.set("distributor_id", String(effectiveDistributorId));
    }
    apiFetch(`${API_URL}/employees/?${params.toString()}`)
      .then(async (response) => {
        if (!response.ok) throw new Error("Không thể tải danh sách nhân viên.");
        return response.json() as Promise<Array<Record<string, unknown>>>;
      })
      .then((rows) => {
        const mapped = rows
          .filter((row) => String(row.status ?? "active").trim().toLowerCase() === "active" && String(row.code ?? "").trim() !== "")
          .map((row) => ({
            code: String(row.code).trim(),
            name: String(row.name ?? "").trim(),
          }))
          .sort((a, b) => a.code.localeCompare(b.code));
        setManagerOptions(mapped);
      })
      .catch((error: unknown) =>
        setCreateError(error instanceof Error ? error.message : "Không thể tải danh sách nhân viên."),
      );
  }, [effectiveDistributorId]);

  function openUploadModal() {
    setUploadError("");
    setUploadFile(null);
    setUploadDistId(effectiveDistributorId !== null ? String(effectiveDistributorId) : "");
    setUploadOpen(true);
  }

  async function submitUploadCustomers() {
    setUploadError("");
    const targetDistId = effectiveDistributorId !== null
      ? effectiveDistributorId
      : uploadDistId
        ? Number(uploadDistId)
        : null;
    if (!uploadFile) {
      setUploadError("Vui lòng chọn file Excel (.xlsx hoặc .xlsm).");
      return;
    }
    setUploading(true);
    try {
      const body = new FormData();
      body.append("file", uploadFile);
      const qs = targetDistId !== null ? `?distributor_id=${targetDistId}` : "";
      const response = await apiFetch(
        `${API_URL}/customers/upload${qs}`,
        { method: "POST", body },
      );
      const result = (await response.json()) as {
        imported?: number;
        created?: number;
        updated?: number;
        detail?: string;
      };
      if (!response.ok) throw new Error(result.detail ?? "Không thể tải danh sách khách hàng.");
      const distLabel = targetDistId
        ? distributors.find((d) => d.id === targetDistId)?.name || `NPP #${targetDistId}`
        : "theo cột Nhà phân phối trong Excel";
      const createdCount = result.created ?? result.imported ?? 0;
      const updatedCount = result.updated ?? 0;
      setCreateMessage(
        `Đã xử lý file Excel vào ${distLabel}: thêm mới ${createdCount} khách hàng, cập nhật ${updatedCount} khách hàng.`,
      );
      setUploadOpen(false);
      loadCustomersAndCompanies();
    } catch (e) {
      setUploadError(e instanceof Error ? e.message : "Không thể tải file Excel.");
    } finally {
      setUploading(false);
    }
  }

  // Danh sách công ty quản lý lọc theo NPP đang chọn trên form Thêm/Sửa (chống gắn chéo Tenant)
  const formCompanyOptions = useMemo(() => {
    const formDistId = isSuperAdmin
      ? (form.distributor_id ? Number(form.distributor_id) : null)
      : effectiveDistributorId;
    if (!formDistId) return companyOptions;
    return companyOptions.filter(
      (c) => c.distributorId === null || c.distributorId === formDistId,
    );
  }, [companyOptions, form.distributor_id, isSuperAdmin, effectiveDistributorId]);

  async function createCustomer() {
    setCreateError("");
    setCreateMessage("");
    const targetDistId = isSuperAdmin
      ? (form.distributor_id ? Number(form.distributor_id) : null)
      : effectiveDistributorId;
    if (!targetDistId) {
      setCreateError("Vui lòng chọn Nhà phân phối sở hữu mã khách hàng này.");
      return;
    }
    setSaving(true);
    try {
      let nextCompanyIdsStr: string[];
      if (editingId) {
        // Khi sửa 1 dòng: chỉ cập nhật công ty quản lý của dòng đang chọn, giữ nguyên các dòng công ty khác của KH
        if (editingRowCompanyId) {
          nextCompanyIdsStr = editingOriginalCompanyIds
            .map((cid) => (cid === editingRowCompanyId ? form.company_id : cid))
            .filter(Boolean);
        } else {
          nextCompanyIdsStr = form.company_id
            ? [...editingOriginalCompanyIds, form.company_id]
            : [...editingOriginalCompanyIds];
        }
        nextCompanyIdsStr = Array.from(new Set(nextCompanyIdsStr));
      } else {
        nextCompanyIdsStr = Array.from(new Set(form.company_ids.filter(Boolean)));
      }
      const companyIdsNum = nextCompanyIdsStr.map((id) => Number(id)).filter((n) => Number.isFinite(n));
      const response = await apiFetch(`${API_URL}/customers/${editingId ? editingId : ""}`, {
        method: editingId ? "PATCH" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...form,
          address: form.address.trim() || null,
          distributor_id: targetDistId,
          store_id: form.store_id ? Number(form.store_id) : null,
          store_route: form.store_id ? form.store_route : null,
          company_id: companyIdsNum[0] ?? null,
          company_ids: companyIdsNum,
          manager_name: managerOptions.find((employee) => employee.code === form.manager_code)?.name ?? null,
        }),
      });
      const result = (await response.json()) as Record<string, unknown> & { detail?: string };
      if (!response.ok) throw new Error(result.detail ?? "Không thể tạo khách hàng.");
      const mapped = mapApiCustomer(result);
      setCustomerRows((current) => {
        const next = editingId
          ? current.map((item) => (item.id === editingId ? { ...item, ...mapped } : item))
          : [mapped, ...current];
        if (mapped.storeId) {
          return next.map((item) =>
            item.storeId === mapped.storeId ? { ...item, storeRoute: mapped.storeRoute } : item,
          );
        }
        return next;
      });
      if (mapped.storeId) {
        setStoreOptions((prev) =>
          prev.map((s) => (s.id === mapped.storeId ? { ...s, route: mapped.storeRoute ?? "" } : s)),
        );
      }
      setCreateMessage(
        editingId ? "Đã cập nhật khách hàng." : "Đã tạo khách hàng thành công trong PostgreSQL.",
      );
      setCreateOpen(false);
      setEditingId(null);
    } catch (e) {
      setCreateError(e instanceof Error ? e.message : "Không thể tạo khách hàng.");
    } finally {
      setSaving(false);
    }
  }

  function openCreate() {
    setEditingId(null);
    setEditingRowCompanyId("");
    setEditingOriginalCompanyIds([]);
    const defaultCompId = companyFilter !== "ALL" && companyFilter !== "UNASSIGNED" ? companyFilter : "";
    setForm({
      ...emptyForm,
      distributor_id: effectiveDistributorId !== null ? String(effectiveDistributorId) : "",
      company_id: defaultCompId,
      company_ids: defaultCompId ? [defaultCompId] : [],
    });
    setCreateError("");
    setCreateOpen(true);
  }

  function openEdit(row: CustomerTableRow) {
    setEditingId(row.id);
    const existingCompanyIds =
      row.companyIds && row.companyIds.length > 0
        ? row.companyIds
        : row.companyId
          ? [row.companyId]
          : [];
    setEditingRowCompanyId(row.rowCompanyId);
    setEditingOriginalCompanyIds(existingCompanyIds);
    setForm({
      distributor_id:
        row.distributorId ||
        (effectiveDistributorId !== null ? String(effectiveDistributorId) : ""),
      code: row.code,
      name: row.name,
      address: row.address ?? "",
      type:
        row.type === "Cửa hàng"
          ? "RETAIL"
          : row.type === "Đại lý"
            ? "WHOLESALE"
            : row.type === "Nhà phân phối"
              ? "DISTRIBUTOR"
              : "HORECA",
      tier: row.tier,
      email: row.email,
      citizen_id: row.citizenId ?? "",
      tax_code: row.taxCode ?? "",
      status: row.status,
      store_id: row.storeId ?? "",
      store_route: row.storeRoute ?? "",
      company_id: row.rowCompanyId,
      company_ids: existingCompanyIds,
      manager_code: row.managerCode ?? "",
    });
    setSelected(null);
    setCreateError("");
    setCreateOpen(true);
  }

  async function deleteCustomer(customer: Customer) {
    if (!window.confirm(`Xóa khách hàng ${customer.name}?`)) return;
    const response = await apiFetch(`${API_URL}/customers/${customer.id}`, { method: "DELETE" });
    const result = (await response.json().catch(() => ({}))) as { detail?: string };
    if (!response.ok) throw new Error(result.detail ?? "Không thể xóa khách hàng.");
    setCustomerRows((current) => current.filter((item) => item.id !== customer.id));
    setSelectedRowKeys((prev) => {
      const next = new Set(prev);
      for (const k of prev) {
        if (k.startsWith(`${customer.id}::`)) next.delete(k);
      }
      return next;
    });
    setSelected(null);
    setCreateMessage("Đã xóa khách hàng.");
  }

  const selectedCustomerIds = useMemo(() => {
    const ids = new Set<string>();
    for (const key of selectedRowKeys) {
      const cid = key.split("::")[0];
      if (cid) ids.add(cid);
    }
    return Array.from(ids);
  }, [selectedRowKeys]);

  useEffect(() => {
    setSelectedRowKeys(new Set());
  }, [effectiveDistributorId]);

  async function bulkDeleteCustomers() {
    if (selectedCustomerIds.length === 0) return;
    if (
      !window.confirm(
        `Xóa ${selectedCustomerIds.length} khách hàng đã chọn? (Các khách hàng đã phát sinh đơn hàng sẽ được giữ lại và thông báo chi tiết.)`,
      )
    ) {
      return;
    }
    setBulkDeleting(true);
    setCreateError("");
    setCreateMessage("");
    try {
      const response = await apiFetch(`${API_URL}/customers/bulk-delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          customer_ids: selectedCustomerIds.map((id) => Number(id)),
        }),
      });
      const result = (await response.json().catch(() => ({}))) as {
        deleted?: number;
        deleted_ids?: number[];
        skipped?: Array<{ id: number; code: string; name: string; reason: string }>;
        detail?: string;
      };
      if (!response.ok) {
        throw new Error(result.detail ?? "Không thể xóa hàng loạt khách hàng.");
      }
      const deletedIdSet = new Set((result.deleted_ids ?? []).map(String));
      if (deletedIdSet.size > 0) {
        setCustomerRows((current) => current.filter((item) => !deletedIdSet.has(item.id)));
        if (selected && deletedIdSet.has(selected.id)) {
          setSelected(null);
        }
      }
      setSelectedRowKeys(new Set());
      const deletedCount = result.deleted ?? deletedIdSet.size;
      const skippedList = result.skipped ?? [];
      if (skippedList.length > 0) {
        const preview = skippedList
          .slice(0, 5)
          .map((s) => `${s.code} (${s.reason})`)
          .join(", ");
        const more = skippedList.length > 5 ? ` và ${skippedList.length - 5} KH khác` : "";
        if (deletedCount > 0) {
          setCreateMessage(`Đã xóa ${deletedCount} khách hàng.`);
        }
        setCreateError(`Bỏ qua ${skippedList.length} khách hàng không thể xóa: ${preview}${more}.`);
      } else {
        setCreateMessage(`Đã xóa thành công ${deletedCount} khách hàng.`);
      }
    } catch (error) {
      setCreateError(error instanceof Error ? error.message : "Lỗi khi xóa hàng loạt khách hàng.");
    } finally {
      setBulkDeleting(false);
    }
  }

  // Nếu 1 khách hàng có N công ty quản lý thì tách thành N dòng riêng biệt trên bảng & khi xuất Excel
  const expandedRows = useMemo<CustomerTableRow[]>(() => {
    const out: CustomerTableRow[] = [];
    for (const c of customerRows) {
      const comps = c.companies && c.companies.length > 0 ? c.companies : [];
      if (comps.length > 0) {
        for (const comp of comps) {
          out.push({
            ...c,
            rowKey: `${c.id}::${comp.id}`,
            rowCompanyId: comp.id,
            rowCompanyCode: comp.code,
            rowCompanyName: comp.name,
            companyId: comp.id,
            companyCode: comp.code,
            companyName: comp.name,
          });
        }
      } else {
        out.push({
          ...c,
          rowKey: `${c.id}::none`,
          rowCompanyId: "",
          rowCompanyCode: "",
          rowCompanyName: "",
          companyId: "",
          companyCode: "",
          companyName: "",
        });
      }
    }
    return out;
  }, [customerRows]);

  const getCustomerManagerKey = useCallback((c: Pick<Customer, "managerCode" | "managerName">): string => {
    const code = (c.managerCode || "").trim().toUpperCase();
    if (code) return code;
    const name = (c.managerName || "").trim().toLowerCase();
    return name ? `NAME:${name}` : "";
  }, []);

  const managerFilterOptions = useMemo(() => {
    const map = new Map<string, { value: string; label: string; count: number }>();
    for (const m of managerOptions) {
      const key = m.code.trim().toUpperCase();
      if (!key) continue;
      map.set(key, {
        value: key,
        label: m.name ? `${m.code} · ${m.name}` : m.code,
        count: 0,
      });
    }
    for (const c of customerRows) {
      const key = getCustomerManagerKey(c);
      if (!key) continue;
      const existing = map.get(key);
      if (existing) {
        existing.count += 1;
        if (!existing.label.includes("·") && (c.managerName || "").trim()) {
          existing.label = `${(c.managerCode || key).trim()} · ${(c.managerName || "").trim()}`;
        }
      } else {
        const code = (c.managerCode || "").trim();
        const name = (c.managerName || "").trim();
        map.set(key, {
          value: key,
          label: code && name ? `${code} · ${name}` : code || name,
          count: 1,
        });
      }
    }
    return Array.from(map.values()).sort(
      (a, b) => b.count - a.count || a.label.localeCompare(b.label, "vi"),
    );
  }, [managerOptions, customerRows, getCustomerManagerKey]);

  const { unassignedManagerCount, unassignedStoreCount, unassignedBothCount } = useMemo(() => {
    let noMgr = 0;
    let noStore = 0;
    let noBoth = 0;
    for (const c of customerRows) {
      const missingMgr = !getCustomerManagerKey(c);
      const missingStore = !c.storeId;
      if (missingMgr) noMgr += 1;
      if (missingStore) noStore += 1;
      if (missingMgr && missingStore) noBoth += 1;
    }
    return {
      unassignedManagerCount: noMgr,
      unassignedStoreCount: noStore,
      unassignedBothCount: noBoth,
    };
  }, [customerRows, getCustomerManagerKey]);

  const filtered = useMemo(
    () =>
      expandedRows.filter((row) => {
        if (typeFilter !== "Tất cả" && row.type !== typeFilter) return false;
        if (statusFilter !== "Tất cả" && row.status !== statusFilter) return false;
        if (companyFilter === "UNASSIGNED") {
          if (row.rowCompanyId) return false;
        } else if (companyFilter !== "ALL" && row.rowCompanyId !== companyFilter) {
          return false;
        }
        if (storeFilter === "UNASSIGNED") {
          if (row.storeId) return false;
        } else if (storeFilter !== "ALL" && row.storeId !== storeFilter) {
          return false;
        }
        if (managerFilter === "UNASSIGNED") {
          if (getCustomerManagerKey(row)) return false;
        } else if (managerFilter !== "ALL") {
          if (getCustomerManagerKey(row) !== managerFilter) {
            return false;
          }
        }
        return true;
      }),
    [expandedRows, typeFilter, statusFilter, companyFilter, storeFilter, managerFilter, getCustomerManagerKey],
  );

  // Thống kê KPI tính theo khách hàng duy nhất (tránh cộng đúp công nợ khi 1 KH có nhiều công ty quản lý)
  const uniqueFilteredCustomers = useMemo(() => {
    const seen = new Set<string>();
    const list: CustomerTableRow[] = [];
    for (const row of filtered) {
      if (!seen.has(row.id)) {
        seen.add(row.id);
        list.push(row);
      }
    }
    return list;
  }, [filtered]);

  const activeCount = uniqueFilteredCustomers.filter((c) => c.status === "active").length;
  const debtCount = uniqueFilteredCustomers.filter((c) => c.debitBalance > 0).length;
  const totalDebt = uniqueFilteredCustomers.reduce((s, c) => s + c.debitBalance, 0);

  function exportCustomers() {
    downloadExcel(
      filtered.map((customer) => ({
        "Mã NPP": customer.distributorCode ?? "",
        "Tên NPP": customer.distributorName ?? "",
        "Mã KH": customer.code,
        "Tên khách hàng": customer.name,
        "Địa chỉ": [customer.address, customer.district].filter(Boolean).join(", "),
        "Mã NVQL": customer.managerCode ?? "",
        "Tên NVQL": customer.managerName ?? "",
        "Loại": customer.type,
        "Hạng": customer.tier,
        "CCCD": customer.citizenId ?? "",
        "Mã số thuế": customer.taxCode ?? "",
        "Cửa hàng": customer.storeName,
        "Mã cửa hàng": customer.storeCode,
        "Tuyến": customer.storeRoute ?? "",
        "Công ty quản lý": customer.companyName,
        "Mã công ty": customer.companyCode,
        "Công nợ": customer.debitBalance,
        "Trạng thái": customer.status === "active" ? "Hoạt động" : "Ngưng giao",
      })),
      `khach-hang-${new Date().toISOString().slice(0, 10)}`,
      "Khách hàng",
    );
  }

  const columns = useMemo<Column<CustomerTableRow>[]>(() => {
    const cols: Column<CustomerTableRow>[] = [];
    if (isAllDistributorsMode) {
      cols.push({
        key: "distributorCode",
        title: "Nhà phân phối",
        sortable: true,
        render: (_, row) =>
          row.distributorCode ? (
            <div className="min-w-0">
              <span className="inline-flex items-center rounded bg-sky-50 border border-sky-200 px-1.5 py-0.5 text-[10px] font-mono font-bold text-sky-800">
                {row.distributorCode}
              </span>
              <p className="text-[11px] text-slate-500 truncate max-w-[150px]">{row.distributorName}</p>
            </div>
          ) : (
            <Badge variant="warning">Chưa gán NPP</Badge>
          ),
      });
    }
    cols.push(
      {
        key: "code",
        title: "Mã KH",
        sortable: true,
        render: (value) => {
          const code = String(value ?? "");
          return (
            <span className="font-mono whitespace-nowrap" title={code}>
              {formatCustomerCode(code)}
            </span>
          );
        },
      },
      {
        key: "name",
        title: "Tên khách hàng",
        sortable: true,
        render: (_, row) => (
          <p className="min-w-[190px] max-w-[260px] font-medium text-gray-900 line-clamp-2" title={row.name}>
            {row.name}
          </p>
        ),
      },
      {
        key: "address",
        title: "Địa chỉ",
        sortable: true,
        render: (_, row) => {
          const fullAddress = [row.address, row.district].filter(Boolean).join(", ");
          return fullAddress ? (
            <span
              className="block min-w-[220px] max-w-[300px] text-xs text-gray-700 line-clamp-2"
              title={fullAddress}
            >
              {fullAddress}
            </span>
          ) : (
            <span className="text-gray-400">—</span>
          );
        },
      },
      {
        key: "managerCode",
        title: "Mã NVQL",
        sortable: true,
        render: (val) =>
          val ? (
            <span className="font-mono text-xs font-semibold text-gray-700 whitespace-nowrap">{String(val)}</span>
          ) : (
            <span className="text-gray-400">—</span>
          ),
      },
      {
        key: "managerName",
        title: "Tên NVQL",
        sortable: true,
        render: (val) =>
          val ? (
            <span className="font-medium text-gray-800 whitespace-nowrap">{String(val)}</span>
          ) : (
            <span className="text-gray-400">—</span>
          ),
      },
      {
        key: "citizenId",
        title: "CCCD",
        sortable: true,
        render: (val) =>
          val ? <span className="font-mono whitespace-nowrap">{String(val)}</span> : <span className="text-gray-400">—</span>,
      },
      {
        key: "taxCode",
        title: "Mã số thuế",
        sortable: true,
        render: (val) =>
          val ? <span className="font-mono whitespace-nowrap">{String(val)}</span> : <span className="text-gray-400">—</span>,
      },
      {
        key: "storeName",
        title: "Cửa hàng",
        sortable: true,
        render: (_, row) =>
          row.storeCode ? (
            <div className="whitespace-nowrap">
              <p className="text-gray-800 font-medium">{row.storeName}</p>
              <p className="text-xs text-gray-400">{row.storeCode}</p>
            </div>
          ) : (
            <Badge variant="default">Chưa gán</Badge>
          ),
      },
      {
        key: "storeRoute",
        title: "Tuyến",
        sortable: true,
        render: (val) =>
          val ? <Badge variant="info">{String(val)}</Badge> : <span className="text-gray-400">—</span>,
      },
      {
        key: "companyName",
        title: "Công ty quản lý",
        sortable: true,
        render: (_, row) =>
          row.rowCompanyName ? (
            <Badge variant="info">{row.rowCompanyName}</Badge>
          ) : (
            <Badge variant="default">Chưa gán</Badge>
          ),
      },
      {
        key: "debitBalance",
        title: "Công nợ",
        sortable: true,
        align: "right",
        render: (val) => (
          <span className={cn((val as number) > 0 ? "text-red-600 font-semibold" : "text-gray-400")}>
            {formatVND(val as number)}
          </span>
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
  }, [isAllDistributorsMode]);

  const activeUploadDistributor = distributors.find(
    (d) => d.id === (effectiveDistributorId ?? (uploadDistId ? Number(uploadDistId) : null)),
  );

  return (
    <div className="space-y-6">
      <PageHeader
        className="flex-wrap gap-3"
        title="Khách hàng & Đại lý"
        subtitle={
          effectiveDistributor
            ? `Danh sách mã khách hàng thuộc NPP [${effectiveDistributor.code}] ${effectiveDistributor.name}`
            : "Quản lý danh sách mã khách hàng phân tách theo Nhà phân phối và Công ty quản lý"
        }
        actions={
          <div className="flex flex-wrap justify-end gap-2">
            <AuthenticatedDownloadLink
              href={`${API_URL}/customers/template`}
              className="flex items-center gap-2 border border-gray-200 bg-white text-gray-700 px-3 py-2 rounded-lg text-sm font-medium hover:bg-gray-50"
            >
              <Download size={16} />Tải mẫu Excel
            </AuthenticatedDownloadLink>
            <button
              onClick={openUploadModal}
              className="flex items-center gap-2 border border-gray-200 bg-white text-gray-700 px-3 py-2 rounded-lg text-sm font-medium hover:bg-gray-50"
            >
              <Upload size={16} />Upload Excel
            </button>
            <button
              onClick={exportCustomers}
              disabled={filtered.length === 0}
              className="flex items-center gap-2 border border-gray-200 bg-white text-gray-700 px-3 py-2 rounded-lg text-sm font-medium hover:bg-gray-50 disabled:opacity-50"
            >
              <Download size={16} />Tải Excel
            </button>
            {canCreateCustomer && (
            <button
              onClick={openCreate}
              className="flex items-center gap-2 bg-sky-600 hover:bg-sky-700 text-white px-4 py-2 rounded-lg text-sm font-medium transition-colors"
            >
              <Plus size={16} />
              Thêm khách hàng
            </button>
            )}
          </div>
        }
      />

      {createError && (
        <div className="bg-red-50 border border-red-200 text-red-700 rounded-lg px-4 py-3 text-sm">
          {createError}
        </div>
      )}
      {createMessage && (
        <div className="bg-emerald-50 border border-emerald-200 text-emerald-700 rounded-lg px-4 py-3 text-sm">
          {createMessage}
        </div>
      )}

      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-4">
        <StatCard label="Tổng khách hàng" value={uniqueFilteredCustomers.length} icon={<Users size={20} />} color="bg-sky-50 text-sky-600" />
        <StatCard label="Đang hoạt động" value={activeCount} icon={<CheckCircle2 size={20} />} color="bg-emerald-50 text-emerald-600" />
        <button
          type="button"
          onClick={() =>
            setManagerFilter((prev) => (prev === "UNASSIGNED" ? "ALL" : "UNASSIGNED"))
          }
          className={cn(
            "text-left rounded-xl transition-all",
            managerFilter === "UNASSIGNED" ? "ring-2 ring-amber-500 ring-offset-1" : "hover:opacity-95",
          )}
          title="Bấm để lọc khách hàng chưa gán nhân viên quản lý"
        >
          <StatCard
            label="Chưa gán NVQL"
            value={unassignedManagerCount}
            sub={unassignedBothCount > 0 ? `${unassignedBothCount} thiếu cả CH` : "Bấm để lọc"}
            icon={<UserX size={20} />}
            color="bg-amber-50 text-amber-600"
          />
        </button>
        <button
          type="button"
          onClick={() =>
            setStoreFilter((prev) => (prev === "UNASSIGNED" ? "ALL" : "UNASSIGNED"))
          }
          className={cn(
            "text-left rounded-xl transition-all",
            storeFilter === "UNASSIGNED" ? "ring-2 ring-indigo-500 ring-offset-1" : "hover:opacity-95",
          )}
          title="Bấm để lọc khách hàng chưa gắn cửa hàng"
        >
          <StatCard
            label="Chưa gắn cửa hàng"
            value={unassignedStoreCount}
            sub={unassignedBothCount > 0 ? `${unassignedBothCount} thiếu cả NVQL` : "Bấm để lọc"}
            icon={<StoreIcon size={20} />}
            color="bg-indigo-50 text-indigo-600"
          />
        </button>
        <StatCard label="Khách đang nợ" value={debtCount} icon={<AlertTriangle size={20} />} color="bg-orange-50 text-orange-600" />
        <StatCard label="Tổng công nợ" value={formatVND(totalDebt)} icon={<Wallet size={20} />} color="bg-rose-50 text-rose-600" />
      </div>

      <DataTable
        data={filtered}
        columns={columns}
        compact
        selectable
        selectAllAcrossPages
        selectedKeys={selectedRowKeys}
        onSelectedKeysChange={setSelectedRowKeys}
        getRowKey={(row) => row.rowKey}
        searchKeys={[
          "code",
          "name",
          "address",
          "taxCode",
          "citizenId",
          "managerCode",
          "managerName",
          "district",
          "storeCode",
          "storeName",
          "storeRoute",
          "companyName",
          "distributorCode",
          "distributorName",
        ]}
        multiValueSearchKeys={["code"]}
        searchPlaceholder="Tìm KH, địa chỉ, NVQL... (nhiều mã KH: 001,002)"
        toolbarBelowSearch
        onRowClick={(row) => setSelected(row)}
        emptyMessage="Không có khách hàng phù hợp trong phạm vi Nhà phân phối này"
        toolbar={
          <div className="grid w-full min-w-0 grid-cols-1 gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <select
                value={managerFilter}
                onChange={(e) => setManagerFilter(e.target.value)}
                aria-label="Lọc theo nhân viên quản lý"
                className="max-w-[230px] rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 focus:outline-none focus:ring-2 focus:ring-sky-500 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
              >
                <option value="ALL">Tất cả NV quản lý ({managerFilterOptions.length})</option>
                <option value="UNASSIGNED">Chưa gán NV quản lý ({unassignedManagerCount})</option>
                {managerFilterOptions.map((m) => (
                  <option key={m.value} value={m.value}>
                    {m.label} ({m.count})
                  </option>
                ))}
              </select>
              <select
                value={storeFilter}
                onChange={(e) => setStoreFilter(e.target.value)}
                aria-label="Lọc theo cửa hàng"
                className="max-w-[230px] rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 focus:outline-none focus:ring-2 focus:ring-sky-500 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
              >
                <option value="ALL">Tất cả cửa hàng ({storeOptions.length})</option>
                <option value="UNASSIGNED">Chưa gắn cửa hàng ({unassignedStoreCount})</option>
                {storeOptions.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.code} · {s.name}
                  </option>
                ))}
              </select>
              <select
                value={companyFilter}
                onChange={(e) => setCompanyFilter(e.target.value)}
                aria-label="Lọc theo công ty quản lý"
                className="max-w-[230px] rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 focus:outline-none focus:ring-2 focus:ring-sky-500 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
              >
                <option value="ALL">Tất cả công ty quản lý ({companyOptions.length})</option>
                <option value="UNASSIGNED">Chưa gán công ty quản lý</option>
                {companyOptions.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.code} · {c.name}
                  </option>
                ))}
              </select>
              <select
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value)}
                aria-label="Lọc theo loại khách hàng"
                className="rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 focus:outline-none focus:ring-2 focus:ring-sky-500 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
              >
                <option value="Tất cả">Tất cả loại</option>
                {customerTypes.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
              <select
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
                aria-label="Lọc theo trạng thái"
                className="rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 focus:outline-none focus:ring-2 focus:ring-sky-500 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-100"
              >
                <option value="Tất cả">Tất cả trạng thái</option>
                <option value="active">Hoạt động</option>
                <option value="inactive">Ngưng giao</option>
              </select>
              {(managerFilter !== "ALL" ||
                storeFilter !== "ALL" ||
                companyFilter !== "ALL" ||
                typeFilter !== "Tất cả" ||
                statusFilter !== "Tất cả") && (
                <button
                  type="button"
                  onClick={() => {
                    setManagerFilter("ALL");
                    setStoreFilter("ALL");
                    setCompanyFilter("ALL");
                    setTypeFilter("Tất cả");
                    setStatusFilter("Tất cả");
                  }}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-100 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-200"
                >
                  <X size={12} />
                  Xóa lọc
                </button>
              )}
            </div>

            {selectedCustomerIds.length > 0 && (
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-2 dark:border-slate-700">
                <span className="text-[11px] text-slate-600 dark:text-slate-300">
                  Đã chọn {selectedCustomerIds.length} khách hàng
                </span>
                <div className="flex flex-wrap items-center gap-1">
                  <button
                    type="button"
                    disabled={bulkDeleting}
                    onClick={() => void bulkDeleteCustomers()}
                    className="inline-flex items-center gap-1.5 rounded bg-red-600 px-2.5 py-1 text-xs font-semibold text-white transition-colors hover:bg-red-700 disabled:bg-slate-400 dark:disabled:bg-slate-600"
                  >
                    {bulkDeleting ? <Loader2 size={13} className="animate-spin" /> : <Trash2 size={13} />}
                    {bulkDeleting ? "Đang xóa..." : `Xóa đã chọn (${selectedCustomerIds.length} KH)`}
                  </button>
                  <button
                    type="button"
                    disabled={bulkDeleting}
                    onClick={() => setSelectedRowKeys(new Set())}
                    className="rounded px-1.5 py-1 text-[11px] font-medium text-red-700 hover:bg-red-100 dark:text-red-300 dark:hover:bg-red-950/50"
                  >
                    Bỏ chọn
                  </button>
                </div>
              </div>
            )}

            {filtered.length > 0 && (
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex min-w-0 flex-wrap items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 p-1 dark:border-slate-700 dark:bg-slate-800">
                  <select
                    value={bulkStoreId}
                    onChange={(e) => setBulkStoreId(e.target.value)}
                    aria-label="Chọn cửa hàng để ghép hàng loạt"
                    className="max-w-[190px] rounded border border-slate-300 bg-white px-2 py-1 text-xs font-medium text-slate-700 focus:outline-none focus:ring-1 focus:ring-sky-500 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100"
                  >
                    <option value="">Ghép cửa hàng...</option>
                    <option value="__UNLINK__">— Gỡ ghép cửa hàng —</option>
                    {storeOptions.map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.code} · {s.name}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    disabled={!bulkStoreId || selectedCustomerIds.length === 0 || bulkAssigningStore}
                    onClick={async () => {
                      if (!bulkStoreId || selectedCustomerIds.length === 0) return;
                      const targetIds = selectedCustomerIds.map(Number);
                      const isUnlink = bulkStoreId === "__UNLINK__";
                      const st = storeOptions.find((s) => s.id === bulkStoreId);
                      const scopeLabel = `${targetIds.length} khách hàng đã chọn`;
                      const confirmText = isUnlink
                        ? `Gỡ ghép Cửa hàng khỏi ${scopeLabel}?`
                        : `Ghép ${scopeLabel} vào Cửa hàng "${st?.name || bulkStoreId}" (${st?.code || ""})?`;
                      if (!window.confirm(confirmText)) return;
                      setBulkAssigningStore(true);
                      setCreateError("");
                      setCreateMessage("");
                      try {
                        const resp = await apiFetch(`${API_URL}/customers/bulk-assign-store`, {
                          method: "POST",
                          headers: { "Content-Type": "application/json" },
                          body: JSON.stringify({
                            customer_ids: targetIds,
                            store_id: isUnlink ? null : Number(bulkStoreId),
                          }),
                        });
                        const data = (await resp.json().catch(() => ({}))) as {
                          updated?: number;
                          store_name?: string | null;
                          detail?: string;
                        };
                        if (!resp.ok) throw new Error(data.detail || "Không thể ghép cửa hàng hàng loạt.");
                        setCreateMessage(
                          isUnlink
                            ? `Đã gỡ ghép cửa hàng cho ${data.updated ?? targetIds.length} khách hàng.`
                            : `Đã ghép ${data.updated ?? targetIds.length} khách hàng vào cửa hàng "${data.store_name || st?.name || ""}".`,
                        );
                        setBulkStoreId("");
                        setSelectedRowKeys(new Set());
                        loadCustomersAndCompanies();
                      } catch (e) {
                        setCreateError(e instanceof Error ? e.message : "Lỗi khi ghép cửa hàng hàng loạt.");
                      } finally {
                        setBulkAssigningStore(false);
                      }
                    }}
                    className="rounded bg-sky-600 px-2.5 py-1 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300 disabled:text-slate-500 dark:disabled:bg-slate-700 dark:disabled:text-slate-400"
                  >
                    {bulkAssigningStore
                      ? "Đang ghép..."
                      : `Ghép đã chọn (${selectedCustomerIds.length} KH)`}
                  </button>
                </div>

              {companyOptions.length > 0 && (
                <div className="flex min-w-0 flex-wrap items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 p-1 dark:border-slate-700 dark:bg-slate-800">
                  <select
                    value={bulkCompanyId}
                    onChange={(e) => setBulkCompanyId(e.target.value)}
                    aria-label="Chọn công ty quản lý để gán hàng loạt"
                    className="max-w-[180px] rounded border border-slate-300 bg-white px-2 py-1 text-xs font-medium text-slate-700 focus:outline-none focus:ring-1 focus:ring-sky-500 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100"
                  >
                    <option value="">Gán nhanh công ty...</option>
                    {companyOptions.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.code} · {c.name}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    disabled={!bulkCompanyId || selectedCustomerIds.length === 0 || bulkAssigning}
                    onClick={async () => {
                      if (!bulkCompanyId || selectedCustomerIds.length === 0) return;
                      const targetIds = selectedCustomerIds.map(Number);
                      const comp = companyOptions.find((c) => c.id === bulkCompanyId);
                      if (
                        !window.confirm(
                          `Thêm Công ty quản lý "${comp?.name || bulkCompanyId}" cho ${targetIds.length} khách hàng đã chọn? (Giữ nguyên các công ty đã gán trước đó)`,
                        )
                      ) {
                        return;
                      }
                      setBulkAssigning(true);
                      setCreateError("");
                      setCreateMessage("");
                      try {
                        const resp = await apiFetch(`${API_URL}/customers/bulk-assign-company`, {
                          method: "POST",
                          headers: { "Content-Type": "application/json" },
                          body: JSON.stringify({
                            customer_ids: targetIds,
                            company_id: Number(bulkCompanyId),
                            mode: "add",
                          }),
                        });
                        const data = (await resp.json().catch(() => ({}))) as { updated?: number; detail?: string };
                        if (!resp.ok) throw new Error(data.detail || "Không thể gán công ty hàng loạt.");
                        setCreateMessage(
                          `Đã gán công ty quản lý cho ${data.updated ?? targetIds.length} khách hàng.`,
                        );
                        setBulkCompanyId("");
                        setSelectedRowKeys(new Set());
                        loadCustomersAndCompanies();
                      } catch (e) {
                        setCreateError(e instanceof Error ? e.message : "Lỗi khi gán công ty hàng loạt.");
                      } finally {
                        setBulkAssigning(false);
                      }
                    }}
                    className="rounded bg-sky-600 px-2.5 py-1 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300 disabled:text-slate-500 dark:disabled:bg-slate-700 dark:disabled:text-slate-400"
                  >
                    {bulkAssigning
                      ? "Đang gán..."
                      : `Gán đã chọn (${selectedCustomerIds.length} KH)`}
                  </button>
                </div>
              )}

              {managerOptions.length > 0 && (
                <div className="flex min-w-0 flex-wrap items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 p-1 dark:border-slate-700 dark:bg-slate-800">
                  <select
                    value={bulkManagerCode}
                    onChange={(e) => setBulkManagerCode(e.target.value)}
                    aria-label="Chọn NVQL để gán hàng loạt"
                    className="max-w-[200px] rounded border border-slate-300 bg-white px-2 py-1 text-xs font-medium text-slate-700 focus:outline-none focus:ring-1 focus:ring-sky-500 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100"
                  >
                    <option value="">Gán nhanh NVQL...</option>
                    <option value="__UNASSIGN__">— Bỏ gán NVQL —</option>
                    {managerOptions.map((employee) => (
                      <option key={employee.code} value={employee.code}>
                        {employee.code} · {employee.name}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    disabled={!bulkManagerCode || selectedCustomerIds.length === 0 || bulkAssigningManager}
                    onClick={async () => {
                      if (!bulkManagerCode || selectedCustomerIds.length === 0) return;
                      const targetIds = selectedCustomerIds.map(Number);
                      const isUnassign = bulkManagerCode === "__UNASSIGN__";
                      const manager = managerOptions.find((employee) => employee.code === bulkManagerCode);
                      const action = isUnassign
                        ? `Bỏ gán NVQL cho ${targetIds.length} khách hàng đã chọn?`
                        : `Gán NVQL "${manager?.name || bulkManagerCode}" cho ${targetIds.length} khách hàng đã chọn?`;
                      if (!window.confirm(action)) return;
                      setBulkAssigningManager(true);
                      setCreateError("");
                      setCreateMessage("");
                      try {
                        const resp = await apiFetch(`${API_URL}/customers/bulk-assign-manager`, {
                          method: "POST",
                          headers: { "Content-Type": "application/json" },
                          body: JSON.stringify({
                            customer_ids: targetIds,
                            manager_code: isUnassign ? null : bulkManagerCode,
                          }),
                        });
                        const data = (await resp.json().catch(() => ({}))) as {
                          updated?: number;
                          manager_name?: string | null;
                          detail?: string;
                        };
                        if (!resp.ok) throw new Error(data.detail || "Không thể gán NVQL hàng loạt.");
                        setCreateMessage(
                          isUnassign
                            ? `Đã bỏ gán NVQL cho ${data.updated ?? targetIds.length} khách hàng.`
                            : `Đã gán NVQL "${data.manager_name || manager?.name || ""}" cho ${data.updated ?? targetIds.length} khách hàng.`,
                        );
                        setBulkManagerCode("");
                        setSelectedRowKeys(new Set());
                        loadCustomersAndCompanies();
                      } catch (e) {
                        setCreateError(e instanceof Error ? e.message : "Lỗi khi gán NVQL hàng loạt.");
                      } finally {
                        setBulkAssigningManager(false);
                      }
                    }}
                    className="rounded bg-sky-600 px-2.5 py-1 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300 disabled:text-slate-500 dark:disabled:bg-slate-700 dark:disabled:text-slate-400"
                  >
                    {bulkAssigningManager
                      ? "Đang gán..."
                      : `Gán NVQL đã chọn (${selectedCustomerIds.length} KH)`}
                  </button>
                </div>
              )}
            </div>
            )}
          </div>
        }
      />

      {/* Drawer Thêm/Sửa Khách hàng */}
      <Drawer
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        title={editingId ? "Sửa khách hàng" : "Thêm khách hàng"}
        subtitle="Phân loại theo Nhà phân phối & Công ty quản lý"
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void createCustomer();
          }}
          className="p-4 space-y-2.5"
        >
          {createError && (
            <div className="bg-red-50 border border-red-200 text-red-700 rounded px-3 py-2 text-xs">
              {createError}
            </div>
          )}

          <div>
            <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
              Nhà phân phối (Tenant) <span className="text-red-600">*</span>
            </label>
            {isSuperAdmin ? (
              <select
                required
                value={form.distributor_id}
                onChange={(e) =>
                  setForm({
                    ...form,
                    distributor_id: e.target.value,
                    company_id: "",
                    company_ids: [], // Reset Công ty quản lý khi đổi NPP để chống gắn chéo Tenant
                  })
                }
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

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                Mã khách hàng <span className="text-red-600">*</span>
              </label>
              <input
                required
                disabled={Boolean(editingId)}
                placeholder="VD: KH-0001"
                value={form.code}
                onChange={(e) => setForm({ ...form, code: e.target.value })}
                className={inputCls}
              />
            </div>
            <div>
              <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                Loại khách hàng
              </label>
              <select
                value={form.type}
                onChange={(e) => setForm({ ...form, type: e.target.value })}
                className={inputCls}
              >
                <option value="RETAIL">Cửa hàng</option>
                <option value="DISTRIBUTOR">Nhà phân phối</option>
                <option value="WHOLESALE">Đại lý</option>
                <option value="HORECA">HORECA</option>
              </select>
            </div>
          </div>

          <div>
            <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
              Tên khách hàng <span className="text-red-600">*</span>
            </label>
            <input
              required
              placeholder="Tên khách hàng / Tên xuất hóa đơn"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              className={inputCls}
            />
          </div>

          <div>
            <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
              Địa chỉ
            </label>
            <input
              placeholder="Số nhà, đường, phường/xã, quận/huyện, tỉnh/TP"
              value={form.address}
              onChange={(e) => setForm({ ...form, address: e.target.value })}
              className={inputCls}
            />
          </div>

          {editingId ? (
            <div>
              <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                Công ty quản lý / Xuất hóa đơn (dòng đang chọn)
              </label>
              <select
                value={form.company_id}
                onChange={(e) => setForm({ ...form, company_id: e.target.value })}
                className={inputCls}
              >
                <option value="">— Chưa gán / Gỡ công ty của dòng này —</option>
                {formCompanyOptions.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.code} · {c.name}
                  </option>
                ))}
              </select>
            </div>
          ) : (
            <div>
              <div className="flex items-center justify-between mb-0.5">
                <label className="text-[10px] font-semibold text-slate-600 block">
                  Công ty quản lý / Xuất hóa đơn (chọn nhiều, thuộc NPP đang chọn)
                </label>
                {form.company_ids.length > 0 && (
                  <span className="text-[10px] font-semibold text-sky-700">
                    Đã chọn {form.company_ids.length}
                  </span>
                )}
              </div>
              {form.company_ids.length > 0 && (
                <div className="flex flex-wrap gap-1 mb-1.5">
                  {form.company_ids.map((cid) => {
                    const comp = companyOptions.find((c) => c.id === cid);
                    return (
                      <span
                        key={cid}
                        className="inline-flex items-center gap-1 rounded bg-sky-50 border border-sky-200 px-1.5 py-0.5 text-[10px] font-medium text-sky-800"
                      >
                        <span>{comp ? `${comp.code} · ${comp.name}` : `#${cid}`}</span>
                        <button
                          type="button"
                          onClick={() =>
                            setForm((prev) => ({
                              ...prev,
                              company_ids: prev.company_ids.filter((id) => id !== cid),
                            }))
                          }
                          className="text-sky-600 hover:text-red-600"
                          aria-label="Bỏ công ty"
                        >
                          <X size={10} />
                        </button>
                      </span>
                    );
                  })}
                </div>
              )}
              <div className="max-h-36 overflow-y-auto rounded border border-slate-300 bg-white divide-y divide-slate-100">
                {formCompanyOptions.length === 0 ? (
                  <p className="px-2 py-2 text-[11px] text-slate-400">
                    Chưa có công ty quản lý nào thuộc Nhà phân phối này.
                  </p>
                ) : (
                  formCompanyOptions.map((c) => {
                    const checked = form.company_ids.includes(c.id);
                    return (
                      <label
                        key={c.id}
                        className={cn(
                          "flex items-center gap-2 px-2 py-1.5 text-xs cursor-pointer hover:bg-sky-50/60",
                          checked && "bg-sky-50/50",
                        )}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => {
                            const isChecked = e.target.checked;
                            setForm((prev) => ({
                              ...prev,
                              company_ids: isChecked
                                ? [...prev.company_ids, c.id]
                                : prev.company_ids.filter((id) => id !== c.id),
                            }));
                          }}
                          className="rounded border-slate-300 text-sky-600 focus:ring-sky-500"
                        />
                        <span className="font-mono text-[11px] font-semibold text-slate-700">{c.code}</span>
                        <span className="text-slate-700 truncate">{c.name}</span>
                      </label>
                    );
                  })
                )}
              </div>
            </div>
          )}

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                Cửa hàng liên kết
              </label>
              <select
                value={form.store_id}
                onChange={(e) => {
                  const storeId = e.target.value;
                  const matchedStore = storeOptions.find((s) => s.id === storeId);
                  setForm({
                    ...form,
                    store_id: storeId,
                    store_route: matchedStore ? matchedStore.route : "",
                  });
                }}
                className={inputCls}
              >
                <option value="">— Chọn cửa hàng —</option>
                {storeOptions.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.code} · {s.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                Tuyến bán hàng
              </label>
              <input
                disabled={!form.store_id}
                placeholder={form.store_id ? "VD: Tuyến 1..." : "Chọn cửa hàng trước"}
                value={form.store_route}
                onChange={(e) => setForm({ ...form, store_route: e.target.value })}
                className={inputCls}
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">CCCD</label>
              <input
                placeholder="Tùy chọn"
                value={form.citizen_id}
                onChange={(e) => setForm({ ...form, citizen_id: e.target.value })}
                className={inputCls}
              />
            </div>
            <div>
              <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                Mã số thuế
              </label>
              <input
                placeholder="Tùy chọn"
                value={form.tax_code}
                onChange={(e) => setForm({ ...form, tax_code: e.target.value })}
                className={inputCls}
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">NVQL</label>
              <select
                value={form.manager_code}
                onChange={(e) => setForm({ ...form, manager_code: e.target.value })}
                className={inputCls}
              >
                <option value="">— Chọn NVQL —</option>
                {form.manager_code &&
                  !managerOptions.some((employee) => employee.code === form.manager_code) && (
                    <option value={form.manager_code}>{form.manager_code} (Đã nghỉ / Hiện tại)</option>
                  )}
                {managerOptions.map((employee) => (
                  <option key={employee.code} value={employee.code}>
                    {employee.code} · {employee.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">Hạng / Trạng thái</label>
              <div className="grid grid-cols-2 gap-1.5">
                <select
                  value={form.tier}
                  onChange={(e) => setForm({ ...form, tier: e.target.value })}
                  className={inputCls}
                >
                  <option>A</option>
                  <option>B</option>
                  <option>C</option>
                </select>
                <select
                  value={form.status}
                  onChange={(e) => setForm({ ...form, status: e.target.value })}
                  className={inputCls}
                >
                  <option value="active">Hoạt động</option>
                  <option value="inactive">Ngưng</option>
                </select>
              </div>
            </div>
          </div>

          <div>
            <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">Email nhận hóa đơn</label>
            <input
              placeholder="Tùy chọn"
              value={form.email}
              onChange={(e) => setForm({ ...form, email: e.target.value })}
              className={inputCls}
            />
          </div>

          <div className="pt-2 border-t border-slate-200 flex items-center justify-end gap-2">
            <button
              type="button"
              onClick={() => setCreateOpen(false)}
              className="rounded bg-red-700 hover:bg-red-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
            >
              Hủy
            </button>
            <button
              type="submit"
              disabled={saving}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3.5 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
            >
              {saving ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
              {saving ? "Đang lưu..." : editingId ? "Cập nhật khách hàng" : "Lưu khách hàng"}
            </button>
          </div>
        </form>
      </Drawer>

      {/* Modal Upload Excel chuẩn CreateOrderForm (GEMINI.md) */}
      {uploadOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <div className="w-full max-w-lg border border-slate-400 bg-white shadow-lg">
            <div className="bg-[#14263d] px-3 py-2 text-white flex items-center justify-between">
              <div className="flex items-center gap-2">
                <FileSpreadsheet size={17} className="text-red-500" />
                <span className="text-xs font-bold uppercase tracking-wide text-white">
                  Nhập Excel Danh Sách Khách Hàng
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

            <div className="p-3.5 space-y-3">
              {activeUploadDistributor ? (
                <div className="rounded border border-sky-200 bg-sky-50 px-3 py-2 text-xs text-sky-900">
                  Dữ liệu sẽ được nhập vào Nhà phân phối:{" "}
                  <strong className="font-bold">
                    [{activeUploadDistributor.code}] {activeUploadDistributor.name}
                  </strong>
                  {activeUploadDistributor.tax_code && (
                    <span className="ml-1.5 font-mono text-[11px] text-sky-700">
                      (MST: {activeUploadDistributor.tax_code})
                    </span>
                  )}
                </div>
              ) : (
                <div className="rounded border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                  Vui lòng chọn đúng Nhà phân phối trước khi tải file Excel để đảm bảo phân tách dữ liệu.
                </div>
              )}

              {isSuperAdmin && effectiveDistributorId === null && (
                <div>
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Nhà phân phối mặc định (dùng khi cột &ldquo;Nhà phân phối&rdquo; trong Excel để trống)
                  </label>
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
                </div>
              )}

              <div>
                <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                  File Excel (.xlsx, .xlsm) <span className="text-red-600">*</span>
                </label>
                <input
                  ref={fileInput}
                  type="file"
                  accept=".xlsx,.xlsm"
                  onChange={(e) => setUploadFile(e.target.files?.[0] ?? null)}
                  className={inputCls}
                />
              </div>

              <div className="rounded border border-slate-200 bg-slate-50 px-2.5 py-2 text-[11px] text-slate-600 space-y-0.5">
                <p>
                  • <strong>Chưa có Mã KH</strong>: Tự động thêm mới khách hàng.
                </p>
                <p>
                  • <strong>Đã có Mã KH</strong>: Tự động cập nhật thông tin theo file upload; giữ nguyên các công ty quản lý cũ và bổ sung công ty mới nếu có.
                </p>
                <p>
                  • <strong>Nhiều công ty quản lý</strong>: Tách nhiều dòng cùng Mã KH hoặc nhập nhiều mã cách nhau bởi dấu <code className="font-mono">,</code> / <code className="font-mono">;</code>.
                </p>
              </div>

              {uploadError && (
                <div className="rounded border border-red-300 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
                  {uploadError}
                </div>
              )}
            </div>

            <div className="border-t border-slate-300 bg-slate-100 px-3 py-2 flex items-center justify-between gap-3">
              <span className="text-[10px] text-slate-500">
                Hỗ trợ thêm mới, cập nhật & gán nhiều công ty quản lý trong cùng NPP.
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setUploadOpen(false)}
                  className="rounded bg-red-700 hover:bg-red-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
                >
                  Đóng
                </button>
                <button
                  type="button"
                  disabled={uploading || !uploadFile || !(effectiveDistributorId || uploadDistId)}
                  onClick={() => void submitUploadCustomers()}
                  className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
                >
                  {uploading ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
                  {uploading ? "Đang nhập..." : "Xác nhận nhập Excel"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      <Drawer
        open={selected !== null}
        onClose={() => setSelected(null)}
        title="Chi tiết khách hàng"
        subtitle={selected?.name}
      >
        {selected && (
          <CustomerDetail
            customer={selected}
            onCreateOrder={() => {
              setSelected(null);
              router.push(`/sales/create?customer=${selected.code}`);
            }}
            onEdit={() => openEdit(selected)}
            onDelete={() =>
              deleteCustomer(selected).catch((error: unknown) =>
                setCreateError(error instanceof Error ? error.message : "Không thể xóa khách hàng."),
              )
            }
          />
        )}
      </Drawer>
    </div>
  );
}

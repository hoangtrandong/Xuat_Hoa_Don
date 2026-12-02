"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Ban,
  Search,
  X,
  Loader2,
  RefreshCw,
  ChevronLeft,
  ChevronRight,
  Pencil,
  Trash2,
  CheckCircle2,
  AlertTriangle,
  Upload,
  Download,
  Plus,
  ListChecks,
  Power,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { useDistributorContext } from "@/lib/distributor-context";

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

type NonInvoiceRow = {
  id: number;
  distributor_id: number | null;
  product_code: string;
  product_name: string;
  supplier: string;
  reason: string | null;
  status: string;
  created_at: string | null;
  updated_at: string | null;
};

type DmsCandidate = {
  product_code: string;
  product_name: string;
  supplier: string;
  order_count: number;
  already_excluded: boolean;
};

export default function DmsNonInvoiceProductsPage() {
  const { effectiveDistributorId: activeDistributorId } = useDistributorContext();
  const [rows, setRows] = useState<NonInvoiceRow[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string>("");
  const [toastMessage, setToastMessage] = useState<string>("");

  const [searchQuery, setSearchQuery] = useState<string>("");
  const [supplierFilter, setSupplierFilter] = useState<string>("ALL");
  const [statusFilter, setStatusFilter] = useState<string>("ALL");
  const [pageSize, setPageSize] = useState<number>(25);
  const [currentPage, setCurrentPage] = useState<number>(1);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);

  // Modal Thêm / Sửa
  const [formModalOpen, setFormModalOpen] = useState<boolean>(false);
  const [editingRow, setEditingRow] = useState<NonInvoiceRow | null>(null);
  const [formCode, setFormCode] = useState<string>("");
  const [formName, setFormName] = useState<string>("");
  const [formSupplier, setFormSupplier] = useState<string>("");
  const [formReason, setFormReason] = useState<string>("");
  const [formStatus, setFormStatus] = useState<string>("active");
  const [savingForm, setSavingForm] = useState<boolean>(false);
  const [formError, setFormError] = useState<string>("");

  // Modal Xóa
  const [deletingRow, setDeletingRow] = useState<NonInvoiceRow | null>(null);
  const [deleting, setDeleting] = useState<boolean>(false);
  const [bulkDeleting, setBulkDeleting] = useState<boolean>(false);

  // Modal Chọn nhanh từ đơn hàng DMS
  const [candidateModalOpen, setCandidateModalOpen] = useState<boolean>(false);
  const [candidates, setCandidates] = useState<DmsCandidate[]>([]);
  const [candidateLoading, setCandidateLoading] = useState<boolean>(false);
  const [candidateSearch, setCandidateSearch] = useState<string>("");
  const [selectedCandidateCodes, setSelectedCandidateCodes] = useState<string[]>([]);
  const [candidateReason, setCandidateReason] = useState<string>("Không xuất hóa đơn");
  const [addingCandidates, setAddingCandidates] = useState<boolean>(false);

  // Upload Excel
  const [uploadingExcel, setUploadingExcel] = useState<boolean>(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const showToast = (msg: string) => {
    setToastMessage(msg);
    setTimeout(() => setToastMessage(""), 4000);
  };

  const fetchRows = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const qs = new URLSearchParams();
      if (activeDistributorId) qs.set("distributor_id", String(activeDistributorId));
      const res = await apiFetch(
        `${API_URL}/dms-non-invoice-products${qs.toString() ? `?${qs.toString()}` : ""}`
      );
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || "Không tải được danh sách sản phẩm DMS không XHĐ");
      }
      const data: NonInvoiceRow[] = await res.json();
      setRows(data);
      setSelectedIds([]);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Lỗi tải dữ liệu");
    } finally {
      setLoading(false);
    }
  }, [activeDistributorId]);

  useEffect(() => {
    fetchRows();
  }, [fetchRows]);

  const supplierOptions = useMemo(() => {
    const s = new Set<string>();
    for (const r of rows) {
      if (r.supplier?.trim()) s.add(r.supplier.trim().toUpperCase());
    }
    return Array.from(s).sort();
  }, [rows]);

  const filteredRows = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return rows.filter((r) => {
      if (supplierFilter !== "ALL" && (r.supplier || "").toUpperCase() !== supplierFilter) {
        return false;
      }
      if (statusFilter !== "ALL" && (r.status || "active") !== statusFilter) {
        return false;
      }
      if (q) {
        const hit =
          r.product_code.toLowerCase().includes(q) ||
          (r.product_name || "").toLowerCase().includes(q) ||
          (r.reason || "").toLowerCase().includes(q) ||
          (r.supplier || "").toLowerCase().includes(q);
        if (!hit) return false;
      }
      return true;
    });
  }, [rows, searchQuery, supplierFilter, statusFilter]);

  const totalPages = Math.max(1, Math.ceil(filteredRows.length / pageSize));
  const safePage = Math.min(currentPage, totalPages);
  const pagedRows = useMemo(() => {
    const start = (safePage - 1) * pageSize;
    return filteredRows.slice(start, start + pageSize);
  }, [filteredRows, safePage, pageSize]);

  const activeCount = useMemo(
    () => rows.filter((r) => (r.status || "active") === "active").length,
    [rows]
  );
  const inactiveCount = rows.length - activeCount;

  const openCreateModal = () => {
    setEditingRow(null);
    setFormCode("");
    setFormName("");
    setFormSupplier("");
    setFormReason("");
    setFormStatus("active");
    setFormError("");
    setFormModalOpen(true);
  };

  const openEditModal = (row: NonInvoiceRow) => {
    setEditingRow(row);
    setFormCode(row.product_code);
    setFormName(row.product_name || "");
    setFormSupplier(row.supplier || "");
    setFormReason(row.reason || "");
    setFormStatus(row.status || "active");
    setFormError("");
    setFormModalOpen(true);
  };

  const handleSaveForm = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!formCode.trim()) {
      setFormError("Vui lòng nhập Mã sản phẩm DMS.");
      return;
    }
    setSavingForm(true);
    setFormError("");
    try {
      const url = editingRow
        ? `${API_URL}/dms-non-invoice-products/${editingRow.id}`
        : `${API_URL}/dms-non-invoice-products`;
      const method = editingRow ? "PUT" : "POST";
      const body = editingRow
        ? {
            product_code: formCode.trim().toUpperCase(),
            product_name: formName.trim(),
            supplier: formSupplier.trim().toUpperCase(),
            reason: formReason.trim() || null,
            status: formStatus,
          }
        : {
            distributor_id: activeDistributorId || null,
            product_code: formCode.trim().toUpperCase(),
            product_name: formName.trim(),
            supplier: formSupplier.trim().toUpperCase(),
            reason: formReason.trim() || null,
            status: formStatus,
          };

      const res = await apiFetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || "Lưu thất bại");
      }
      setFormModalOpen(false);
      showToast(editingRow ? "Đã cập nhật sản phẩm DMS không XHĐ." : "Đã thêm sản phẩm DMS không XHĐ.");
      await fetchRows();
    } catch (err: unknown) {
      setFormError(err instanceof Error ? err.message : "Lỗi khi lưu");
    } finally {
      setSavingForm(false);
    }
  };

  const handleToggleStatus = async (row: NonInvoiceRow) => {
    const nextStatus = row.status === "active" ? "inactive" : "active";
    try {
      const res = await apiFetch(`${API_URL}/dms-non-invoice-products/${row.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: nextStatus }),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || "Không đổi được trạng thái");
      }
      setRows((prev) =>
        prev.map((r) => (r.id === row.id ? { ...r, status: nextStatus } : r))
      );
      showToast(
        nextStatus === "active"
          ? `Đã bật bỏ qua XHĐ cho mã ${row.product_code}.`
          : `Đã tạm tắt bỏ qua XHĐ cho mã ${row.product_code}.`
      );
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Lỗi cập nhật trạng thái");
    }
  };

  const handleConfirmDelete = async () => {
    if (!deletingRow) return;
    setDeleting(true);
    try {
      const res = await apiFetch(`${API_URL}/dms-non-invoice-products/${deletingRow.id}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || "Xóa thất bại");
      }
      setDeletingRow(null);
      showToast(`Đã xóa mã ${deletingRow.product_code} khỏi danh sách không XHĐ.`);
      await fetchRows();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Lỗi khi xóa");
    } finally {
      setDeleting(false);
    }
  };

  const handleBulkDelete = async () => {
    if (selectedIds.length === 0) return;
    setBulkDeleting(true);
    try {
      const res = await apiFetch(`${API_URL}/dms-non-invoice-products/bulk-delete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids: selectedIds }),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || "Xóa hàng loạt thất bại");
      }
      showToast(`Đã xóa ${selectedIds.length} mã sản phẩm khỏi danh sách không XHĐ.`);
      await fetchRows();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Lỗi khi xóa hàng loạt");
    } finally {
      setBulkDeleting(false);
    }
  };

  const fetchCandidates = useCallback(
    async (q = "") => {
      setCandidateLoading(true);
      try {
        const qs = new URLSearchParams();
        if (activeDistributorId) qs.set("distributor_id", String(activeDistributorId));
        if (q.trim()) qs.set("search", q.trim());
        const res = await apiFetch(
          `${API_URL}/dms-non-invoice-products/dms-candidates?${qs.toString()}`
        );
        if (!res.ok) throw new Error("Không tải được danh sách sản phẩm từ đơn DMS");
        const data: DmsCandidate[] = await res.json();
        setCandidates(data);
      } catch (err: unknown) {
        setError(err instanceof Error ? err.message : "Lỗi tải danh sách gợi ý");
      } finally {
        setCandidateLoading(false);
      }
    },
    [activeDistributorId]
  );

  const openCandidateModal = () => {
    setCandidateSearch("");
    setSelectedCandidateCodes([]);
    setCandidateReason("Không xuất hóa đơn");
    setCandidateModalOpen(true);
    fetchCandidates("");
  };

  const handleBulkAddCandidates = async () => {
    if (selectedCandidateCodes.length === 0) return;
    setAddingCandidates(true);
    try {
      const chosen = candidates.filter((c) => selectedCandidateCodes.includes(c.product_code));
      const res = await apiFetch(`${API_URL}/dms-non-invoice-products/bulk-add`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          distributor_id: activeDistributorId || null,
          items: chosen.map((c) => ({
            product_code: c.product_code,
            product_name: c.product_name,
            supplier: c.supplier,
            reason: candidateReason.trim() || null,
          })),
        }),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || "Không thêm được sản phẩm đã chọn");
      }
      const data = await res.json();
      setCandidateModalOpen(false);
      showToast(`Đã thêm ${data.created || 0} mã sản phẩm DMS không XHĐ.`);
      await fetchRows();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Lỗi thêm hàng loạt");
    } finally {
      setAddingCandidates(false);
    }
  };

  const handleDownloadTemplate = async () => {
    try {
      const res = await apiFetch(`${API_URL}/dms-non-invoice-products/template`);
      if (!res.ok) throw new Error("Không tải được file mẫu");
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "mau_san_pham_dms_khong_xhd.xlsx";
      a.click();
      window.URL.revokeObjectURL(url);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Lỗi tải mẫu Excel");
    }
  };

  const handleExcelUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploadingExcel(true);
    setError("");
    try {
      const fd = new FormData();
      fd.append("file", file);
      const qs = new URLSearchParams();
      if (activeDistributorId) qs.set("distributor_id", String(activeDistributorId));
      const res = await apiFetch(
        `${API_URL}/dms-non-invoice-products/import-excel${qs.toString() ? `?${qs.toString()}` : ""}`,
        { method: "POST", body: fd }
      );
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || "Nhập Excel thất bại");
      }
      const data = await res.json();
      showToast(`Nhập Excel thành công: thêm mới ${data.created || 0}, cập nhật ${data.updated || 0}.`);
      await fetchRows();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Lỗi nhập Excel");
    } finally {
      setUploadingExcel(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const allPageSelected =
    pagedRows.length > 0 && pagedRows.every((r) => selectedIds.includes(r.id));

  const toggleSelectAllPage = () => {
    if (allPageSelected) {
      const pageIdSet = new Set(pagedRows.map((r) => r.id));
      setSelectedIds((prev) => prev.filter((id) => !pageIdSet.has(id)));
    } else {
      const merged = new Set([...selectedIds, ...pagedRows.map((r) => r.id)]);
      setSelectedIds(Array.from(merged));
    }
  };

  return (
    <div className="space-y-3">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-300 bg-white px-3 py-2 shadow-sm">
        <div className="flex items-center gap-2">
          <div className="flex h-8 w-8 items-center justify-center rounded bg-[#14263d] text-red-400">
            <Ban size={17} />
          </div>
          <div>
            <h1 className="text-sm font-bold text-slate-800">
              Sản phẩm DMS không XHĐ
            </h1>
            <p className="text-[11px] text-slate-500">
              Quản lý các mã sản phẩm có trong đơn hàng đồng bộ từ DMS nhưng cần bỏ qua, không tính khi tổng hợp &amp; xuất hóa đơn.
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={openCandidateModal}
            className="inline-flex items-center gap-1 rounded border border-sky-300 bg-sky-50 px-2.5 py-1.5 text-xs font-semibold text-sky-700 hover:bg-sky-100"
          >
            <ListChecks size={14} />
            Chọn từ đơn DMS
          </button>
          <button
            type="button"
            onClick={handleDownloadTemplate}
            className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
          >
            <Download size={14} />
            Tải mẫu Excel
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".xlsx,.xls"
            className="hidden"
            onChange={handleExcelUpload}
          />
          <button
            type="button"
            disabled={uploadingExcel}
            onClick={() => fileInputRef.current?.click()}
            className="inline-flex items-center gap-1 rounded border border-emerald-300 bg-emerald-50 px-2.5 py-1.5 text-xs font-semibold text-emerald-700 hover:bg-emerald-100 disabled:opacity-50"
          >
            {uploadingExcel ? <Loader2 size={14} className="animate-spin" /> : <Upload size={14} />}
            Nhập Excel
          </button>
          <button
            type="button"
            onClick={openCreateModal}
            className="inline-flex items-center gap-1 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-700"
          >
            <Plus size={14} />
            Thêm sản phẩm
          </button>
        </div>
      </div>

      {/* Toast & Error */}
      {toastMessage && (
        <div className="flex items-center justify-between rounded border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
          <span className="flex items-center gap-1.5 font-medium">
            <CheckCircle2 size={14} className="text-emerald-600" />
            {toastMessage}
          </span>
          <button type="button" onClick={() => setToastMessage("")}>
            <X size={14} />
          </button>
        </div>
      )}
      {error && (
        <div className="flex items-center justify-between rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-800">
          <span className="flex items-center gap-1.5 font-medium">
            <AlertTriangle size={14} className="text-red-600" />
            {error}
          </span>
          <button type="button" onClick={() => setError("")}>
            <X size={14} />
          </button>
        </div>
      )}

      {/* Summary KPIs */}
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        <div className="rounded border border-slate-300 bg-white px-3 py-2">
          <div className="text-[10px] font-semibold uppercase text-slate-500">Tổng mã DMS không XHĐ</div>
          <div className="mt-0.5 text-lg font-bold text-slate-800">{rows.length}</div>
        </div>
        <div className="rounded border border-red-200 bg-red-50/40 px-3 py-2">
          <div className="text-[10px] font-semibold uppercase text-red-700">Đang áp dụng bỏ qua</div>
          <div className="mt-0.5 text-lg font-bold text-red-700">{activeCount}</div>
        </div>
        <div className="rounded border border-slate-200 bg-slate-50 px-3 py-2">
          <div className="text-[10px] font-semibold uppercase text-slate-500">Đang tạm tắt</div>
          <div className="mt-0.5 text-lg font-bold text-slate-600">{inactiveCount}</div>
        </div>
      </div>

      {/* Filter Bar & Table */}
      <div className="rounded border border-slate-300 bg-white shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50 px-3 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative w-64">
              <Search size={13} className="absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => {
                  setSearchQuery(e.target.value);
                  setCurrentPage(1);
                }}
                placeholder="Tìm mã SP DMS, tên, lý do..."
                className={`${inputCls} pl-7`}
              />
            </div>

            <select
              value={supplierFilter}
              onChange={(e) => {
                setSupplierFilter(e.target.value);
                setCurrentPage(1);
              }}
              className="rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-700"
            >
              <option value="ALL">Tất cả NCC</option>
              {supplierOptions.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>

            <select
              value={statusFilter}
              onChange={(e) => {
                setStatusFilter(e.target.value);
                setCurrentPage(1);
              }}
              className="rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-700"
            >
              <option value="ALL">Tất cả trạng thái</option>
              <option value="active">Đang áp dụng</option>
              <option value="inactive">Tạm tắt</option>
            </select>

            <button
              type="button"
              onClick={fetchRows}
              className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              <RefreshCw size={12} />
              Làm mới
            </button>
          </div>

          {selectedIds.length > 0 && (
            <button
              type="button"
              disabled={bulkDeleting}
              onClick={handleBulkDelete}
              className="inline-flex items-center gap-1 rounded bg-red-700 px-2.5 py-1 text-xs font-semibold text-white hover:bg-red-800 disabled:opacity-50"
            >
              {bulkDeleting ? <Loader2 size={12} className="animate-spin" /> : <Trash2 size={12} />}
              Xóa {selectedIds.length} mục đã chọn
            </button>
          )}
        </div>

        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-100 text-[10px] font-semibold uppercase text-slate-600">
                <th className="w-8 px-2 py-2 text-center">
                  <input
                    type="checkbox"
                    checked={allPageSelected}
                    onChange={toggleSelectAllPage}
                  />
                </th>
                <th className="w-10 px-2 py-2 text-center">STT</th>
                <th className="px-2 py-2">Mã SP DMS</th>
                <th className="px-2 py-2">Tên sản phẩm DMS</th>
                <th className="px-2 py-2">Nhà cung cấp</th>
                <th className="px-2 py-2">Lý do không XHĐ</th>
                <th className="px-2 py-2 text-center">Trạng thái</th>
                <th className="w-28 px-2 py-2 text-center">Thao tác</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={8} className="px-3 py-8 text-center text-xs text-slate-500">
                    <Loader2 size={16} className="mx-auto mb-1 animate-spin text-sky-600" />
                    Đang tải dữ liệu...
                  </td>
                </tr>
              ) : pagedRows.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-3 py-8 text-center text-xs text-slate-500">
                    Chưa có sản phẩm DMS không XHĐ nào. Nhấn <strong>&ldquo;Thêm sản phẩm&rdquo;</strong> hoặc{" "}
                    <strong>&ldquo;Chọn từ đơn DMS&rdquo;</strong> để bắt đầu.
                  </td>
                </tr>
              ) : (
                pagedRows.map((row, idx) => {
                  const isActive = (row.status || "active") === "active";
                  return (
                    <tr
                      key={row.id}
                      className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                    >
                      <td className="px-2 py-1.5 text-center">
                        <input
                          type="checkbox"
                          checked={selectedIds.includes(row.id)}
                          onChange={(e) => {
                            if (e.target.checked) {
                              setSelectedIds((prev) => [...prev, row.id]);
                            } else {
                              setSelectedIds((prev) => prev.filter((id) => id !== row.id));
                            }
                          }}
                        />
                      </td>
                      <td className="px-2 py-1.5 text-center text-slate-500">
                        {(safePage - 1) * pageSize + idx + 1}
                      </td>
                      <td className="px-2 py-1.5 font-mono font-bold text-red-700">
                        {row.product_code}
                      </td>
                      <td className="px-2 py-1.5 font-medium text-slate-800">
                        {row.product_name || <span className="italic text-slate-400">Chưa nhập tên</span>}
                      </td>
                      <td className="px-2 py-1.5 text-slate-600">
                        {row.supplier || "-"}
                      </td>
                      <td className="px-2 py-1.5 text-slate-600">
                        {row.reason || "-"}
                      </td>
                      <td className="px-2 py-1.5 text-center">
                        <span
                          className={`inline-flex items-center rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                            isActive
                              ? "bg-red-100 text-red-700"
                              : "bg-slate-200 text-slate-600"
                          }`}
                        >
                          {isActive ? "Bỏ qua XHĐ" : "Tạm tắt"}
                        </span>
                      </td>
                      <td className="px-2 py-1.5 text-center">
                        <div className="inline-flex items-center gap-1">
                          <button
                            type="button"
                            title={isActive ? "Tạm tắt bỏ qua XHĐ" : "Bật lại bỏ qua XHĐ"}
                            onClick={() => handleToggleStatus(row)}
                            className={`rounded p-1 ${
                              isActive
                                ? "text-amber-600 hover:bg-amber-100"
                                : "text-emerald-600 hover:bg-emerald-100"
                            }`}
                          >
                            <Power size={13} />
                          </button>
                          <button
                            type="button"
                            title="Chỉnh sửa"
                            onClick={() => openEditModal(row)}
                            className="rounded p-1 text-sky-600 hover:bg-sky-100"
                          >
                            <Pencil size={13} />
                          </button>
                          <button
                            type="button"
                            title="Xóa"
                            onClick={() => setDeletingRow(row)}
                            className="rounded p-1 text-red-600 hover:bg-red-100"
                          >
                            <Trash2 size={13} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
            <tfoot>
              <tr className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600">
                <td colSpan={8} className="px-3 py-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span>
                      Hiển thị {pagedRows.length} / {filteredRows.length} dòng (Tổng {rows.length} mã)
                    </span>
                    <div className="flex items-center gap-2">
                      <select
                        value={pageSize}
                        onChange={(e) => {
                          setPageSize(Number(e.target.value));
                          setCurrentPage(1);
                        }}
                        className="rounded border border-slate-300 bg-white px-1.5 py-0.5 text-[11px]"
                      >
                        <option value={25}>25 / trang</option>
                        <option value={50}>50 / trang</option>
                        <option value={100}>100 / trang</option>
                      </select>
                      <button
                        type="button"
                        disabled={safePage <= 1}
                        onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                        className="rounded border border-slate-300 bg-white p-1 disabled:opacity-40"
                      >
                        <ChevronLeft size={12} />
                      </button>
                      <span>
                        Trang {safePage} / {totalPages}
                      </span>
                      <button
                        type="button"
                        disabled={safePage >= totalPages}
                        onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))}
                        className="rounded border border-slate-300 bg-white p-1 disabled:opacity-40"
                      >
                        <ChevronRight size={12} />
                      </button>
                    </div>
                  </div>
                </td>
              </tr>
            </tfoot>
          </table>
        </div>
      </div>

      {/* Modal Thêm / Sửa (Chuẩn GEMINI.md) */}
      {formModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-3">
          <div className="w-full max-w-xl border border-slate-400 bg-white shadow-lg">
            <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <Ban size={17} className="text-red-500" />
                <span className="text-xs font-bold uppercase tracking-wide text-white">
                  {editingRow ? "Chỉnh sửa Sản phẩm DMS không XHĐ" : "Thêm Sản phẩm DMS không XHĐ"}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setFormModalOpen(false)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>

            <form onSubmit={handleSaveForm}>
              <div className="border-b border-slate-200 px-3 py-2.5">
                {formError && (
                  <div className="mb-2 rounded border border-red-300 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
                    {formError}
                  </div>
                )}
                <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2">
                  <div>
                    <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                      Mã sản phẩm DMS <span className="text-red-600">*</span>
                    </label>
                    <input
                      type="text"
                      value={formCode}
                      onChange={(e) => setFormCode(e.target.value)}
                      placeholder="VD: KM001, POSM01..."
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
                      placeholder="VD: VINAMILK, NAZZY..."
                      className={inputCls}
                    />
                  </div>
                  <div className="sm:col-span-2">
                    <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                      Tên sản phẩm DMS
                    </label>
                    <input
                      type="text"
                      value={formName}
                      onChange={(e) => setFormName(e.target.value)}
                      placeholder="Nhập tên sản phẩm hiển thị trên đơn DMS"
                      className={inputCls}
                    />
                  </div>
                  <div className="sm:col-span-2">
                    <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                      Lý do không xuất hóa đơn
                    </label>
                    <input
                      type="text"
                      value={formReason}
                      onChange={(e) => setFormReason(e.target.value)}
                      placeholder="VD: Hàng khuyến mãi, vật phẩm POSM, không tính doanh thu XHĐ..."
                      className={inputCls}
                    />
                  </div>
                  <div>
                    <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                      Trạng thái áp dụng
                    </label>
                    <select
                      value={formStatus}
                      onChange={(e) => setFormStatus(e.target.value)}
                      className={inputCls}
                    >
                      <option value="active">Đang áp dụng (Bỏ qua khi XHĐ)</option>
                      <option value="inactive">Tạm tắt (Vẫn tính XHĐ)</option>
                    </select>
                  </div>
                </div>
              </div>

              <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
                <span className="text-[10px] text-slate-500">
                  Mã SP sẽ tự động chuẩn hóa viết hoa để khớp với đơn DMS.
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setFormModalOpen(false)}
                    className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
                  >
                    Hủy
                  </button>
                  <button
                    type="submit"
                    disabled={savingForm}
                    className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
                  >
                    {savingForm ? (
                      <Loader2 size={13} className="animate-spin" />
                    ) : (
                      <CheckCircle2 size={13} />
                    )}
                    {editingRow ? "Lưu thay đổi" : "Thêm mới"}
                  </button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Modal Chọn nhanh từ đơn hàng DMS (Chuẩn GEMINI.md) */}
      {candidateModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-3">
          <div className="flex max-h-[85vh] w-full max-w-3xl flex-col border border-slate-400 bg-white shadow-lg">
            <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <ListChecks size={17} className="text-red-500" />
                <span className="text-xs font-bold uppercase tracking-wide text-white">
                  Chọn sản phẩm từ đơn hàng DMS đã đồng bộ
                </span>
              </div>
              <button
                type="button"
                onClick={() => setCandidateModalOpen(false)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>

            <div className="border-b border-slate-200 px-3 py-2.5">
              <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2">
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Tìm mã hoặc tên sản phẩm trên đơn DMS
                  </label>
                  <div className="flex gap-1.5">
                    <input
                      type="text"
                      value={candidateSearch}
                      onChange={(e) => setCandidateSearch(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          fetchCandidates(candidateSearch);
                        }
                      }}
                      placeholder="Nhập mã / tên SP rồi nhấn Tìm..."
                      className={inputCls}
                    />
                    <button
                      type="button"
                      onClick={() => fetchCandidates(candidateSearch)}
                      className="rounded bg-sky-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-sky-700"
                    >
                      Tìm
                    </button>
                  </div>
                </div>
                <div>
                  <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                    Lý do áp dụng chung cho các mã đã chọn
                  </label>
                  <input
                    type="text"
                    value={candidateReason}
                    onChange={(e) => setCandidateReason(e.target.value)}
                    placeholder="VD: Hàng khuyến mãi không XHĐ"
                    className={inputCls}
                  />
                </div>
              </div>
            </div>

            <div className="flex-1 overflow-y-auto">
              <table className="w-full border-collapse text-left">
                <thead className="sticky top-0 bg-slate-100 text-[10px] font-semibold text-slate-600">
                  <tr className="border-b border-slate-200">
                    <th className="w-10 px-2 py-2 text-center">Chọn</th>
                    <th className="px-2 py-2">Mã SP DMS</th>
                    <th className="px-2 py-2">Tên sản phẩm trên đơn</th>
                    <th className="w-24 px-2 py-2 text-center">Số đơn DMS</th>
                    <th className="w-28 px-2 py-2 text-center">Trạng thái</th>
                  </tr>
                </thead>
                <tbody>
                  {candidateLoading ? (
                    <tr>
                      <td colSpan={5} className="px-3 py-8 text-center text-xs text-slate-500">
                        <Loader2 size={16} className="mx-auto mb-1 animate-spin text-sky-600" />
                        Đang quét sản phẩm từ đơn hàng DMS...
                      </td>
                    </tr>
                  ) : candidates.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="px-3 py-8 text-center text-xs text-slate-500">
                        Không tìm thấy sản phẩm nào trong đơn hàng DMS.
                      </td>
                    </tr>
                  ) : (
                    candidates.map((c) => {
                      const checked = selectedCandidateCodes.includes(c.product_code);
                      return (
                        <tr
                          key={c.product_code}
                          className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                        >
                          <td className="px-2 py-1.5 text-center">
                            <input
                              type="checkbox"
                              disabled={c.already_excluded}
                              checked={checked}
                              onChange={(e) => {
                                if (e.target.checked) {
                                  setSelectedCandidateCodes((prev) => [...prev, c.product_code]);
                                } else {
                                  setSelectedCandidateCodes((prev) =>
                                    prev.filter((code) => code !== c.product_code)
                                  );
                                }
                              }}
                            />
                          </td>
                          <td className="px-2 py-1.5 font-mono font-bold text-slate-800">
                            {c.product_code}
                          </td>
                          <td className="px-2 py-1.5 text-slate-700">{c.product_name || "-"}</td>
                          <td className="px-2 py-1.5 text-center font-semibold text-slate-700">
                            {c.order_count}
                          </td>
                          <td className="px-2 py-1.5 text-center">
                            {c.already_excluded ? (
                              <span className="rounded bg-slate-200 px-1.5 py-0.5 text-[10px] font-semibold text-slate-600">
                                Đã có
                              </span>
                            ) : (
                              <span className="rounded bg-sky-100 px-1.5 py-0.5 text-[10px] font-semibold text-sky-700">
                                Chưa loại trừ
                              </span>
                            )}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>

            <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
              <span className="text-[10px] text-slate-500">
                Đã chọn <strong>{selectedCandidateCodes.length}</strong> sản phẩm để đưa vào danh sách không XHĐ.
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setCandidateModalOpen(false)}
                  className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
                >
                  Đóng
                </button>
                <button
                  type="button"
                  disabled={selectedCandidateCodes.length === 0 || addingCandidates}
                  onClick={handleBulkAddCandidates}
                  className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
                >
                  {addingCandidates ? (
                    <Loader2 size={13} className="animate-spin" />
                  ) : (
                    <CheckCircle2 size={13} />
                  )}
                  Thêm {selectedCandidateCodes.length} sản phẩm
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Modal Xác nhận Xóa */}
      {deletingRow && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-3">
          <div className="w-full max-w-md border border-slate-400 bg-white shadow-lg">
            <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
              <div className="flex items-center gap-2">
                <Trash2 size={17} className="text-red-500" />
                <span className="text-xs font-bold uppercase tracking-wide text-white">
                  Xác nhận xóa
                </span>
              </div>
              <button
                type="button"
                onClick={() => setDeletingRow(null)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>
            <div className="px-3 py-3 text-xs text-slate-700">
              Bạn có chắc chắn muốn xóa mã{" "}
              <strong className="font-mono text-red-700">{deletingRow.product_code}</strong>{" "}
              khỏi danh sách Sản phẩm DMS không XHĐ? Sau khi xóa, sản phẩm này sẽ được tính lại khi xuất hóa đơn.
            </div>
            <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
              <span className="text-[10px] text-slate-500">Thao tác không thể hoàn tác.</span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setDeletingRow(null)}
                  className="rounded bg-slate-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-700"
                >
                  Hủy
                </button>
                <button
                  type="button"
                  disabled={deleting}
                  onClick={handleConfirmDelete}
                  className="inline-flex items-center gap-1.5 rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-800 disabled:bg-slate-300"
                >
                  {deleting ? <Loader2 size={13} className="animate-spin" /> : <Trash2 size={13} />}
                  Xác nhận xóa
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

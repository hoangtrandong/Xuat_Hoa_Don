"use client";

import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import {
  CheckCircle2,
  Copy,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
  Users,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { useDistributorContext } from "@/lib/distributor-context";

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

interface ScreenActionDef {
  action: "view" | "create" | "update" | "delete";
  label: string;
  code: string;
}

interface ScreenDef {
  key: string;
  label: string;
  group: string;
  href: string;
  actions: ScreenActionDef[];
}

interface RoleItem {
  id: number;
  name: string;
  display_name?: string | null;
  description: string | null;
  distributor_id: number | null;
  is_system: boolean;
  permissions: string[];
  member_count: number;
  member_ids: number[];
}

const ROLE_LABEL_FALLBACK: Record<string, string> = {
  admin: "Quản trị viên",
  accountant: "Kế toán",
  sales: "Nhân viên bán hàng (NVBH)",
  warehouse: "Thủ kho",
  delivery: "Nhân viên giao nhận (NVGH)",
  sales_admin: "Điều phối bán hàng (Sales Admin)",
  staff: "Nhân viên chuẩn",
};

function getRoleLabel(role: { name: string; display_name?: string | null }): string {
  if (role.display_name && role.display_name.trim()) return role.display_name.trim();
  return ROLE_LABEL_FALLBACK[role.name.trim().toLowerCase()] || role.name;
}

interface UserAccount {
  id: number;
  username: string;
  full_name: string;
  email: string;
  is_active: boolean;
  employee_code?: string | null;
  employee_name?: string | null;
  distributor_id?: number | null;
  roles: { id: number; name: string }[];
}

const ACTIONS: { key: "view" | "create" | "update" | "delete"; label: string }[] = [
  { key: "view", label: "Xem" },
  { key: "create", label: "Thêm" },
  { key: "update", label: "Sửa" },
  { key: "delete", label: "Xóa" },
];

export default function RolesPermissionsPage() {
  const { effectiveDistributorId } = useDistributorContext();
  const [screens, setScreens] = useState<ScreenDef[]>([]);
  const [roles, setRoles] = useState<RoleItem[]>([]);
  const [users, setUsers] = useState<UserAccount[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const [selectedRoleId, setSelectedRoleId] = useState<number | null>(null);
  const [activeTab, setActiveTab] = useState<"matrix" | "members">("matrix");

  // Draft state for selected role
  const [draftName, setDraftName] = useState("");
  const [draftDescription, setDraftDescription] = useState("");
  const [draftPerms, setDraftPerms] = useState<Set<string>>(new Set());
  const [draftMemberIds, setDraftMemberIds] = useState<Set<number>>(new Set());
  const [memberSearch, setMemberSearch] = useState("");
  const [screenSearch, setScreenSearch] = useState("");

  // Create modal state
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [newName, setNewName] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [cloneRoleId, setCloneRoleId] = useState<string>("");
  const [creating, setCreating] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const distQuery = effectiveDistributorId ? `?distributor_id=${effectiveDistributorId}` : "";
      const regRes = await apiFetch(`${API_URL}/users/roles/registry`);
      const [rolesRes, usersRes] = await Promise.all([
        apiFetch(`${API_URL}/users/roles/${distQuery}`),
        apiFetch(`${API_URL}/users/${distQuery}`),
      ]);
      if (!regRes.ok || !rolesRes.ok || !usersRes.ok) {
        const failed = [
          !regRes.ok ? `registry (${regRes.status})` : null,
          !rolesRes.ok ? `roles (${rolesRes.status})` : null,
          !usersRes.ok ? `users (${usersRes.status})` : null,
        ].filter(Boolean);
        throw new Error(`Không thể tải dữ liệu phân quyền: ${failed.join(", ")}.`);
      }
      const regData = await regRes.json();
      const rolesData: RoleItem[] = await rolesRes.json();
      const usersData: UserAccount[] = await usersRes.json();
      setScreens(Array.isArray(regData.screens) ? regData.screens : []);
      setRoles(Array.isArray(rolesData) ? rolesData : []);
      setUsers(Array.isArray(usersData) ? usersData : []);
      setSelectedRoleId((prev) => {
        if (prev && rolesData.some((r) => r.id === prev)) return prev;
        return rolesData[0]?.id ?? null;
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi tải dữ liệu phân quyền.");
    } finally {
      setLoading(false);
    }
  }, [effectiveDistributorId]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const selectedRole = useMemo(
    () => roles.find((r) => r.id === selectedRoleId) ?? null,
    [roles, selectedRoleId],
  );

  useEffect(() => {
    if (!selectedRole) return;
    setDraftName(selectedRole.name);
    setDraftDescription(selectedRole.description || "");
    setDraftPerms(new Set(selectedRole.permissions || []));
    setDraftMemberIds(new Set(selectedRole.member_ids || []));
    setSuccessMsg(null);
  }, [selectedRole]);

  const isAdminRole = (selectedRole?.name || "").trim().toLowerCase() === "admin";

  const groupedScreens = useMemo(() => {
    const q = screenSearch.trim().toLowerCase();
    const groups: { group: string; items: ScreenDef[] }[] = [];
    const byGroup = new Map<string, ScreenDef[]>();
    for (const s of screens) {
      if (q && !s.label.toLowerCase().includes(q) && !s.group.toLowerCase().includes(q) && !s.key.toLowerCase().includes(q)) {
        continue;
      }
      if (!byGroup.has(s.group)) {
        const arr: ScreenDef[] = [];
        byGroup.set(s.group, arr);
        groups.push({ group: s.group, items: arr });
      }
      byGroup.get(s.group)!.push(s);
    }
    return groups;
  }, [screens, screenSearch]);

  const filteredUsers = useMemo(() => {
    const q = memberSearch.trim().toLowerCase();
    if (!q) return users;
    return users.filter(
      (u) =>
        u.username.toLowerCase().includes(q) ||
        (u.full_name || "").toLowerCase().includes(q) ||
        (u.employee_code || "").toLowerCase().includes(q) ||
        (u.employee_name || "").toLowerCase().includes(q),
    );
  }, [users, memberSearch]);

  function togglePerm(screenKey: string, action: "view" | "create" | "update" | "delete") {
    if (isAdminRole) return;
    const code = `${screenKey}.${action}`;
    setDraftPerms((prev) => {
      const next = new Set(prev);
      if (next.has(code)) {
        next.delete(code);
        // Tắt Xem -> tự động tắt Thêm/Sửa/Xóa của màn hình đó
        if (action === "view") {
          next.delete(`${screenKey}.create`);
          next.delete(`${screenKey}.update`);
          next.delete(`${screenKey}.delete`);
        }
      } else {
        next.add(code);
        // Bật Thêm/Sửa/Xóa -> tự động bật Xem
        if (action !== "view") {
          next.add(`${screenKey}.view`);
        }
      }
      return next;
    });
  }

  function toggleRowAll(screenKey: string) {
    if (isAdminRole) return;
    const codes = ACTIONS.map((a) => `${screenKey}.${a.key}`);
    setDraftPerms((prev) => {
      const next = new Set(prev);
      const allChecked = codes.every((c) => next.has(c));
      if (allChecked) {
        codes.forEach((c) => next.delete(c));
      } else {
        codes.forEach((c) => next.add(c));
      }
      return next;
    });
  }

  function toggleColumnAll(action: "view" | "create" | "update" | "delete") {
    if (isAdminRole) return;
    const targetScreens = groupedScreens.flatMap((g) => g.items);
    const codes = targetScreens.map((s) => `${s.key}.${action}`);
    setDraftPerms((prev) => {
      const next = new Set(prev);
      const allChecked = codes.every((c) => next.has(c));
      for (const s of targetScreens) {
        const c = `${s.key}.${action}`;
        if (allChecked) {
          next.delete(c);
          if (action === "view") {
            next.delete(`${s.key}.create`);
            next.delete(`${s.key}.update`);
            next.delete(`${s.key}.delete`);
          }
        } else {
          next.add(c);
          if (action !== "view") {
            next.add(`${s.key}.view`);
          }
        }
      }
      return next;
    });
  }

  async function handleSaveMatrix() {
    if (!selectedRole) return;
    setSaving(true);
    setError(null);
    setSuccessMsg(null);
    try {
      const distQuery = effectiveDistributorId ? `?distributor_id=${effectiveDistributorId}` : "";
      const res = await apiFetch(`${API_URL}/users/roles/${selectedRole.id}${distQuery}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: selectedRole.is_system ? undefined : draftName.trim(),
          description: draftDescription.trim(),
          permission_codes: isAdminRole ? undefined : Array.from(draftPerms),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || "Không thể lưu ma trận phân quyền.");
      }
      setRoles((prev) => prev.map((r) => (r.id === data.id ? data : r)));
      setSuccessMsg(`Đã lưu cấu hình quyền cho nhóm "${data.name}".`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi khi lưu phân quyền.");
    } finally {
      setSaving(false);
    }
  }

  async function handleSaveMembers() {
    if (!selectedRole) return;
    setSaving(true);
    setError(null);
    setSuccessMsg(null);
    try {
      const distQuery = effectiveDistributorId ? `?distributor_id=${effectiveDistributorId}` : "";
      const res = await apiFetch(`${API_URL}/users/roles/${selectedRole.id}/members${distQuery}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          user_ids: Array.from(draftMemberIds),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || "Không thể cập nhật thành viên trong nhóm.");
      }
      setRoles((prev) => prev.map((r) => (r.id === data.id ? data : r)));
      setSuccessMsg(`Đã cập nhật ${data.member_count} thành viên cho nhóm "${data.name}".`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi khi cập nhật thành viên.");
    } finally {
      setSaving(false);
    }
  }

  async function handleCreateRole(e: React.FormEvent) {
    e.preventDefault();
    if (!newName.trim()) return;
    setCreating(true);
    setError(null);
    try {
      const distQuery = effectiveDistributorId ? `?distributor_id=${effectiveDistributorId}` : "";
      const res = await apiFetch(`${API_URL}/users/roles/${distQuery}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: newName.trim(),
          description: newDesc.trim() || null,
          clone_from_role_id: cloneRoleId ? Number(cloneRoleId) : null,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || "Không thể tạo nhóm nhân viên.");
      }
      setRoles((prev) => [...prev, data]);
      setSelectedRoleId(data.id);
      setShowCreateModal(false);
      setNewName("");
      setNewDesc("");
      setCloneRoleId("");
      setSuccessMsg(`Đã tạo nhóm nhân viên "${data.name}".`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi tạo nhóm.");
    } finally {
      setCreating(false);
    }
  }

  async function handleDeleteRole(role: RoleItem) {
    if (role.is_system) return;
    if (!window.confirm(`Xác nhận xóa nhóm nhân viên "${role.name}"?`)) return;
    setError(null);
    try {
      const res = await apiFetch(`${API_URL}/users/roles/${role.id}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || "Không thể xóa nhóm.");
      }
      const nextRoles = roles.filter((r) => r.id !== role.id);
      setRoles(nextRoles);
      if (selectedRoleId === role.id) {
        setSelectedRoleId(nextRoles[0]?.id ?? null);
      }
      setSuccessMsg(`Đã xóa nhóm "${role.name}".`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Lỗi xóa nhóm.");
    }
  }

  return (
    <div className="space-y-4">
      {/* Page header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold text-slate-900 dark:text-slate-100 flex items-center gap-2">
            <ShieldCheck size={20} className="text-sky-600" />
            Phân quyền Màn hình &amp; Nhóm Nhân viên (RBAC)
          </h1>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Cấu hình hiển thị màn hình UI và quyền Xem / Thêm / Sửa / Xóa cho từng nhóm nhân viên
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void loadAll()}
            className="inline-flex items-center gap-1.5 rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw size={13} className={loading ? "animate-spin" : ""} />
            Làm mới
          </button>
          <button
            type="button"
            onClick={() => {
              setCloneRoleId(selectedRole ? String(selectedRole.id) : "");
              setShowCreateModal(true);
            }}
            className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white"
          >
            <Plus size={14} />
            Tạo nhóm nhân viên
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-700 flex items-center justify-between">
          <span>{error}</span>
          <button type="button" onClick={() => setError(null)} className="p-0.5 hover:bg-red-100 rounded">
            <X size={14} />
          </button>
        </div>
      )}
      {successMsg && (
        <div className="rounded border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs text-emerald-800 flex items-center justify-between">
          <span className="flex items-center gap-1.5">
            <CheckCircle2 size={14} />
            {successMsg}
          </span>
          <button type="button" onClick={() => setSuccessMsg(null)} className="p-0.5 hover:bg-emerald-100 rounded">
            <X size={14} />
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        {/* Left: Role list */}
        <div className="lg:col-span-4 border border-slate-300 bg-white shadow-sm">
          <div className="bg-[#14263d] px-3 py-2 text-white flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Users size={15} className="text-sky-400" />
              <span className="text-xs font-bold uppercase tracking-wide">
                Nhóm nhân viên ({roles.length})
              </span>
            </div>
          </div>
          <div className="divide-y divide-slate-100 max-h-[68vh] overflow-y-auto">
            {loading && roles.length === 0 ? (
              <div className="p-6 text-center text-xs text-slate-500">
                <Loader2 size={16} className="animate-spin inline mr-1.5" />
                Đang tải...
              </div>
            ) : (
              roles.map((r) => {
                const active = r.id === selectedRoleId;
                return (
                  <div
                    key={r.id}
                    onClick={() => setSelectedRoleId(r.id)}
                    className={`px-3 py-2.5 cursor-pointer transition-colors ${
                      active ? "bg-sky-50 border-l-4 border-sky-600" : "hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 min-w-0">
                        <span className="text-xs font-bold text-slate-800 truncate">{getRoleLabel(r)}</span>
                        {r.is_system ? (
                          <span className="rounded bg-slate-200 px-1.5 py-0.5 text-[9px] font-semibold uppercase text-slate-600">
                            Hệ thống
                          </span>
                        ) : (
                          <span className="rounded bg-sky-100 px-1.5 py-0.5 text-[9px] font-semibold uppercase text-sky-700">
                            Tùy chỉnh
                          </span>
                        )}
                      </div>
                      <div className="flex items-center gap-1.5 flex-shrink-0">
                        <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-semibold text-slate-600">
                          {r.member_count} NV
                        </span>
                        {!r.is_system && (
                          <button
                            type="button"
                            title="Xóa nhóm"
                            onClick={(e) => {
                              e.stopPropagation();
                              void handleDeleteRole(r);
                            }}
                            className="rounded p-1 text-slate-400 hover:bg-red-50 hover:text-red-600"
                          >
                            <Trash2 size={13} />
                          </button>
                        )}
                      </div>
                    </div>
                    {r.description && (
                      <p className="mt-0.5 text-[11px] text-slate-500 line-clamp-2">{r.description}</p>
                    )}
                    <div className="mt-1 text-[10px] text-slate-400">
                      {r.name.toLowerCase() === "admin"
                        ? "Toàn quyền hệ thống"
                        : `${r.permissions.filter((p) => p.endsWith(".view")).length}/${screens.length} màn hình · ${r.permissions.length} quyền`}
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>

        {/* Right: Matrix & Members */}
        <div className="lg:col-span-8 border border-slate-400 bg-white shadow-sm">
          {!selectedRole ? (
            <div className="p-8 text-center text-xs text-slate-500">
              Chọn một nhóm nhân viên bên trái để cấu hình phân quyền.
            </div>
          ) : (
            <>
              <div className="bg-[#14263d] px-3 py-2 text-white flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <ShieldCheck size={17} className="text-red-500" />
                  <span className="text-xs font-bold uppercase tracking-wide">
                    Cấu hình nhóm: {getRoleLabel(selectedRole)}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setCloneRoleId(String(selectedRole.id));
                    setNewName(`${getRoleLabel(selectedRole)} (Bản sao)`);
                    setNewDesc(selectedRole.description || "");
                    setShowCreateModal(true);
                  }}
                  className="inline-flex items-center gap-1 rounded bg-white/10 hover:bg-white/20 px-2 py-1 text-[11px] font-medium text-white"
                >
                  <Copy size={12} />
                  Nhân bản
                </button>
              </div>

              {/* Role metadata */}
              <div className="border-b border-slate-200 px-3 py-2.5 grid gap-x-3 gap-y-2 sm:grid-cols-2">
                <div>
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Tên nhóm nhân viên
                  </label>
                  <input
                    type="text"
                    value={selectedRole.is_system ? getRoleLabel(selectedRole) : draftName}
                    onChange={(e) => setDraftName(e.target.value)}
                    disabled={selectedRole.is_system}
                    className={inputCls}
                  />
                </div>
                <div>
                  <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                    Mô tả chức năng nhóm
                  </label>
                  <input
                    type="text"
                    value={draftDescription}
                    onChange={(e) => setDraftDescription(e.target.value)}
                    placeholder="VD: Kế toán công nợ & đối soát..."
                    className={inputCls}
                  />
                </div>
              </div>

              {/* Tabs */}
              <div className="border-b border-slate-200 bg-slate-50 px-3 flex items-center justify-between gap-2">
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => setActiveTab("matrix")}
                    className={`px-3 py-2 text-xs font-semibold border-b-2 transition-colors ${
                      activeTab === "matrix"
                        ? "border-sky-600 text-sky-700 bg-white"
                        : "border-transparent text-slate-600 hover:text-slate-800"
                    }`}
                  >
                    Ma trận Quyền Màn hình ({isAdminRole ? screens.length * 4 : draftPerms.size})
                  </button>
                  <button
                    type="button"
                    onClick={() => setActiveTab("members")}
                    className={`px-3 py-2 text-xs font-semibold border-b-2 transition-colors ${
                      activeTab === "members"
                        ? "border-sky-600 text-sky-700 bg-white"
                        : "border-transparent text-slate-600 hover:text-slate-800"
                    }`}
                  >
                    Thành viên trong nhóm ({draftMemberIds.size})
                  </button>
                </div>
                {activeTab === "matrix" ? (
                  <div className="relative py-1.5 w-52">
                    <Search size={12} className="absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                    <input
                      type="text"
                      value={screenSearch}
                      onChange={(e) => setScreenSearch(e.target.value)}
                      placeholder="Tìm màn hình..."
                      className={`${inputCls} pl-6`}
                    />
                  </div>
                ) : (
                  <div className="relative py-1.5 w-56">
                    <Search size={12} className="absolute left-2 top-1/2 -translate-y-1/2 text-slate-400" />
                    <input
                      type="text"
                      value={memberSearch}
                      onChange={(e) => setMemberSearch(e.target.value)}
                      placeholder="Tìm mã NV / tên đăng nhập..."
                      className={`${inputCls} pl-6`}
                    />
                  </div>
                )}
              </div>

              {activeTab === "matrix" ? (
                <>
                  {isAdminRole && (
                    <div className="bg-amber-50 border-b border-amber-200 px-3 py-2 text-[11px] text-amber-800">
                      Nhóm <b>admin</b> mặc định có toàn quyền trên tất cả màn hình và không thể thu hồi để tránh khóa hệ thống.
                    </div>
                  )}
                  <div className="overflow-x-auto max-h-[54vh] overflow-y-auto">
                    <table className="w-full border-collapse text-left">
                      <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600 sticky top-0 z-10">
                        <tr>
                          <th className="px-3 py-2 border-b border-slate-200">Màn hình / Chức năng</th>
                          {ACTIONS.map((act) => (
                            <th key={act.key} className="px-2 py-2 border-b border-slate-200 text-center w-20">
                              <button
                                type="button"
                                disabled={isAdminRole}
                                onClick={() => toggleColumnAll(act.key)}
                                className="inline-flex flex-col items-center gap-0.5 hover:text-sky-700 disabled:cursor-not-allowed"
                                title={`Chọn/bỏ tất cả cột ${act.label}`}
                              >
                                <span>{act.label}</span>
                              </button>
                            </th>
                          ))}
                          <th className="px-2 py-2 border-b border-slate-200 text-center w-16">Tất cả</th>
                        </tr>
                      </thead>
                      <tbody>
                        {groupedScreens.map((grp) => (
                          <Fragment key={grp.group}>
                            <tr className="bg-sky-50/70 border-b border-sky-100">
                              <td
                                colSpan={6}
                                className="px-3 py-1.5 text-[11px] font-bold uppercase text-sky-800"
                              >
                                {grp.group}
                              </td>
                            </tr>
                            {grp.items.map((scr) => {
                              const allChecked =
                                isAdminRole || ACTIONS.every((a) => draftPerms.has(`${scr.key}.${a.key}`));
                              return (
                                <tr
                                  key={scr.key}
                                  className="border-b border-slate-100 even:bg-amber-50/40 hover:bg-sky-50/50 text-[11px]"
                                >
                                  <td className="px-3 py-1.5">
                                    <div className="font-medium text-slate-800">{scr.label}</div>
                                    <div className="text-[10px] text-slate-400">{scr.href}</div>
                                  </td>
                                  {ACTIONS.map((act) => {
                                    const checked = isAdminRole || draftPerms.has(`${scr.key}.${act.key}`);
                                    return (
                                      <td key={act.key} className="px-2 py-1.5 text-center">
                                        <input
                                          type="checkbox"
                                          checked={checked}
                                          disabled={isAdminRole}
                                          onChange={() => togglePerm(scr.key, act.key)}
                                          className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600 focus:ring-sky-500 cursor-pointer disabled:cursor-not-allowed"
                                        />
                                      </td>
                                    );
                                  })}
                                  <td className="px-2 py-1.5 text-center">
                                    <input
                                      type="checkbox"
                                      checked={allChecked}
                                      disabled={isAdminRole}
                                      onChange={() => toggleRowAll(scr.key)}
                                      className="h-3.5 w-3.5 rounded border-slate-300 text-emerald-600 focus:ring-emerald-500 cursor-pointer disabled:cursor-not-allowed"
                                    />
                                  </td>
                                </tr>
                              );
                            })}
                          </Fragment>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <div className="border-t border-slate-300 bg-slate-100 px-3 py-2 flex items-center justify-between gap-3">
                    <span className="text-[10px] text-slate-500">
                      Bật Thêm/Sửa/Xóa sẽ tự động bật quyền Xem; tắt Xem sẽ tự động bỏ Thêm/Sửa/Xóa.
                    </span>
                    <button
                      type="button"
                      disabled={saving || isAdminRole}
                      onClick={() => void handleSaveMatrix()}
                      className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
                    >
                      {saving ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
                      Lưu ma trận quyền
                    </button>
                  </div>
                </>
              ) : (
                <>
                  <div className="overflow-x-auto max-h-[54vh] overflow-y-auto">
                    <table className="w-full border-collapse text-left">
                      <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600 sticky top-0 z-10">
                        <tr>
                          <th className="px-3 py-2 border-b border-slate-200 w-10 text-center">Chọn</th>
                          <th className="px-3 py-2 border-b border-slate-200">Tài khoản</th>
                          <th className="px-3 py-2 border-b border-slate-200">Họ tên / Nhân viên</th>
                          <th className="px-3 py-2 border-b border-slate-200">Nhóm hiện tại</th>
                          <th className="px-3 py-2 border-b border-slate-200 text-center">Trạng thái</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredUsers.length === 0 ? (
                          <tr>
                            <td colSpan={5} className="px-3 py-6 text-center text-xs text-slate-500">
                              Chưa có tài khoản nhân viên nào trong phạm vi NPP hiện tại.
                            </td>
                          </tr>
                        ) : (
                          filteredUsers.map((u) => {
                            const checked = draftMemberIds.has(u.id);
                            return (
                              <tr
                                key={u.id}
                                onClick={() =>
                                  setDraftMemberIds((prev) => {
                                    const next = new Set(prev);
                                    if (next.has(u.id)) next.delete(u.id);
                                    else next.add(u.id);
                                    return next;
                                  })
                                }
                                className="border-b border-slate-100 even:bg-amber-50/40 hover:bg-sky-50/50 text-[11px] cursor-pointer"
                              >
                                <td className="px-3 py-1.5 text-center">
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    onChange={() => {}}
                                    className="h-3.5 w-3.5 rounded border-slate-300 text-sky-600"
                                  />
                                </td>
                                <td className="px-3 py-1.5 font-semibold text-slate-800">{u.username}</td>
                                <td className="px-3 py-1.5">
                                  <div className="text-slate-800">{u.full_name}</div>
                                  {u.employee_code && (
                                    <div className="text-[10px] text-slate-400">
                                      NV: {u.employee_code} {u.employee_name ? `- ${u.employee_name}` : ""}
                                    </div>
                                  )}
                                </td>
                                <td className="px-3 py-1.5">
                                  <div className="flex flex-wrap gap-1">
                                    {(u.roles || []).map((r) => (
                                      <span
                                        key={r.id}
                                        className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-700"
                                      >
                                        {getRoleLabel(r)}
                                      </span>
                                    ))}
                                  </div>
                                </td>
                                <td className="px-3 py-1.5 text-center">
                                  {u.is_active ? (
                                    <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                                      Hoạt động
                                    </span>
                                  ) : (
                                    <span className="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-semibold text-red-700">
                                      Đã khóa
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
                  <div className="border-t border-slate-300 bg-slate-100 px-3 py-2 flex items-center justify-between gap-3">
                    <span className="text-[10px] text-slate-500">
                      Một nhân viên có thể thuộc nhiều nhóm; quyền áp dụng là tổng hợp quyền của các nhóm đó.
                    </span>
                    <button
                      type="button"
                      disabled={saving}
                      onClick={() => void handleSaveMembers()}
                      className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
                    >
                      {saving ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
                      Lưu danh sách thành viên
                    </button>
                  </div>
                </>
              )}
            </>
          )}
        </div>
      </div>

      {/* Create Role Modal (Compact Enterprise Standard) */}
      {showCreateModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <form
            onSubmit={handleCreateRole}
            className="w-full max-w-md border border-slate-400 bg-white shadow-lg"
          >
            <div className="bg-[#14263d] px-3 py-2 text-white flex items-center justify-between">
              <div className="flex items-center gap-2">
                <ShieldCheck size={17} className="text-red-500" />
                <span className="text-xs font-bold uppercase tracking-wide">
                  Tạo nhóm nhân viên mới
                </span>
              </div>
              <button
                type="button"
                onClick={() => setShowCreateModal(false)}
                className="rounded p-1 text-white hover:bg-white/10"
              >
                <X size={16} />
              </button>
            </div>
            <div className="px-3 py-3 space-y-2.5">
              <div>
                <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                  Tên nhóm nhân viên *
                </label>
                <input
                  type="text"
                  required
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="VD: Kế toán công nợ, Thủ kho ca sáng..."
                  className={inputCls}
                />
              </div>
              <div>
                <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                  Mô tả ngắn
                </label>
                <input
                  type="text"
                  value={newDesc}
                  onChange={(e) => setNewDesc(e.target.value)}
                  placeholder="Mô tả phạm vi công việc của nhóm..."
                  className={inputCls}
                />
              </div>
              <div>
                <label className="text-[10px] font-semibold text-slate-600 block mb-0.5">
                  Sao chép quyền mẫu từ nhóm (tùy chọn)
                </label>
                <select
                  value={cloneRoleId}
                  onChange={(e) => setCloneRoleId(e.target.value)}
                  className={inputCls}
                >
                  <option value="">-- Tạo nhóm trắng (chưa có quyền) --</option>
                  {roles.map((r) => (
                    <option key={r.id} value={r.id}>
                      {getRoleLabel(r)} {r.description ? `— ${r.description}` : ""}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            <div className="border-t border-slate-300 bg-slate-100 px-3 py-2 flex items-center justify-between gap-3">
              <span className="text-[10px] text-slate-500">
                Sau khi tạo, bạn có thể tinh chỉnh từng ô Xem/Thêm/Sửa/Xóa.
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setShowCreateModal(false)}
                  className="rounded bg-red-700 hover:bg-red-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
                >
                  Đóng
                </button>
                <button
                  type="submit"
                  disabled={creating || !newName.trim()}
                  className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
                >
                  {creating ? <Loader2 size={13} className="animate-spin" /> : <CheckCircle2 size={13} />}
                  Tạo nhóm
                </button>
              </div>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
